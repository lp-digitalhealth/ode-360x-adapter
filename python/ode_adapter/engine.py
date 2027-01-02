"""Engine — orchestrates the three layers via the ports (plug and play).

The engine depends only on the FhirBackend / IheCodec / IheOutboundTransport ports.
Concrete plugins are injected (or selected from config via `Adapter.from_config`).

Inbound (medical 360X -> ODE Native):
    raw -> codec.unpack -> parse v2 + C-CDA -> FHIR Bundle -> fhir.submit -> correlate.

Outbound (ODE Native Task change -> medical 360X):
    Task (+results) -> 360X decision -> v2 (+C-CDA) -> codec.pack -> transport.send.
"""
from __future__ import annotations

import functools
import hashlib
import logging
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from . import (answer_text, attachments, ccda_to_fhir, cow, document_request, fhir_to_ccda, hl7v2, order_alone, referral_fhir,
               registry, request_to_fhir, state_machine)
from .audit import AuditLog, NotAudited, NotRecorded, audited, fingerprint, where
from .capability_links import CapabilityLinks, LinkExpired, LinkInvalid
from .config import (APPOINTMENT_TYPES, DECLINE_REASONS, NOSHOW_REASONS, SYS_NPI, SYS_REFERRAL_ID, Settings,
                     settings as _global_settings)
from .ccda_to_fhir import parse_cda
from .document_request import DocumentRequest
from .ports import (BackendError, ContentFetcher, ContentPublisher, FhirBackend, IheCodec,
                    IheOutboundTransport)
from .stores import CorrelationStore, Directory, Episode, SqliteStore
from .xdm import InboundEnvelope, OutboundEnvelope, XdmDocument


log = logging.getLogger("ode_adapter")


@dataclass
class Retrieval:
    """Outcome of a capability-link click (see Adapter.retrieve_attachment)."""
    kind: str                      # ok | gone | invalid | unavailable
    status: int
    message: str = ""
    data: bytes | None = None
    content_type: str | None = None
    filename: str | None = None


TASK_STATUSES = ("draft", "requested", "received", "accepted", "rejected", "ready", "cancelled", "in-progress",
                 "on-hold", "failed", "completed", "entered-in-error")
APPOINTMENT_EVENTS = {"booked": "appointment-booked", "moved": "appointment-moved",
                      "cancelled": "appointment-cancelled", "no-show": "no-show"}


def _one_of(known, value) -> str | None:
    """For the audit log: a caller can write anything here, also about the patient."""
    return value if value is None or isinstance(value, str) and value in known else "(not known)"


def _one_at_a_time(handler):
    """Two events about one referral wait for each other: each reads its record, and saves it."""
    @functools.wraps(handler)
    def wrapped(self, *args, **kw):
        about = kw.get("referral_id") or (args[0] if args else kw.get("task"))
        if isinstance(about, dict):
            about = _referral_id_from_task(about)
        with self.referral_lock(about):
            return handler(self, *args, **kw)
    return wrapped


