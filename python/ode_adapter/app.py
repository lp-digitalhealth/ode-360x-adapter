"""FastAPI app — the two faces of the 360/ODE Adapter.

  POST /360x/inbound     accept an inbound 360X message: an XDM package (ZIP), a C-CDA
                         by itself, or a JSON envelope.
                         Needs the shared token (ODE_ADAPTER_INBOUND_TOKEN)
  POST /ode/task-event   accept an ODE Native Task change, emit outbound 360X
  GET  /episodes         the record the bridge keeps of each referral
  GET  /attachments/{token}   capability link: pull an image via ARex and proxy it
  /arex/...              the bridge's ARex content server (when publisher=arex-server)
  GET  /plugins          list available plugins (plug-and-play visibility)
  GET  /healthz

Inbound is decoded by the configured IheCodec; outbound is sent by the configured
IheOutboundTransport. Select plugins via env (ODE_ADAPTER_FHIR_BACKEND, _IHE_CODEC,
_IHE_TRANSPORT).
"""
from __future__ import annotations

import base64
import hmac
import html
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from . import __version__, registry
from .audit import NotAudited, NotRecorded
from .arex_server import build_router
from .config import SYS_REFERRAL_ID, settings
from .engine import Adapter
from .ports import BackendError

app = FastAPI(title="360/ODE Adapter (OHIA reference)", version=__version__)
adapter = Adapter.from_config()


@app.exception_handler(BackendError)
async def _backend_error(_request: Request, exc: BackendError):
    # 502 = the ODE Native backend refused/failed (never echoes credentials).
    return JSONResponse({"detail": str(exc)}, status_code=502)


@app.exception_handler(NotRecorded)
async def _not_recorded(_request: Request, exc: NotRecorded):
    return JSONResponse({"detail": str(exc)}, status_code=500)


@app.exception_handler(NotAudited)
async def _not_audited(_request: Request, exc: NotAudited):
    return JSONResponse({"detail": str(exc)}, status_code=503)


def mount_arex(application: FastAPI, adp: Adapter) -> None:
    """Mount the ARex content server routes at /arex when a serving publisher is set."""
    if adp.publisher is not None and adp.publisher.serves_content:
        application.include_router(build_router(adp.publisher), prefix="/arex")


mount_arex(app, adapter)


class TaskEvent(BaseModel):
    task: dict[str, Any]
    result_resources: list[dict[str, Any]] = []
    patient: dict[str, Any] | None = None
    interim: bool = False


class ReferralInitiation(BaseModel):
    """Dental-initiated PCC-55: a referral intake -> outbound 360X Referral Request.

    Carries a referral-grade dataset: enough for the receiver to diagnose, treat,
    and bill, plus the referring + rendering provider identities.
    """
    referral_id: str
    # Referral direction — selects the ODE directional ServiceRequest profile and
    # its must-support. One of: medical-to-dental | dental-to-dental | dental-to-medical.
    direction: str | None = None
    # Not sent: a referral says how soon by a date (needed_by). Another word than "routine" is refused without a date.
    priority: str | None = None
    patient: dict[str, Any] | None = None
    coverage: dict[str, Any] | None = None
    referring_provider: dict[str, Any] | None = None
    # With `organization_oid`, the OID of the doctor's practice: a real 360X package can not be made without it.
    rendering_provider: dict[str, Any] | None = None
    service: dict[str, Any] | None = None
    diagnoses: list[dict[str, Any]] = []
    medications: list[dict[str, Any]] = []
    reason_text: str | None = None
    supporting_info: str | None = None
    needed_by: str | None = None        # date the patient should be seen by (YYYY-MM-DD)
    sender: str | None = None
    recipient: str | None = None


@app.middleware("http")
async def _patient_data_needs_the_token(request: Request, call_next):
    """When a token is set, everything that shows or changes a referral needs it, not only the
    inbound address (which needs one always). Open: /healthz, and the links with their own signature."""
    if settings.inbound_token and request.url.path.startswith(("/ode/", "/episodes")):
        try:
            _signed_in(request)
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, exc.status_code, headers=exc.headers)
    return await call_next(request)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/plugins")
def plugins() -> dict:
    return {"selected": {"fhir": settings.fhir_backend,
                         "codec": settings.ihe_codec,
                         "transport": settings.ihe_transport,
                         "fetcher": settings.content_fetcher,
                         "publisher": settings.resolved_content_publisher()},
            "available": registry.all_plugins()}