class Adapter:
    def __init__(self, fhir: FhirBackend, codec: IheCodec,
                 outbound: IheOutboundTransport,
                 store: CorrelationStore | None = None,
                 directory: Directory | None = None,
                 *, fetcher: ContentFetcher | None = None,
                 publisher: ContentPublisher | None = None,
                 links: CapabilityLinks | None = None,
                 config: Settings | None = None,
                 audit: AuditLog | None = None):
        self.fhir = fhir
        self.codec = codec
        self.outbound = outbound
        self.store = store if store is not None else CorrelationStore()
        self._locks = [threading.RLock() for _ in range(64)]
        self.directory = directory or Directory()
        self.config = config or _global_settings
        self.fetcher = fetcher          # ARex consumer (outbound cases 2/3)
        self.publisher = publisher      # ARex content server (inbound case 1, arex mode)
        self.links = links              # capability links (outbound case 3)
        self.audit = audit or AuditLog()
        for serves in (links, publisher):        # who fetched an image goes into the same log
            if serves is not None:
                serves.log_to = self.audit

    @classmethod
    def from_config(cls) -> "Adapter":
        """Build an adapter from config-selected plugins."""
        import ode_adapter.plugins  # noqa: F401  (registers built-ins)
        cfg = _global_settings
        fhir = registry.create("fhir", cfg.fhir_backend,
                               base_url=cfg.ode_native_base_url,
                               dry_run=cfg.dry_run)
        codec = registry.create("codec", cfg.ihe_codec)
        outbound = registry.create("transport", cfg.ihe_transport)
        fetcher = (None if cfg.content_fetcher in ("", "none")
                   else registry.create("fetcher", cfg.content_fetcher))
        publisher = registry.create("publisher", cfg.resolved_content_publisher())
        links = (CapabilityLinks(cfg.capability_link_secret, cfg.bridge_public_base_url,
                                 cfg.capability_link_ttl_days)
                 if cfg.bridge_public_base_url else None)
        return cls(fhir=fhir, codec=codec, outbound=outbound, fetcher=fetcher,
                   publisher=publisher, links=links, config=cfg,
                   store=(SqliteStore(cfg.store_file, cfg.store_keep_days) if cfg.store_file
                          else CorrelationStore(cfg.store_keep_days)),
                   audit=AuditLog(cfg.audit_file, cfg.adapter_id))

    def referral_lock(self, referral_id: str):
        return self._locks[hash(referral_id) % len(self._locks)]

    # ----------------------------- INBOUND ------------------------------- #
    @audited("360x-received", lambda raw: {"sha256": fingerprint(raw)})
    def handle_inbound(self, raw: bytes | str | dict) -> dict:
        """Read one 360X message. What it means is taken from the HL7 v2 message, not from
        the transaction name on the envelope: the same `OSU^O51` can be PCC-55 to PCC-59.
        A real XDM package (a ZIP) is always recognized, whatever codec is configured. So is a C-CDA by itself:
        without a v2 message, a document can be a new referral and nothing else. So is a v2 message by itself."""
        zipped = isinstance(raw, bytes) and raw[:2] == b"PK"
        codec = registry.create("codec", "xdm-zip") if zipped else self.codec
        env = (document_request.envelope(raw) if document_request.is_document(raw) else
               order_alone.envelope(raw) if order_alone.is_message(raw) else codec.unpack(raw))
        if env.transaction and env.transaction not in state_machine.TRANSACTIONS:
            raise ValueError(f"Unsupported inbound transaction: {env.transaction}")
        alone = env.documents_alone
        v2 = document_request.DocumentRequest(env.documents) if alone else hl7v2.parse(env.hl7v2)
        event = v2.event
        for name, what in (("PID", "patient"), ("ORC", "order")):
            if not alone and len(v2.segments.get(name, [])) > 1:
                raise ValueError(f"the message names more than one {what}; a 360X message is about one referral")
        self.audit.about(referral_id=v2.referral_id, authority=v2.referral_authority, event=event,
                         message_id=v2.control_id, direct_message_id=env.direct_message_id,
                         submission_set_id=env.submission_set_id, sender=env.sender_direct_address,
                         recipient=env.recipient_direct_address)
        if not v2.referral_id:
            raise ValueError("the message carries no referral id "
                             "(ORC-2, or SCH-26 for an appointment)")
        with self.referral_lock(v2.referral_id):
            if event == "request":
                result = self._inbound_referral_request(env, v2)
            elif event == "cancel-request":
                result = self._inbound_cancel_request(env, v2)
            else:
                result = self._inbound_reply(env, v2, event)
            if env.transaction and result["transaction"] != env.transaction:
                ep = self.store.get(v2.referral_id, v2.referral_authority)
                if ep:
                    ep.note(f"the envelope said {env.transaction}; the message is "
                            f"{result['transaction']} ({event})")
                    self.store.save(ep)
        return result

    def _inbound_referral_request(self, env: InboundEnvelope, v2: hl7v2.V2Message | DocumentRequest) -> dict:
        alone = isinstance(v2, DocumentRequest)
        referral_id = v2.referral_id
        known = self.store.get(referral_id, v2.referral_authority)
        known = known if known and known.context else None
        received, documents = fingerprint(v2.raw), document_request.fingerprint_of(env.documents)
        if alone and known and known.initiated_by == "dental":
            raise ValueError(f"referral {referral_id} was placed by this practice. A document alone can not answer it: send it with its HL7 v2 message")
        bare = known and known.documents_sha256 == document_request.fingerprint_of([])       # only an order came before
        same = known and (known.received_sha256 == received and (not bare or env.message_alone) or alone and known.documents_sha256 == documents)
        if alone and known and not known.came_alone and not same:
            raise ValueError(f"referral {referral_id} came with an HL7 v2 order before. A document alone can not correct it, because the date to be seen by "
                             "and the insurance would be lost: send it with its order")
        if env.message_alone and known and known.initiated_by == "dental":
            raise ValueError(f"referral {referral_id} was placed by this practice. A new order can not take its number")
        if env.message_alone and known and not bare and not same:
            raise ValueError(f"referral {referral_id} came with a document before. An HL7 v2 message alone can not correct it, because the document "
                             "would be lost: send it with its document")
        if same:                                          # the same message again: nothing new to write
            known.note("PCC-55 received again; nothing changed")
            self.store.save(known)
            self._close_replaced(known)                      # if the FHIR server failed to do it the first time
            return {"referral_id": referral_id, "transaction": "PCC-55", "event": "request", "action": "already_received",
                    "task_id": known.task_id, "service_request_id": known.service_request_id,
                    "loss_notes": [f"Received before. The {known.loss_count} notes on what could not be carried "
                                   "were in the first answer; the bridge does not keep them."]
                    if known.loss_count else []} | ({"file": known.file} if known.file else {})
        if known and (known.accepted or known.cancellation or known.status not in ("requested", "received")):
            raise ValueError(f"referral {referral_id} is already under way ({known.business_status or known.status}): "
                             "a new request with the same number would put it back to the start")
        told = _same_patient_as_before(known.context.patient, v2.patient if alone else v2) if known else []
        if alone and not v2.receiver.oid:            # the practice that is asked is the one that this bridge answers for
            v2.receiver.oid = self.config.organization_oid
            v2.told.append(f"The document gives no OID for {v2.receiver.name or 'the practice that is asked'}. Answers name this bridge's own, "
                           f"{self.config.organization_oid}.")
        if alone:
            told = v2.told + told + (["It takes the place of a document received before with the same number."] if known else [])
        elif env.message_alone:
            told = [order_alone.told(request_to_fhir.says_more(v2))] + told + (["It takes the place of an order received before with the same number."] if known else [])
        if env.encoding_guessed:
            told.append("The message is not UTF-8, and MSH-18 does not say how its letters are written, or not in a way that the bridge knows. The bridge read it as Windows does: check names "
                        "with accents or special letters.")
        if alone or env.message_alone:
            if known:                                    # a file has no addresses: the ones on record stay
                env.sender_direct_address = env.sender_direct_address or known.sender_direct_address
                env.recipient_direct_address = env.recipient_direct_address or known.recipient_direct_address
        loss_notes: list[str] = []
        handler = attachments.InboundAttachmentHandler(
            self.config, self.publisher, getattr(self.publisher, "registry", None))
        bundle = request_to_fhir.transform_request(
            env.documents, referral_id=referral_id, v2=None if alone else v2, main=v2.main if alone else None, order_alone=env.message_alone, media_handler=handler,
            loss_notes=loss_notes, told=told)
        loss_notes += _missing_oids(v2, "ask the sender to send it again with the OID", IN_A_DOCUMENT if alone else IN_AN_ORDER)
        _stamp_provenance(bundle)

        _say_whose(_produced(bundle), referral_id, v2.referral_authority)
        if known:
            loss_notes += self._first_still_open(known)
        replaced = self._replaces(known, bundle)
        result = self._fhir("submit_referral_bundle", bundle)
        receipt = result.pop("_receipt", None) if isinstance(result, dict) else None
        written = result.pop("_file", None) if isinstance(result, dict) else None
        task_id, sr_id = _ids_from_response(result)
        loss_notes += self._not_told_where(task_id, sr_id)

        ep = Episode(
            referral_id=referral_id,
            direct_message_id=env.direct_message_id,
            submission_set_id=env.submission_set_id,
            sender_direct_address=env.sender_direct_address,
            recipient_direct_address=env.recipient_direct_address,
            task_id=task_id, service_request_id=sr_id, status="requested",
            business_status="referral-sent", initiated_by="medical",
            context=v2.context(), received_sha256=received, documents_sha256=documents, came_alone=alone, file=written,
            loss_count=len(loss_notes), manifest_ids=list(handler.manifest_ids),
            receipt_id=receipt.get("id") if receipt else None,
            history=list(known.history) if known else [], **replaced)
        ep.note(f"PCC-55 received; Task {task_id} created (requested)")
        self.store.save(ep)
        self._close_replaced(ep)
        return {"referral_id": referral_id, "transaction": "PCC-55", "event": "request",
                "task_id": task_id,
                "service_request_id": sr_id, "bundle": bundle, "ode_response": result,
                "loss_notes": loss_notes, "manifest_ids": list(handler.manifest_ids),
                "receipt": receipt} | ({"file": written} if written else {})

    def _inbound_cancel_request(self, env: InboundEnvelope, v2: hl7v2.V2Message) -> dict:
        """The sender asks to stop the referral. It is a request: the receiver confirms, or
        carries on. So the referral's Task and ServiceRequest are not touched here."""
        referral_id = v2.referral_id
        out = {"referral_id": referral_id, "transaction": "PCC-58", "event": "cancel-request"}
        ep = self.store.get(referral_id, v2.referral_authority)
        told = _same_patient_as_the_request(ep, v2, env.documents)
        if ep and ep.cancellation:              # the same request again: one Task is enough
            state = "requested" if ep.cancellation == "requested" else "confirmed"
            if _new_checks(ep, told, env, v2):
                self._write_checks(referral_id, ep, told, f"Task/{ep.task_id}" if ep.task_id else None)
                self.store.save(ep)
            return {**out, "action": f"cancellation_already_{state}",
                    "task_id": ep.task_id, "cancellation_task_id": ep.cancellation_task_id} | (
                        {"loss_notes": told} if told else {})
        orderer = v2.orderer
        task = cow.build_cancellation_task(
            referral_id, task_ref=f"Task/{ep.task_id}" if ep and ep.task_id else None,
            patient_name=v2.patient_name,
            requester=(orderer.display() if orderer else "") or v2.sender.name,
            reason=v2.status_reason)
        _say_whose([task], referral_id, (ep.authority if ep else None) or v2.referral_authority)
        _tell_the_reader([task], told)
        response = self._fhir("submit_referral_bundle", _wrap_bundle([task]))
        if not ep:                       # not known here (for example after a restart): the request is still kept
            return {**out, "action": "cancellation_no_episode", "resources": [task],
                    "cancellation_task_id": _ids_from_response(response)[0],
                    "loss_notes": ["The bridge does not know this referral. The request to cancel is written, "
                                   "without a link to the referral's Task."] + told}
        ep.cancellation_task_id, _ = _ids_from_response(response)
        ep.cancellation = "requested"
        _new_checks(ep, told, env, v2)
        ep.note("PCC-58 received: the sender asks to cancel; waiting for the receiver")
        self.store.save(ep)
        return {**out, "action": "cancellation_requested", "task_id": ep.task_id,
                "cancellation_task_id": ep.cancellation_task_id, "resources": [task]} | (
                    {"loss_notes": told} if told else {})

    # -------------------- INBOUND: reply ingestion (mirror) --------------- #
    def _inbound_reply(self, env: InboundEnvelope, v2: hl7v2.V2Message, event: str) -> dict:
        """Project the receiver's answer onto the Task and ServiceRequest, write the
        resulting FHIR. Used whenever *this* side
        placed the referral."""
        referral_id = v2.referral_id
        ep = (self.store.get(referral_id, v2.referral_authority)
              or self._orphan_episode(env, v2))
        cda = env.primary_cda() if event in state_machine.WITH_DOCUMENT else None
        told = _same_patient_as_the_request(ep, v2, env.documents, read_first=bool(cda))    # before anything is written
        tx = state_machine.transaction(event, accepted=ep.accepted)
        decision = state_machine.reply(event, accepted=ep.accepted)
        note = v2.note
        task_ref = f"Task/{ep.task_id}" if ep.task_id else None
        produced: list[dict] = []
        loss_notes: list[str] = []
        owner = status_reason = None
        written, stored = {}, {}

        if event in state_machine.WITH_DOCUMENT:
            if not cda:
                raise ValueError(f"{tx} missing C-CDA Consultation Note")
            bundle = ccda_to_fhir.transform_consultation_note(
                cda, referral_id=referral_id, interim=(event == "interim"), loss_notes=loss_notes)
            _stamp_provenance(bundle)
            produced = _produced(bundle)
            _say_whose(produced, referral_id, ep.authority)
            _tell_the_reader(produced, told)
            written, stored = bundle, self._fhir("submit_referral_bundle", bundle)
            if note:                     # the sender's own words; nothing is made up
                build = (cow.interim_observation if event == "interim"
                         else cow.outcome_observation)
                produced.append(build(referral_id, _patient_ref(produced), note))
        elif event.startswith("appointment-"):
            appt, loss_notes = self._appointment_from_v2(ep, v2, event, note)
            produced = [appt]
            _tell_the_reader(produced, told)
            bundle = _wrap_bundle(produced)     # first: it finds the appointment's own id by its place
            _say_whose(produced, referral_id, ep.authority)
            written, stored = bundle, self._fhir("submit_referral_bundle", bundle)
        elif event == "no-show":
            produced = [cow.build_communication(
                referral_id, None, task_ref, order_ref=f"ServiceRequest/{ep.service_request_id}" if ep.service_request_id else None,
                reason="Patient did not attend the scheduled appointment (no-show).",
                reschedule=note)]
            _tell_the_reader(produced, told)
            _say_whose(produced, referral_id, ep.authority)
            written = _wrap_bundle(produced)
            stored = self._fhir("submit_referral_bundle", written)
        elif event == "accept":
            owner = cow.practice_reference(v2.sender.name, v2.sender.oid)
        elif event == "decline":
            status_reason = cow.decline_reason_concept(v2.status_reason)

        # On a server, results are named by their address there. Without it they could not be found again.
        outputs = (_stored_results(written, stored) if self._on_a_server() else cow.task_output(produced)) or None
        if _new_checks(ep, told, env, v2) and not produced:       # no other resource can carry it
            produced = [self._write_checks(referral_id, ep, told, task_ref)]
        loss_notes += self._no_address(ep)
        task_snapshot = None
        if ep.task_id:
            task_snapshot = self._change("update_task_status", "Task", ep.task_id, loss_notes, decision.task_status, reason=f"{tx} received",
                business_status=decision.business_status, outputs=outputs,
                owner=owner, status_reason=status_reason, note=note)
        results = [o["valueReference"]["reference"] for o in outputs or [] if event in state_machine.WITH_DOCUMENT]
        if results and self._on_a_server() and task_snapshot is None:       # a visit is found by the referral's number
            loss_notes.append(f"The results are stored at {', '.join(results)}. "
                              "No Task names them, so the inbox does not show them.")
        if not task_snapshot:
            task_snapshot = cow.task_snapshot(
                referral_id, ep.task_id, decision.task_status, decision.business_status,
                outputs=outputs, owner=owner, status_reason=status_reason, note=note)
        if told:                                 # a copy for the answer: what is written says it already
            task_snapshot = {**task_snapshot}
            _tell_the_reader([task_snapshot], told)
        if decision.request_status != "active" and ep.service_request_id:
            self._change("update_request_status", "ServiceRequest", ep.service_request_id, loss_notes, decision.request_status, reason=f"{tx} received")

        ep.status = decision.task_status
        ep.business_status = decision.business_status
        if event == "cancel-confirmed":
            ep.cancellation = "confirmed"
        elif event != "decline":
            ep.accepted = True
        ep.note(f"{tx} received ({event}); Task -> {decision.task_status} "
                f"({decision.business_status})")
        self.store.save(ep)

        return {"referral_id": referral_id, "transaction": tx, "event": event,
                "task_status": decision.task_status,
                "business_status": decision.business_status,
                "request_status": decision.request_status,
                "task": task_snapshot, "resources": produced,
                "loss_notes": loss_notes + told, "task_id": ep.task_id}

    def _write_checks(self, referral_id: str, ep: Episode, told: list[str], task_ref: str | None) -> dict:
        """What a person has to check, if the message itself writes nothing that can carry it."""
        said = cow.build_communication(referral_id, None, task_ref, reason="A 360X message about this referral needs a check.")
        _say_whose([said], referral_id, ep.authority)
        _tell_the_reader([said], told)
        self._fhir("submit_referral_bundle", _wrap_bundle([said]))
        return said

    @staticmethod
    def _appointment_from_v2(ep: Episode, v2: hl7v2.V2Message, event: str,
                             note: str | None) -> tuple[dict, list[str]]:
        who = v2.appointment_provider
        appt = cow.build_appointment(
            v2.referral_id,
            status="cancelled" if event == "appointment-cancelled" else "booked",
            appointment_id=v2.appointment_id,
            service_request_ref=(f"ServiceRequest/{ep.service_request_id}"
                                 if ep.service_request_id else None),
            start=v2.appointment_start, end=v2.appointment_end,
            patient_name=v2.patient_name,
            provider={"name": who.display(), "npi": who.npi} if who else None, comment=note)
        loss = []
        if appt["status"] == "booked" and not ("start" in appt and "end" in appt):
            loss.append("The appointment message gave no exact start and end time. FHIR asks "
                        "for both on a booked appointment; none was made up.")
        return appt, loss

    def _orphan_episode(self, env: InboundEnvelope, v2: hl7v2.V2Message) -> Episode:
        """A reply arrived without a tracked initiation (harness simulates a reply in
        isolation). Open a minimal episode so the loop still correlates."""
        ep = Episode(
            referral_id=v2.referral_id,
            authority=v2.referral_authority or "",
            direct_message_id=env.direct_message_id,
            submission_set_id=env.submission_set_id,
            sender_direct_address=env.sender_direct_address,
            recipient_direct_address=env.recipient_direct_address,
            status="requested", initiated_by="dental")
        ep.note("reply received without a tracked initiation; episode opened")
        return ep

    # ---------------- OUTBOUND: referral initiation (dental) -------------- #
    @audited("referral-asked", lambda **kw: {"referral_id": kw["referral_id"]})
    @_one_at_a_time
    def handle_referral_initiation(self, *, referral_id: str,
                                   rich: dict | None = None,
                                   patient: dict | None = None,
                                   service_request: dict | None = None,
                                   conditions: list[dict] | None = None,
                                   reason_text: str | None = None,
                                   sender: str | None = None,
                                   recipient: str | None = None) -> dict:
        """Dental-initiated direction: a FHIR referral becomes a 360X PCC-55 Referral
        Request (Referral Note C-CDA) emitted to the medical peer. Mirror of the
        inbound PCC-55 path. Opens the correlation episode from this side.

        Two shapes are accepted:
          * `rich` — the full referral intake (patient/coverage/referring +
            rendering providers/coded diagnoses/requested service/date to be seen by/clinical
            justification). Builds the rich ODE Native FHIR referral (enough to
            diagnose, treat, and bill) AND the degraded 360X C-CDA.
          * legacy keyword resources (`patient`, `service_request`, ...) — kept for
            back-compat; C-CDA only.
        """
        if not (referral_id or "").strip():
            raise ValueError("a referral needs a number")
        produced: list[dict] = []
        bundle = None
        receipt = None
        # Everything that can be refused comes first: the message, the resources, the note and the package. Only then
        # is the FHIR side written, so the dentist's system never holds a referral that could not be sent.
        rich, how_soon = _how_soon(rich)
        context = _context_for_new_referral(self.config, referral_id, rich=rich,
                                            patient=patient, service_request=service_request)
        ep = self.store.get(referral_id)
        if ep and not ep.context:               # a stray answer, not a referral
            ep = None
        if ep and ep.authority != context.authority:
            raise ValueError(f"another practice's referral has the number {referral_id}: use a different one")
        if ep and (ep.accepted or ep.cancellation or ep.status not in ("requested", "received")):
            raise ValueError(f"referral {referral_id} has been answered or cancelled already ({ep.business_status or ep.status}): "
                             "a new referral needs a new number")
        if ep and _another_practice(ep.context.recipient, context.recipient):
            raise ValueError(f"referral {referral_id} went to {ep.context.recipient.name or ep.context.recipient.oid}, which "
                             "still has it. For another practice: cancel it, and use a new number. For the same one: write its name as before")
        same_oid = bool(ep and context.recipient.oid and context.recipient.oid == ep.context.recipient.oid)
        if ep:                                  # what was said before about the same practice stays known
            context.recipient = hl7v2.Party(context.recipient.name or ep.context.recipient.name,
                                            context.recipient.oid or ep.context.recipient.oid)
        seen_by = (rich or {}).get("needed_by")
        v2 = hl7v2.build_request(
            context, seen_by=seen_by,
            reason=(rich or {}).get("reason_text") or reason_text
            or _reason_text(service_request) or "Referral for evaluation.")
        if rich is not None:
            rich = {**rich, "referral_id": referral_id, "patient_numbers_oid": f"{context.initiator.oid}.1"}
            if rich.get("referring_provider"):
                rich["referring_provider"] = {**rich["referring_provider"], "organization_oid": context.initiator.oid}
            fhir_loss: list[str] = []
            bundle = referral_fhir.build_referral_bundle(rich, fhir_loss)
            _stamp_provenance(bundle)
            _say_whose(_produced(bundle), referral_id, context.authority)
            produced = _produced(bundle)
            cda, loss_notes = fhir_to_ccda.build_referral_note(rich=rich)
            loss_notes = loss_notes + fhir_loss
            sender = sender or rich.get("sender")
            recipient = recipient or rich.get("recipient")
        else:
            cda, loss_notes = fhir_to_ccda.build_referral_note(
                patient=patient, service_request=service_request,
                conditions=conditions, reason_text=reason_text)
            sr_id = service_request.get("id") if service_request else None

        parsed = hl7v2.parse(v2)
        loss_notes = loss_notes + how_soon + _missing_oids(parsed, "give the OID of the doctor's practice in "
                                                               "rendering_provider.organization_oid")
        if ep:
            changed = _what_changed(ep.context.patient, parsed)
            if {"date of birth", "family name", "first name"} <= changed:
                raise ValueError(f"referral {referral_id} was about somebody else: different patients. Cancel it, and use a new number")
            loss_notes += _same_patient_as_before(ep.context.patient, parsed)
            if (recipient or EXAMPLE_RECIPIENT) != ep.recipient_direct_address and not same_oid:
                loss_notes.append(f"This referral went to {ep.recipient_direct_address} before. Check that it is the same practice: "
                                  "the first one still has it, and is not told.")
        no_address = [who for who, address in (("the doctor (recipient)", recipient), ("the dentist (sender)", sender)) if not address]
        if rich is not None and no_address:
            loss_notes.append(f"No secure email address was given for {' and '.join(no_address)}. The message names an "
                              "example address in its place.")
        if not seen_by:
            loss_notes = loss_notes + ["360X requires the date the patient should be seen by "
                                       "(TQ1-8). None was given, so none was sent."]
        documents = [XdmDocument(id=f"{referral_id}-PCC-55", mime_type="text/xml",
                                 content=cda)]
        env = OutboundEnvelope(
            transaction="PCC-55",
            sender_direct_address=sender or "intake@dentalgroup.direct.example.org",
            recipient_direct_address=recipient or EXAMPLE_RECIPIENT,
            hl7v2=v2, documents=documents)
        packaged = self.codec.pack(env)
        self.outbound.check()

        task_id, replaced = None, {}
        if bundle is not None:
            if ep:
                loss_notes = loss_notes + self._first_still_open(ep)
            replaced = self._replaces(ep, bundle)
            sub = self._fhir("submit_referral_bundle", bundle)
            receipt = sub.pop("_receipt", None) if isinstance(sub, dict) else None
            produced = _produced(bundle)
            sr_id = _sr_id(produced)
            if self._on_a_server():
                task_id, sr_id = _ids_from_response(sub)
                loss_notes = loss_notes + self._not_told_where(task_id, sr_id)
        self._send_package(env, packaged, context.authority)

        if ep:                                  # sent again, corrected: later messages repeat what was sent last
            # Only a birth date needs this: another name with the same number is told, not refused.
            if changed - {"date of birth"}:     # perhaps somebody else: then an old birth date is good for nothing
                ep.earlier_patients.clear()
            elif changed and ep.context.patient not in ep.earlier_patients:
                ep.earlier_patients.append(ep.context.patient)
            ep.context, ep.service_request_id, ep.task_id = context, sr_id, task_id
            ep.replaced_tasks, ep.to_close = replaced.get("replaced_tasks", []), replaced.get("to_close", [])
            ep.sender_direct_address, ep.recipient_direct_address = env.sender_direct_address, env.recipient_direct_address
        ep = ep or Episode(
            referral_id=referral_id,
            direct_message_id=f"<{referral_id}@dental>",
            submission_set_id=f"urn:ohia:submissionset:{referral_id}",
            sender_direct_address=env.sender_direct_address,
            recipient_direct_address=env.recipient_direct_address,
            service_request_id=sr_id, task_id=task_id, status="requested",
            business_status="referral-sent", initiated_by="dental", context=context)
        if receipt:
            ep.receipt_id = receipt.get("id")
        ep.note("PCC-55 initiated (dental -> medical); referral sent")
        self.store.save(ep)
        try:
            self._close_replaced(ep)
        except BackendError as exc:             # the doctor has the referral: this is no reason to send it again
            loss_notes = loss_notes + [f"The referral that this one replaces is still open on the FHIR server: close {' and '.join(ep.to_close)} there. {exc}"]
        return {"referral_id": referral_id, "transaction": "PCC-55",
                "packaged": packaged, "loss_notes": loss_notes,
                "bundle": bundle, "resources": produced,
                "service_request_id": sr_id, "task_id": task_id, "receipt": receipt}

    def _record_of(self, referral_id: str, practices: set[str]) -> Episode | None:
        """The record that the dental side means. Two practices can use one number: then it has to say which."""
        records = self.store.with_number(referral_id)
        named = {_bare(p) for p in practices} - {""}
        found = [e for e in records if _bare(e.authority) in named]
        if len(found) == 1:
            return found[0]
        if len(records) > 1:                        # only who gave the number tells them apart: nothing else is tried
            raise ValueError(f"referral id {referral_id} was used by more than one practice. Say which one: in the Task, the "
                             "identifier with the practice's OID, as in the FHIR of the referral; for an appointment, `practice`")
        ep = records[0] if records else None
        if ep and ep.authority and any(not _can_mean(p, ep, self.config.organization_oid) for p in named):
            raise ValueError(f"referral {referral_id} on record is from another practice than the one that is named")
        return ep

    # ----------------------------- OUTBOUND ------------------------------ #
    @audited("task-changed", lambda task, **_: {"referral_id": _referral_id_from_task(task), "status": _one_of(TASK_STATUSES, task.get("status"))})
    @_one_at_a_time
    def handle_task_event(self, task: dict, *,
                          result_resources: list[dict] | None = None,
                          patient: dict | None = None, interim: bool = False) -> dict:
        """The dental system changed a Task: the referral's own, or the cancellation Task."""
        referral_id = _referral_id_from_task(task)
        ep = self._record_of(referral_id, _practices_named(task, referral_id))
        status = task.get("status", "")
        if ep and task.get("id") in ep.replaced_tasks:
            if status == "cancelled":           # by the bridge itself
                return {"referral_id": referral_id, "action": "no_outbound_for_status", "status": status, "loss_notes": [
                    f"Task/{task['id']} was replaced by a corrected referral: nothing was sent. To cancel the referral, cancel Task/{ep.task_id}."]}
            raise ValueError(f"Task/{task['id']} was replaced by a corrected referral: read that one, and answer Task/{ep.task_id}")
        answers_cancellation = _task_code(task) == "abort"
        if ep and ep.cancellation == "closing" and (status == "cancelled" if not answers_cancellation else
                                                    state_machine.cancellation_task_event(status) == "cancel-confirmed"):
            # The message went out the last time, and the FHIR server did not answer. Only that is done again.
            left = self._close(ep)
            return {"referral_id": referral_id, "action": "cancellation_closed", "event": "cancel-confirmed",
                    "business_status": ep.business_status,
                    "loss_notes": ["The other side was told earlier. No message was sent now; the FHIR was closed."] + left}
        if answers_cancellation:
            if not ep or ep.cancellation != "requested":
                raise ValueError(f"no cancellation is waiting for an answer: {referral_id}")
            event = state_machine.cancellation_task_event(status)
        else:
            event = state_machine.task_event(
                status, interim=interim, accepted=bool(ep and ep.accepted),
                initiated_by=ep.initiated_by if ep else None,
                cancel_requested=bool(ep and ep.cancellation == "requested"))
            if ep and (ep.cancellation in ("closing", "confirmed") or
                       (ep.initiated_by == "dental" and event != "cancel-request")):
                # Already closed, or our own copy of an answer the other side sent.
                event = None
        if not event:
            if answers_cancellation and status == "rejected":
                ep.cancellation = None
                ep.note("the receiver carries on; 360X has no message for that")
                self.store.save(ep)
            return {"referral_id": referral_id, "action": "no_outbound_for_status",
                    "status": status}

        context = _context_of(ep, referral_id)
        reason = None
        notes, loss_notes = _reply_notes(task)
        if event in ("decline", "cancel-request"):
            reason = _task_status_reason(task)
            if not reason:
                what = "declined" if event == "decline" else "cancelled"
                loss_notes.append(f"The referral is {what} without a reason: the doctor is not told why.")
        elif _task_status_reason(task):
            notes.append(f"Reason: {_task_status_reason(task)}")
        v2 = hl7v2.build_status(event, context, reason=reason, notes=notes)

        tx = state_machine.transaction(event, accepted=ep.accepted)
        documents: list[XdmDocument] = []
        if event in state_machine.WITH_DOCUMENT:
            # A medication list only points to the medicines: read those that did not come with it.
            on_record = request_to_fhir.patient_of(context.patient)
            result_resources = answer_text.with_listed(result_resources or [], self.fhir.read, self.fhir.fhir_address,
                                                       check=lambda res: _about_the_same_patient(patient, on_record, [res]))
            # Attachments (cases 2/3): pull via ARex and embed, or mint a capability link.
            prepared = attachments.prepare_outbound(
                answer_text.everything(result_resources or [])[0], cfg=self.config, fetcher=self.fetcher,
                links=self.links)
            loss_notes += _about_the_same_patient(patient, on_record, result_resources or [])
            cda, cda_notes = fhir_to_ccda.build_consultation_note(
                patient=(patient or {}) | {k: v for k, v in on_record.items() if v}, result_resources=result_resources or [],
                interim=interim, attachments=prepared.attachments, server=self.fhir.fhir_address)
            loss_notes = loss_notes + cda_notes + prepared.loss_notes
            documents.append(XdmDocument(id=f"{referral_id}-{tx}", mime_type="text/xml",
                                         content=cda))
        packaged = self._send(ep, tx, v2, documents)

        if event == "accept" or event == "interim":
            ep.accepted = True
        if event == "cancel-request":
            # Nothing is cancelled yet: the receiver has to confirm.
            ep.cancellation = "requested"
            ep.note(f"{tx} emitted (cancel-request); waiting for the receiver")
            self.store.save(ep)
            return self._outbound_result(ep, tx, event, packaged, loss_notes)
        if event == "cancel-confirmed":
            ep.cancellation, status = "closing", "cancelled"
        ep.status = status
        ep.business_status = state_machine.REPLIES[event].business_status
        ep.note(f"{tx} emitted ({event}); businessStatus={ep.business_status}")
        self.store.save(ep)             # the message is sent, whatever happens next
        if event == "cancel-confirmed":
            loss_notes = loss_notes + self._close(ep, task=answers_cancellation)
        return self._outbound_result(ep, tx, event, packaged, loss_notes)

    def _close(self, ep: Episode, *, task: bool = True) -> list[str]:
        """After a confirmed cancellation. The bridge acts for the sender, who has no FHIR: it closes the sender's
        copy. Until both writes are done the episode stays `closing`, and the same answer can be given again."""
        reason = "Cancelled at the sender's request"
        left = self._no_address(ep, task=task)
        if task and ep.task_id:             # otherwise the dental system closed the Task itself
            self._change("update_task_status", "Task", ep.task_id, left, "cancelled", reason=reason, business_status="cancelled")
        if ep.service_request_id:
            self._change("update_request_status", "ServiceRequest", ep.service_request_id, left, "revoked", reason=reason)
        ep.cancellation = "confirmed"
        ep.note("the referral is closed on the FHIR server")
        self.store.save(ep)
        return left

    def _send(self, ep: Episode, tx: str, v2: str, documents: list[XdmDocument]) -> Any:
        """Send to the other side. The episode keeps the addresses as the referral had
        them, so an answer to a medical referral swaps them."""
        sender, recipient = ep.sender_direct_address, ep.recipient_direct_address
        if ep.initiated_by == "medical":
            sender, recipient = recipient, sender
        return self._pack_and_send(OutboundEnvelope(
            transaction=tx, sender_direct_address=sender, recipient_direct_address=recipient,
            hl7v2=v2, documents=documents), ep.authority)

    def _pack_and_send(self, env: OutboundEnvelope, authority: str) -> Any:
        return self._send_package(env, self.codec.pack(env), authority)

    def _send_package(self, env: OutboundEnvelope, packaged: Any, authority: str) -> Any:
        v2 = hl7v2.parse(env.hl7v2)
        def send(package):
            if getattr(self.outbound, "holds_for_pickup", False):
                return self.store.put_in_mailbox(v2.referral_id, authority, env.transaction, v2.event, package)
            return self.outbound.send(package)
        self._logged("360x-sent", send, packaged, facts={
            "referral_id": v2.referral_id, "authority": authority, "transaction": env.transaction,
            "event": v2.event, "message_id": v2.control_id, "sender": env.sender_direct_address,
            "recipient": env.recipient_direct_address, "to": getattr(self.outbound, "name", None),
            "sha256": fingerprint(packaged)})
        return packaged

    def _on_a_server(self) -> bool:
        return self.fhir.reads_from == "fhir-server"

    def _not_told_where(self, *ids: str | None) -> list[str]:
        return [] if all(ids) or not self._on_a_server() else [
            "The FHIR server did not say where it stored the referral. Later changes of its status can not be written there."]

    def _no_address(self, ep: Episode, *, task: bool = True) -> list[str]:
        """For example a record from before the bridge could read where HAPI stores a referral."""
        gone = [kind for kind, known in (("Task", ep.task_id or not task), ("ServiceRequest", ep.service_request_id)) if not known]
        return [f"The bridge does not know where the {' and the '.join(gone)} of this referral {'are' if gone[1:] else 'is'} on "
                "the FHIR server: change the status there by hand."] if gone and self._on_a_server() else []

    def _first_still_open(self, known: Episode) -> list[str]:
        return ["This corrects an earlier referral, and the bridge does not know where that one is on the FHIR server: "
                "close it there by hand."] if self._no_address(known) else []

    def _change(self, call: str, kind: str, number: str, loss_notes: list[str], *args, **kw) -> dict | None:
        """A change of status; None if there is nothing to change. What is gone from the server can not be changed, and must not stop the message."""
        try:
            return self._fhir(call, number, *args, **kw)
        except BackendError as exc:
            if not exc.gone:
                raise
            loss_notes.append(f"{kind}/{number} is no longer on the FHIR server: this change was not written there.")
            return None

    def _replaces(self, known: Episode | None, bundle: dict) -> dict:
        """A corrected referral that goes to a FHIR server: it names the one that it replaces, which is closed after it is
        stored (`_close_replaced`). It is not overwritten: the dental system can have worked on it. For the Episode."""
        if not known or not self._on_a_server():
            return {}
        old = [a for a in (f"Task/{known.task_id}" if known.task_id else "",
                           f"ServiceRequest/{known.service_request_id}" if known.service_request_id else "")
               if a and self._is_there(a)]
        for e in bundle["entry"]:
            if e["resource"]["resourceType"] == "ServiceRequest":
                replaces = [{"reference": a} for a in old if a.startswith("ServiceRequest/")]
                e["resource"] |= {"replaces": replaces} if replaces else {}
        return {"replaced_tasks": known.replaced_tasks + ([known.task_id] if known.task_id else []),
                "to_close": known.to_close + old}

    def _is_there(self, address: str) -> bool:
        try:
            self.fhir.read(address)
        except BackendError as exc:
            if exc.gone:
                return False
            raise
        return True

    def _close_replaced(self, ep: Episode) -> None:
        """Until this is done, two referrals are open on the server."""
        for address in list(ep.to_close):
            kind, _, number = address.partition("/")
            why = "Replaced by a corrected referral with the same number"
            try:
                if kind == "Task":
                    self._fhir("update_task_status", number, "cancelled", reason=why, business_status="cancelled")
                else:
                    self._fhir("update_request_status", number, "revoked", reason=why)
            except BackendError as exc:
                if not exc.gone:
                    raise
            ep.to_close.remove(address)
            self.store.save(ep)

    def _fhir(self, call: str, what, *args, **kw):
        """One call that changes something on the FHIR side."""
        if call != "submit_referral_bundle" and not self.fhir.writes_status:
            return getattr(self.fhir, call)(what, *args, **kw)       # nothing is written: nothing to log
        whole = isinstance(what, dict)
        return self._logged("fhir-handed-on", getattr(self.fhir, call), what, *args, **kw, facts={
            "call": call, "id": None if whole else what, "sha256": fingerprint(what) if whole else None,
            "to": self.fhir.name + (" (dry run)" if self.fhir.reads_from == "dry-run" else "")})

    def _logged(self, action: str, call, *args, facts: dict, **kw):
        """Something leaves the bridge. When the call fails, it may have arrived all the same."""
        self.audit.left()
        try:
            out = call(*args, **kw)
        except Exception as exc:
            self.audit.add(action, **facts, result="unknown", error=type(exc).__name__)
            raise
        self.audit.add(action, **facts)
        return out

    @staticmethod
    def _outbound_result(ep: Episode, tx: str, event: str, packaged, loss_notes) -> dict:
        return {"referral_id": ep.referral_id, "transaction": tx, "event": event,
                "business_status": ep.business_status, "packaged": packaged,
                "loss_notes": loss_notes}

    # ------------------- receipt + capability-link retrieval -------------- #
    def refresh_receipt(self, referral_id: str, *, wait: bool = False) -> dict | None:
        """Read the backend's delivery receipt for this episode (ohia-test-server: the
        result of the server's ARex callback to the bridge), with its findings as loss
        notes. Read each time: the bridge keeps only the receipt's id."""
        ep = self.store.get(referral_id)
        if not ep or not ep.receipt_id:
            return None
        raw = self.fhir.get_receipt(ep.receipt_id, wait=wait)
        if not raw:
            return {"id": ep.receipt_id, "state": "submitted", "loss_notes": []}
        findings = raw.get("findings") or []
        receipt = {
            "id": ep.receipt_id, "state": raw.get("state"),
            "accepted": raw.get("accepted"), "manifestId": raw.get("manifestId"),
            "stoppedBecause": raw.get("stoppedBecause"), "findings": findings,
            "objects": raw.get("objects") or []}
        notes = []
        for f in findings:
            notes.append(f"ARex receipt finding {f.get('code')}: {f.get('message', '')}")
        if raw.get("stoppedBecause"):
            notes.append(f"ARex pull by the receiver stopped: {raw['stoppedBecause']}.")
        for o in raw.get("objects") or []:
            status = o.get("status")
            if status and status != "saved":
                notes.append(f"ARex receipt: object {o.get('entryId') or o.get('id') or '?'} "
                             f"was not retrieved by the receiver (status {status}).")
        if raw.get("state") in ("failed", "interrupted"):
            notes.append(f"ARex callback {raw['state']}: the referral is stored but no "
                         "images were retrieved.")
        return receipt | {"loss_notes": list(dict.fromkeys(notes))}

    def retrieve_attachment(self, token: str, requester: str | None = None) -> Retrieval:
        """A human clicked a capability link (attachments case 3): validate the token,
        pull the object via ARex NOW with the bridge's own client key, verify it and
        hand back the verified bytes for the caller to stream (never redirect). Every
        attempt is audit-logged. A retracted or expired manifest yields `gone`."""
        links = self.links
        if links is None:
            return Retrieval("invalid", 404, "This link is not valid.")
        try:
            claims = links.verify(token)
        except LinkExpired as exp:
            c = exp.claims
            links.record(c.get("i"), c.get("m"), c["e"].get("id"), "expired", requester)
            return Retrieval("gone", 410, "This link has expired.")
        except LinkInvalid:
            links.record(None, None, None, "invalid-token", requester)
            return Retrieval("invalid", 404, "This link is not valid.")
        tid, mid = claims["i"], claims["m"]
        entry = CapabilityLinks.entry_of(claims)
        if self.fetcher is None:
            links.record(tid, mid, entry.id, "no-fetcher", requester)
            return Retrieval("unavailable", 503,
                             "The bridge cannot retrieve this attachment right now.")
        self.audit.write("image-link-opened", token_id=tid, manifest=mid, entry=entry.id, requester=requester)
        try:
            result = self.fetcher.pull(mid, claims["b"], [entry])
        except Exception as exc:
            log.error("an attachment could not be fetched: %s at %s", type(exc).__name__, where(exc))
            links.record(tid, mid, entry.id, f"failed:{type(exc).__name__}", requester)
            return Retrieval("unavailable", 502, "The attachment could not be retrieved.")
        obj = result.objects[0] if result.objects else None
        gone_stops = ("MANIFEST_NOT_CURRENT", "TOKEN_REFUSED")
        if obj is not None and obj.status == "saved" and obj.data is not None:
            try:
                links.record(tid, mid, entry.id, "served", requester)
            except NotAudited as exc:
                raise NotRecorded("the image was fetched, and is not shown: the audit log could not be written") from exc
            return Retrieval("ok", 200, data=obj.data, content_type=obj.content_type,
                             filename=_safe_filename(entry.name, obj.content_type))
        if result.stopped_because in gone_stops or (
                obj is not None and obj.status in ("http-404", "http-410")):
            links.record(tid, mid, entry.id, f"gone:{result.stopped_because or obj.status}",
                         requester)
            return Retrieval("gone", 410,
                             "This attachment is no longer available. The sending "
                             "practice may have retracted it, or it has expired.")
        outcome = (obj.status if obj else None) or result.stopped_because or "failed"
        links.record(tid, mid, entry.id, f"failed:{outcome}", requester)
        return Retrieval("unavailable", 502,
                         "The attachment could not be retrieved or did not pass "
                         "verification, so it was not delivered.")

    @audited("appointment-changed", lambda **kw: {"referral_id": kw["referral_id"], "status": _one_of(APPOINTMENT_EVENTS, kw.get("event"))})
    @_one_at_a_time
    def handle_appointment_event(self, *, referral_id: str, no_show: bool = False,
                                 event: str | None = None,
                                 appointment_start: str | None = None,
                                 appointment_end: str | None = None,
                                 location: str | None = None,
                                 provider: str | None = None,
                                 appt_type: str | None = None,
                                 reason: str | None = None,
                                 reschedule: str | None = None,
                                 practice: str | None = None) -> dict:
        """The dental side booked, moved or cancelled an appointment, or the patient did not
        come: send PCC-60 or PCC-61. The appointment keeps its id from the first message on.
        `event` is booked | moved | cancelled | no-show; `no_show` is the older spelling.
        `practice`: who gave the referral's number (an OID, or a name), if two practices use the same one."""
        name = APPOINTMENT_EVENTS.get(event or ("no-show" if no_show else "booked"))
        if not name:
            raise ValueError(f"unknown appointment event: {event}")
        ep = self._record_of(referral_id, {practice} if practice else set())
        context = _context_of(ep, referral_id)
        if ep.initiated_by == "dental":
            raise ValueError("the practice that receives the referral books the appointment; "
                             f"referral {referral_id} was placed by the dental side")
        # "closing": the cancellation is confirmed, and still has to reach the FHIR server.
        if ep.cancellation in ("confirmed", "closing") or ep.business_status in ("cancelled", "declined"):
            raise ValueError(f"referral {referral_id} is closed: no appointment can be booked or changed")
        booked = ep.appointment or {}
        if name != "appointment-booked" and not booked:
            raise ValueError(f"no appointment was booked for referral {referral_id}")
        # A moved appointment needs its new time; the others repeat the time that was booked.
        moved = name in ("appointment-booked", "appointment-moved")
        start = appointment_start if moved else appointment_start or booked["start"]
        # The booked end belongs to the booked start.
        end = appointment_end if moved or appointment_start else appointment_end or booked.get("end")
        if not start:
            raise ValueError("the appointment time is missing")
        if end and hl7v2.to_utc(end) < hl7v2.to_utc(start):
            raise ValueError("the appointment ends before it starts")
        # A name in words is a name, not a number: "Dr. Samuel Okafor, DDS".
        plain = provider and "^" not in provider and not provider.strip().isdigit()
        who = hl7v2.Provider(family=provider.strip()) if plain else hl7v2.Provider.read(provider) if provider else booked.get("provider")
        if name == "appointment-booked":
            booked = {"id": uuid.uuid4().hex, "authority": f"{self.config.organization_oid}.3"}
        notes = [n for n in (
            f"Location: {location}" if location else "",
            f"Visit: {APPOINTMENT_TYPES.get(appt_type, appt_type)}" if appt_type else "",
            NOSHOW_REASONS.get(reason, reason) if reason else "",
            f"Reschedule: {reschedule}" if reschedule else "") if n]
        v2 = hl7v2.build_appointment(
            name, context, appointment_id=(booked["id"], booked["authority"]),
            start=start, end=end, provider=who, notes=notes)
        tx = state_machine.transaction(name, accepted=ep.accepted)
        packaged = self._send(ep, tx, v2, [])
        ep.appointment = {**booked, "start": start, "end": end, "provider": who}
        ep.accepted = True
        ep.business_status = state_machine.REPLIES[name].business_status
        ep.note(f"{tx} emitted ({name}); businessStatus={ep.business_status}")
        self.store.save(ep)
        return self._outbound_result(ep, tx, name, packaged, [])


def _safe_filename(name: str | None, content_type: str | None) -> str:
    import re
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "application/pdf": ".pdf",
           "text/plain": ".txt"}.get(content_type or "", ".bin")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", name or "attachment").strip("-.")[:60] or "attachment"
    return stem if stem.lower().endswith(ext) else stem + ext


# --------------------------------------------------------------------------- #
def _wrap_bundle(resources: list[dict]) -> dict:
    """Wrap plain resources as a FHIR transaction Bundle (POST each)."""
    entries = []
    for res in resources:
        # A key with "_" is the bridge's own, unless FHIR uses it: an extension on a plain value (`_end`)
        clean = {k: v for k, v in res.items() if not k.startswith("_") or isinstance(v, dict) and "extension" in v}
        request = {"method": "POST", "url": clean["resourceType"]}
        if clean["resourceType"] == "Appointment" and len(clean["identifier"]) > 1:
            # A later message about the same appointment updates it (conditional update).
            ident = clean["identifier"][1]
            query = quote(cow.token(ident.get("system", ""), ident["value"]), safe="")
            request = {"method": "PUT", "url": f"Appointment?identifier={query}"}
        entries.append({"fullUrl": res.get("_fullUrl"), "resource": clean,
                        "request": request})
    return {"resourceType": "Bundle", "type": "transaction", "entry": entries}