@app.post("/360x/inbound", openapi_extra={"requestBody": {"required": True, "content": {
    "application/zip": {"schema": {"type": "string", "format": "binary"}},
    "application/xml": {"schema": {"type": "string"}},
    "application/hl7-v2": {"schema": {"type": "string"}},
    "application/json": {"schema": {"type": "object"}}}}})
async def inbound_360x(request: Request) -> dict:
    """One 360X message: the XDM package itself (application/zip), or its content as a JSON
    envelope (application/json). Or a referral that is a C-CDA alone (application/xml),
    or an HL7 v2 message alone (application/hl7-v2)."""
    _signed_in(request)           # before the body is read
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > settings.inbound_max_bytes:
            raise HTTPException(status_code=413, detail="the message is too large")
    try:
        return _json_safe(await run_in_threadpool(adapter.handle_inbound, body))
    except RecursionError:
        raise HTTPException(status_code=422, detail="the message is nested too deeply")
    except (KeyError, TypeError, ValueError, NotImplementedError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/360x/outbox/{referral_id}")
def outbox_360x(referral_id: str, request: Request) -> dict:
    """What waits for the practice that sent this referral: the dentist's answers, as the packages that the bridge made.
    Only with the `mailbox` transport. They stay until the referral's record is deleted, so they can be read again."""
    _signed_in(request)
    if not getattr(adapter.outbound, "holds_for_pickup", False):
        raise HTTPException(status_code=404, detail="this bridge keeps no answers: ODE_ADAPTER_IHE_TRANSPORT is not `mailbox`")
    try:
        ep = adapter.store.get(referral_id)
    except ValueError as exc:                    # two practices use this number
        raise HTTPException(status_code=409, detail=str(exc))
    if ep is None:
        raise HTTPException(status_code=404, detail="the bridge has no referral with this number")
    messages = adapter.store.mailbox(ep)
    adapter.audit.write("360x-collected", referral_id=ep.referral_id, authority=ep.authority, messages=len(messages))
    return {"referral_id": ep.referral_id, "messages": messages}


def _signed_in(request: Request) -> None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    expected = settings.inbound_token
    if not expected or scheme.lower() != "bearer" or not hmac.compare_digest(
            token.strip().encode(), expected.encode()):
        try:
            adapter.audit.refused("/" + request.url.path.split("/")[1])
        except NotAudited:
            pass                       # refused all the same
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Bearer"},
                            detail="send Authorization: Bearer <the token set in ODE_ADAPTER_INBOUND_TOKEN>")


def _json_safe(result: dict) -> dict:
    """A package written as a ZIP file goes into a JSON answer as base64."""
    if isinstance(result.get("packaged"), bytes):
        result = result | {"packaged": {"content_type": "application/zip", "encoding": "base64",
                                        "content": base64.b64encode(result["packaged"]).decode("ascii")}}
    return result