def _produced(bundle: dict) -> list[dict]:
    """The non-Provenance resources a bundle wrote."""
    return [e["resource"] for e in bundle.get("entry", [])
            if e.get("resource", {}).get("resourceType") != "Provenance"]


def _say_whose(resources: list[dict], referral_id: str, authority: str | None) -> None:
    """Who assigned the referral id, on everything that carries it: the number alone can be another
    practice's too. An OID is a second identifier; a name goes beside the number."""
    for r in resources:
        ids = r.get("identifier")
        mine = [i for i in ids if i.get("value") == referral_id] if authority and isinstance(ids, list) else []
        number = next((i for i in mine if i.get("system") == SYS_REFERRAL_ID), None)
        if not number:
            continue
        if not re.fullmatch(r"[0-2](\.\d+)+", authority):
            number["assigner"] = {"display": authority}
        elif not any(i.get("system") == f"urn:oid:{authority}" for i in mine):
            ids.append({"system": f"urn:oid:{authority}", "value": referral_id})


def _sr_id(resources: list[dict]) -> str | None:
    for res in resources:
        if res.get("resourceType") == "ServiceRequest":
            return res.get("id")
    return None


def _same_patient_as_the_request(ep: Episode | None, v2: hl7v2.V2Message, documents: list[XdmDocument] = (), *,
                                 read_first: bool = False) -> list[str]:
    """As `_compare_patient`. The dentist can have corrected the patient while the answer was under way: then it still
    has the birth date that the dentist wrote before. That is told, and not refused, until an answer has the new one."""
    if not ep or not ep.context:
        return _compare_patient(None, v2, documents, read_first=read_first)
    try:
        told = _compare_patient(ep.context.patient, v2, documents, read_first=read_first)
        if request_to_fhir.patient_to_compare(v2).get("birthDate"):        # it has the new one
            ep.earlier_patients.clear()
        return told
    except ValueError:
        for earlier in ep.earlier_patients:
            try:
                told = _compare_patient(earlier, v2, documents, read_first=read_first)
            except ValueError:
                continue
            return ["Check the patient: the message has another date of birth, the one that this referral gave before it was corrected."] + told
        raise


def _compare_patient(patient: str | None, v2: hl7v2.V2Message, documents: list[XdmDocument] = (), *,
                                 read_first: bool = False) -> list[str]:
    """A later message, and each document in it, must be about the patient of the referral. Returns what a
    person has to check. `read_first`: the first C-CDA is carried over. Nothing else in the package is."""
    now = request_to_fhir.patient_to_compare(v2)
    told, on_record = [], None
    if patient:
        on_record = request_to_fhir.patient_to_compare(patient)
        told += request_to_fhir.check_patient(now, on_record, "the message and the referral", later=True)
        if request_to_fhir.same_number(now, on_record):         # then each other number in them is this patient's too
            now["identifier"] = on_record["identifier"] = now["identifier"] + on_record["identifier"]
    else:
        told.append("Check the patient: the bridge does not know this referral, so it could not compare the patient with it.")
    left = 0
    for doc in documents:
        carried, read_first = read_first and "xml" in doc.mime_type, read_first and "xml" not in doc.mime_type
        left += not carried
        try:
            root = parse_cda(doc.content) if "xml" in doc.mime_type else None
        except ValueError:
            if carried:
                raise
            root = None
        if root is None:
            continue
        theirs = ccda_to_fhir.patient_of(root)
        born = ccda_to_fhir.birth_as_sent(root)
        if born and "birthDate" not in theirs:
            told.append(f"Check the patient: the date of birth in the document can not be read: \"{born}\".")
        told += request_to_fhir.check_patient(theirs, now, "the message and its document", later=True)
        if on_record:
            told += request_to_fhir.check_patient(theirs, on_record, "the document and the referral", later=True)
        if carried and root.find("v3:component/v3:nonXMLBody", ccda_to_fhir.NS) is not None:
            told.append(request_to_fhir.whose_file("file inside the document"))
    if left:
        told.append(f"{left} document{'s' if left > 1 else ''} in this message {'were' if left > 1 else 'was'} not carried over. "
                    "Ask the sender for it, or read the package itself.")
    return list(dict.fromkeys(told))