@app.post("/ode/task-event")
def ode_task_event(event: TaskEvent) -> dict:
    try:
        return _json_safe(adapter.handle_task_event(
            event.task, result_resources=event.result_resources,
            patient=event.patient, interim=event.interim))
    except (ValueError, NotImplementedError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/ode/referral")
def ode_referral(init: ReferralInitiation) -> dict:
    try:
        return _json_safe(adapter.handle_referral_initiation(
            referral_id=init.referral_id, rich=init.model_dump(),
            sender=init.sender, recipient=init.recipient))
    except (ValueError, NotImplementedError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


class AppointmentEvent(BaseModel):
    referral_id: str
    no_show: bool = False
    # booked | moved | cancelled | no-show. Without it, `no_show` decides.
    event: str | None = None
    appointment_start: str | None = None        # with a time zone
    appointment_end: str | None = None
    location: str | None = None
    provider: str | None = None
    appt_type: str | None = None
    reason: str | None = None
    reschedule: str | None = None
    # Who gave the referral's number (an OID, or a name). Needed only if two practices use the same number.
    practice: str | None = None


@app.post("/ode/appointment-event")
def ode_appointment_event(event: AppointmentEvent) -> dict:
    try:
        return _json_safe(adapter.handle_appointment_event(
            referral_id=event.referral_id, no_show=event.no_show, event=event.event,
            appointment_start=event.appointment_start,
            appointment_end=event.appointment_end, location=event.location,
            provider=event.provider, appt_type=event.appt_type,
            reason=event.reason, reschedule=event.reschedule, practice=event.practice))
    except (ValueError, NotImplementedError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/episodes")
def episodes() -> dict:
    adapter.audit.write("records-viewed")
    return {"episodes": adapter.store.all()}


def _practices(resources: list[dict], referral_id: str) -> set[str]:
    """Who assigned this referral id, for each resource that carries it. "" = it does not say."""
    found = set()
    for r in resources:
        ids = [i for i in (r["identifier"] if isinstance(r.get("identifier"), list) else [])
               if i.get("value") == referral_id]
        if any(i.get("system") == SYS_REFERRAL_ID for i in ids):
            oids = [i["system"] for i in ids if i.get("system", "").startswith("urn:oid:")]
            names = [i["assigner"].get("display") or "" for i in ids if i.get("assigner")]
            found.add((oids + names + [""])[0])
    return found


@app.get("/episodes/{referral_id}/inbox")
def episode_inbox(referral_id: str) -> dict:
    """The FHIR of this referral, read back from where the bridge wrote it: the FHIR server, or
    the file. In a dry run nothing is written, so there is nothing to read. Also the delivery
    receipt (ARex callback result) and its loss notes."""
    adapter.audit.write("inbox-viewed", referral_id=referral_id)
    try:
        ep = adapter.store.get(referral_id)
    except ValueError as exc:                    # two practices use this number
        raise HTTPException(status_code=409, detail=str(exc))
    resources = adapter.fhir.find_by_referral(referral_id)
    practices = _practices(resources, referral_id)
    if len(practices) > 1:       # never two patients in one inbox
        raise HTTPException(status_code=409, detail=(
            f"some of the FHIR with referral id {referral_id} does not say which practice gave the id, so it can be "
            "about another patient" if "" in practices
            else f"referral id {referral_id} was used by more than one practice"))
    receipt, receipt_error = None, None
    try:
        receipt = adapter.refresh_receipt(referral_id)
    except BackendError as exc:      # the receipt read must not hide the inbox
        receipt_error = str(exc)
        receipt = {"id": ep.receipt_id} if ep else None
    out = {"referral_id": referral_id,
           "source": adapter.fhir.reads_from,
           "status": ep.status if ep else None,
           "business_status": ep.business_status if ep else None,
           "receipt": receipt,
           "loss_notes": (receipt or {}).get("loss_notes", []),
           "manifest_ids": ep.manifest_ids if ep else [],
           "resources": resources}
    if receipt_error:
        out["receipt_error"] = receipt_error
    return out


def _page(title: str, message: str, status: int) -> HTMLResponse:
    body = (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}"
            f"</title></head><body><h1>{html.escape(title)}</h1><p>{html.escape(message)}"
            "</p></body></html>")
    return HTMLResponse(body, status_code=status,
                        headers={"Cache-Control": "no-store",
                                 "X-Content-Type-Options": "nosniff"})


@app.get("/attachments/{token}")
def capability_link(token: str, request: Request):
    """Case 3: a human clicked a capability link. The bridge pulls the object via ARex
    NOW (its own client key), verifies SHA-256 + size, and STREAMS the bytes (never a
    redirect to the dental system). Expired/retracted -> an explanatory page."""
    who = request.client.host if request.client else None
    r = adapter.retrieve_attachment(token, requester=who)
    if r.kind != "ok":
        titles = {"gone": "Attachment no longer available",
                  "invalid": "Link not valid",
                  "unavailable": "Attachment unavailable"}
        return _page(titles[r.kind], r.message, r.status)
    # Served by what the bytes ARE (verified), never by the declaration; images, PDFs
    # and text only inline, everything else a download. nosniff always.
    inline = r.content_type in ("image/jpeg", "image/png", "application/pdf", "text/plain")
    disp = "inline" if inline else "attachment"
    return Response(r.data, media_type=r.content_type or "application/octet-stream",
                    headers={"Content-Disposition": f'{disp}; filename="{r.filename}"',
                             "X-Content-Type-Options": "nosniff",
                             "Cache-Control": "private, no-store"})