def _same_patient_as_before(patient: str, v2: hl7v2.V2Message | str) -> list[str]:
    """A corrected referral takes the place of the first. It may correct the patient's birth date or name,
    but it can not be about somebody else."""
    before, now = (request_to_fhir.patient_to_compare(x) for x in (patient, v2))
    what = "this referral and the one that it replaces"
    try:
        return request_to_fhir.check_patient(now, before, what, later=True)
    except ValueError as exc:
        if not request_to_fhir.same_number(now, before):
            raise
        return [f"Check the patient: {exc}. The patient number is the same."]


BRIDGE = "360X bridge"
EXAMPLE_RECIPIENT = "referrals@oncology.direct.example.org"


def _new_checks(ep: Episode, told: list[str], env: InboundEnvelope, v2: hl7v2.V2Message) -> bool:
    """False if they were written before: the same message can come again, also with another message number.
    The same words about another event, patient or file are new. The record keeps only a fingerprint."""
    mark = fingerprint("\n".join([v2.event, *(v2.get("PID", n) for n in (3, 5, 7)),
                                  *(hashlib.sha256(d.data).hexdigest() for d in env.documents), *told]))
    if not told or mark in ep.checks:
        return False
    ep.checks.append(mark)
    return True


def _tell_the_reader(resources: list[dict], told: list[str]) -> None:
    """The loss notes go back to the sender. What a person has to check must stand where the receiver reads."""
    words = "\n".join(told)
    for r in resources if told else ():
        kind = r["resourceType"]
        if kind in ("Task", "Communication"):       # apart from the sender's own words
            r["note"] = r.get("note", []) + [{"authorString": BRIDGE, "text": words}]
        elif kind in ("Appointment", "DocumentReference"):
            field = "comment" if kind == "Appointment" else "description"
            r[field] = "\n".join(x for x in (r.get(field), words) if x)


def _bare(practice: str) -> str:
    return practice.strip().removeprefix("urn:oid:")


def _part_of(a: str, b: str) -> bool:
    """One OID is the other, or stands under it: a practice numbers its referrals under its own OID."""
    return bool(a and b) and (a + ".").startswith(b + ".")


def _can_mean(practice: str, ep: Episode, our_oid: str) -> bool:
    """With one record: does this name its practice, in another way than as it numbers referrals? Or the dental
    side itself, which may give its Task the same number? Another number list of the practice is another clinic's."""
    sender, receiver = (ep.context.initiator, ep.context.recipient) if ep.context else (hl7v2.Party(), hl7v2.Party())
    ours = [our_oid] + ([receiver.oid] if ep.initiated_by == "medical" else [])
    return (practice in (sender.oid, _bare(ep.authority).rpartition(".")[0]) or any(_part_of(practice, x) for x in ours)
            and not (ep.initiated_by == "medical" and _part_of(practice, sender.oid))
            or request_to_fhir.plain(practice) in {request_to_fhir.plain(x) for x in (ep.authority, sender.name) if x})


def _practices_named(task: dict, referral_id: str) -> set[str]:
    """Who gave the referral's number, as the Task says it: an OID, or a name. As the bridge writes it (`_say_whose`)."""
    mine = [i for i in task.get("identifier", []) if i.get("value") == referral_id]
    return {i["system"] for i in mine if (i.get("system") or "").startswith("urn:oid:")} | {
        i["assigner"]["display"] for i in mine if i.get("system") == SYS_REFERRAL_ID and (i.get("assigner") or {}).get("display")}


def _stamp_provenance(bundle: dict) -> None:
    now = datetime.now(timezone.utc).isoformat()
    for e in bundle.get("entry", []):
        if e["resource"].get("resourceType") == "Provenance":
            e["resource"]["recorded"] = now


def _ids_from_response(response: dict) -> tuple[str | None, str | None]:
    ids = dict(address.split("/") for address in _addresses(response) if address)
    return ids.get("Task"), ids.get("ServiceRequest")


def _addresses(response: dict) -> list[str | None]:
    """Where each resource of a transaction was stored, as "Type/id", in the order of the entries. A server gives the
    resource back, or only its address."""
    out: list[str | None] = []
    for e in response.get("entry") or []:
        res = e.get("resource") or {}
        if res.get("id") and res.get("resourceType") not in (None, "OperationOutcome"):
            out.append(f"{res['resourceType']}/{res['id']}")
        else:
            m = re.search(r"(?:^|/)([A-Z][A-Za-z]+/[A-Za-z0-9\-.]{1,64})(?:/_history/[^/]+)?$", (e.get("response") or {}).get("location") or "")
            out.append(m[1] if m else None)
    return out


NO_RESULT = {"Patient", "Practitioner", "PractitionerRole", "Organization", "Provenance"}


def _stored_results(bundle: dict, response: dict) -> list[dict]:
    """The results of an answer as `Task.output`, by their address on the server."""
    return [{"type": {"text": kind}, "valueReference": {"reference": address}}
            for kind, address in zip((e["resource"]["resourceType"] for e in bundle.get("entry", [])), _addresses(response))
            if kind not in NO_RESULT and address and address.startswith(kind + "/")]


def _referral_id_from_task(task: dict) -> str:
    for ident in task.get("identifier", []):
        if ident.get("system") == "urn:ohia:referral-id":
            return ident["value"]
    return task.get("id", "unknown")


def _patient_ref(resources: list[dict]) -> str | None:
    for res in resources:
        if res.get("resourceType") == "Patient":
            return res.get("_fullUrl") or (
                f"Patient/{res['id']}" if res.get("id") else None)
    return None


def _task_code(task: dict) -> str | None:
    for coding in (task.get("code") or {}).get("coding", []):
        if coding.get("system") == "http://hl7.org/fhir/CodeSystem/task-code":
            return coding.get("code")
    return None


def _context_of(ep: Episode | None, referral_id: str) -> hl7v2.ReferralContext:
    """Every later message repeats the referral id and the patient as the request gave
    them. Without the request on record there is nothing correct to repeat."""
    if not ep or not ep.context:
        raise ValueError(f"the bridge has no request on record for referral {referral_id}, "
                         "so it cannot write a 360X message about it")
    return ep.context


def _context_for_new_referral(cfg: Settings, referral_id: str, *, rich: dict | None,
                              patient: dict | None,
                              service_request: dict | None) -> hl7v2.ReferralContext:
    """The context of a referral the dental side places."""
    oid = cfg.organization_oid
    if rich is not None:
        p = rich.get("patient") or {}
        ids = [(p["mrn"], f"{oid}.1")] if p.get("mrn") else []
        family, given = p.get("family") or "", p.get("given") or ""
        by, to = rich.get("referring_provider") or {}, rich.get("rendering_provider") or {}
        orderer = hl7v2.Provider(npi=by.get("npi") or "", family=by.get("name") or "")
        sender = by.get("organization")
        theirs = str(to.get("organization_oid") or "").strip().removeprefix("urn:oid:")
        if theirs and not _is_oid(theirs):
            raise ValueError(f"rendering_provider.organization_oid is not an OID: {theirs}")
        if theirs and theirs == oid:
            raise ValueError("rendering_provider.organization_oid is this practice's own OID: give the OID of the doctor's practice")
        recipient = hl7v2.Party(to.get("organization") or "", theirs)
    else:
        p = patient or {}
        ids = [(i["value"], (i.get("system") or f"{oid}.1").removeprefix("urn:oid:"))
               for i in p.get("identifier", []) if i.get("value")]
        name = (p.get("name") or [{}])[0]
        family, given = name.get("family") or "", " ".join(name.get("given") or [])
        by = (service_request or {}).get("requester") or {}
        npi = by.get("identifier") or {}
        orderer = hl7v2.Provider(npi=npi.get("value", "") if npi.get("system") == SYS_NPI
                                 else "", family=by.get("display") or "")
        sender, recipient = None, hl7v2.Party()
    return hl7v2.ReferralContext(
        referral_id=referral_id, authority=f"{oid}.2",
        placer_id=hl7v2.entity(referral_id, f"{oid}.2"),
        patient=hl7v2.patient_segment(ids, family=family, given=given,
                                      birth_date=p.get("birthDate") or "",
                                      gender=p.get("gender") or ""),
        orderer=orderer if orderer.npi or orderer.family else None,
        initiator=hl7v2.Party(sender or cfg.organization_name, oid), recipient=recipient)


def _is_oid(text: str) -> bool:
    return bool(re.fullmatch(r"[0-2](\.(0|[1-9]\d*))+", text or ""))


def _another_practice(before: hl7v2.Party, now: hl7v2.Party) -> bool:
    """By OID. If one of the two has none, by name: a missing OID can be added later."""
    if before.oid and now.oid:
        return before.oid != now.oid
    letters = lambda name: re.sub(r"[\W_]", "", request_to_fhir.plain(name))
    return bool(before.name and now.name and letters(before.name) != letters(now.name))


def _what_changed(patient: str, now: hl7v2.V2Message) -> set[str]:
    """What a corrected referral says differently about the patient. Something that is only added is no difference."""
    before = request_to_fhir.patient_to_compare(patient)
    after = request_to_fhir.patient_to_compare(now)
    name = lambda p: (p.get("name") or [{}])[0]
    return {what for what, read in (
        ("date of birth", lambda p: p.get("birthDate")), ("sex", lambda p: p.get("gender")),
        ("family name", lambda p: request_to_fhir.plain(name(p).get("family") or "")),
        ("first name", lambda p: request_to_fhir.plain(" ".join(name(p).get("given") or [])))) if read(before) and read(after) and read(before) != read(after)}


NOT_SOON = {"", "routine", "normal", "non-urgent", "nonurgent", "not urgent", "elective", "standard", "r"}


def _how_soon(rich: dict | None) -> tuple[dict | None, list[str]]:
    """In 360X a date says how soon, never a word such as "urgent": it means different things to different practices.
    So a word is not sent. Without a date nobody would know that it was said, so then the referral is refused."""
    if rich is None:
        return None, []
    rich, date, word = dict(rich), str(rich.get("needed_by") or "").strip(), str(rich.get("priority") or "").strip()
    rich.pop("priority", None)
    day = hl7v2.read_date(re.sub(r"^(\d{4}-\d\d-\d\d)[T ][\d:.]+(Z|[+-]\d\d:?\d\d)?$", r"\1", date)) if date else None
    if date and not (day and day.weekday_fits):
        raise ValueError(f"needed_by is not a date, or its weekday does not fit: {date}. Write it as YYYY-MM-DD")
    rich["needed_by"] = day.iso if day else None
    told = []
    if day and date not in (day.iso, day.iso.replace("-", "")):
        told.append(f"The date to be seen by was written \"{date}\". It is sent as {day.iso}.")
    if day and day.iso < (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat():     # west of UTC it can still be today
        told.append(f"The date to be seen by, {day.iso}, is in the past. Check it.")
    if word.lower() in ("", "routine"):
        return rich, told
    if not day and word.lower() in NOT_SOON:
        return rich, told + [f"The word \"{word}\" was not sent: in 360X only a date says how soon."]
    if not day:
        raise ValueError(f"a referral says how soon by a date, not by a word ({word}): give needed_by, the date "
                         "the patient should be seen by")
    return rich, told + [f"The word \"{word}\" was not sent. The date {day.iso} tells the doctor how soon."]


IN_AN_ORDER = ("MSH-4", "MSH-6", "ORC-2")
IN_A_DOCUMENT = ("the author's practice", "the information recipient", "the Patient Referral Act")


def _missing_oids(v2: hl7v2.V2Message | DocumentRequest, what_to_do: str, places: tuple = IN_AN_ORDER) -> list[str]:
    """360X names both practices, and who gave the referral's number, by OID. Without them no correct package can be made."""
    told = "The referral gives no OID for {}. 360X requires it. Without it, no message about this referral can be packed correctly for sending (XDM): {}."
    missing = [what for what, oid in ((f"the practice that sends it ({places[0]})", v2.sender.oid),
                                      (f"the practice that receives it ({places[1]})", v2.receiver.oid)) if not _is_oid(oid)]
    out = [told.format(", or for ".join(missing), what_to_do)] if missing else []
    if not _is_oid(v2.referral_authority):
        # The number and who gave it name the referral: with an OID added, it would come in as a second one.
        out.append(told.format(f"who gave the referral its number ({places[2]})", "ask the sender how to answer. If they send it again with "
                               "the OID, it comes in as a second referral, and this one has to be declined or cancelled"))
    return out


def _reason_text(service_request: dict | None) -> str | None:
    for reason in (service_request or {}).get("reasonCode") or []:
        if reason.get("text"):
            return reason["text"]
    return None


def _reply_notes(task: dict) -> tuple[list[str], list[str]]:
    """What the dental side said on the Task that 360X has no field for. It is sent as
    comments (NTE), and reported."""
    # The bridge's own notes are for the dental side, and are not sent as the dentist's words.
    there = [n for n in task.get("note") or [] if n.get("text")]
    notes = list(dict.fromkeys(n["text"] for n in there if n.get("authorString") != BRIDGE))
    loss = [f"The note by \"{BRIDGE}\" on the Task is not sent to the doctor. Your own words need a note of their own."
            ] if any(n.get("authorString") == BRIDGE for n in there) else []
    if task.get("status") in ("accepted", "in-progress"):
        owner = (task.get("owner") or {}).get("display")
        end = ((task.get("restriction") or {}).get("period") or {}).get("end")
        for label, value in (("Accepted by", owner), ("Expected by", end)):
            if value:
                notes.append(f"{label}: {value}")
                loss.append(f"{label} '{value}': 360X has no field for it; "
                            "sent as a comment (NTE)")
    return notes, loss


def _task_status_reason(task: dict) -> str | None:
    """The reason in words: 360X carries it as text (ORC-16)."""
    reason = task.get("statusReason") or {}
    coded = [DECLINE_REASONS.get(c.get("code")) or c.get("display") or f"code {c['code']}" for c in reason.get("coding", []) if c.get("code") or c.get("display")]
    return ": ".join(dict.fromkeys(x for x in (*coded, reason.get("text")) if x)) or None


# Words that say "the patient", or what a number is, and name nobody: "Patient of record", "MRN 1234".
NOT_A_NAME = {"patient", "the", "this", "of", "record", "self", "unknown", "unnamed", "dental", "test",
              "mrn", "id", "no", "nr", "number", "chart", "account", "room",
              "dob", "born", "male", "female", "years", "old", "yo"}


def _about_the_same_patient(patient: dict | None, on_record: dict, results: list[dict]) -> list[str]:
    """The answer goes into this patient's record at the doctor's: another patient's result is refused. Where the
    bridge can not compare, it says so."""
    everything, book = answer_text.everything(results)
    what, loss = "the answer and the referral", []
    for p in ([patient] if patient else []) + [r for r in everything if r.get("resourceType") == "Patient"]:
        loss += request_to_fhir.same_patient(p, on_record, what)
    family = request_to_fhir.plain((on_record.get("name") or [{}])[0].get("family") or "")
    mine, seen = f"Patient/{patient['id']}" if patient and patient.get("id") else "", {}
    for r in everything:
        subject = r.get("subject") or r.get("patient")
        if not isinstance(subject, dict):
            continue
        if subject.get("identifier"):
            loss += request_to_fhir.same_patient({"identifier": [subject["identifier"]]}, on_record, what)
        address = answer_text.address_of(subject.get("reference") or "")
        kind = answer_text.about(subject)
        if kind not in ("", "Patient"):
            loss.append(f"A result ({r['resourceType']}) is about a {kind}, not about the patient.")
            continue
        number = subject.get("identifier") or {}
        fits = mine and address == mine or any((i["system"], i["value"]) == (number.get("system"), number.get("value")) for i in on_record.get("identifier", []))
        name = request_to_fhir.plain(subject.get("display") or "")
        # A part with a digit is a number, also "A12B7": no name.
        parts = [x for x in re.split(r"[\s,;^|/_()]+", name) if not re.search(r"\d", x)]
        words = set(re.findall(r"[^\W\d_]+", " ".join(parts))) - NOT_A_NAME
        if words and family and family not in name:
            # One word may be a nickname or a user's name: a person checks it. A whole name of somebody else is refused.
            if len(words) > 1 and not fits and not any(request_to_fhir.plain(g) in name for g in on_record["name"][0].get("given", [])):
                raise ValueError(f"{what} are about different patients: a {r['resourceType']} is about somebody with another name")
            loss.append(f"Check the patient: a result ({r['resourceType']}) gives another name than the referral.")
        if not address or book.get(address, {}).get("resourceType") == "Patient":
            continue                            # that Patient was compared above
        if mine and address.startswith("Patient/") and address != mine:
            raise ValueError(f"{what} are about different patients: a {r['resourceType']} is about {address}, and the patient is {mine}")
        if address != mine:
            seen.setdefault(address.split("/")[0] if address.startswith("Patient/") else "urn", set()).add(address)
    if any(len(x) > 1 for x in seen.values()):
        raise ValueError("the results are about more than one patient")
    if seen:
        loss.append("The bridge can not check that the results are about the patient of the referral: they only point to "
                    + ", ".join(sorted(a for x in seen.values() for a in x)) + ".")
    return list(dict.fromkeys(loss))
