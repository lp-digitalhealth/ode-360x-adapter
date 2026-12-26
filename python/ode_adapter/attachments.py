"""Attachments through the engine (spec/mapping/attachments.md).

Case 1 (inbound, physician -> dentist): `InboundAttachmentHandler` takes the
`observationMedia` extracted from the Referral Note CDA and delivers it per
`attachment_delivery` — an inline DocumentReference, or an ARex manifest `List` +
content-entry DocumentReferences served by the bridge's own content server.

Cases 2/3 (outbound, dentist -> physician): `prepare_outbound` reads an ARex manifest
and its content entries (or inline DocumentReferences) from the task-event, pulls the
small objects through the `ContentFetcher` (verified) for embedding, and mints a
capability link for the large ones. Every degraded path produces a loss note.
"""
from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import answer_text, arex_common as ac
from .capability_links import CapabilityLinks
from .config import Settings
from .ports import (ContentEntry, ContentFetcher, ContentPublisher, PublishObject)
from .registry import register  # noqa: F401  (kept for plugin authors)


# --------------------------------------------------------------------------- #
# Case 1: inbound
# --------------------------------------------------------------------------- #
@dataclass
class EmbeddedMedia:
    """One `observationMedia` extracted from the inbound CDA."""
    id: str
    title: str
    declared_type: str | None
    data: bytes | None = None
    problem: str | None = None       # set when nothing could be extracted

    @property
    def size(self) -> int:
        return len(self.data or b"")

    @property
    def sha256(self) -> str | None:
        return ac.sha256_hex(self.data) if self.data is not None else None


def _urn() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


class InboundAttachmentHandler:
    """Callable used by ccda_to_fhir.transform_referral_note after the ServiceRequest
    and Task exist. Appends the attachment resources to the bundle entries and links
    them to the referral and patient. Returns loss notes."""

    def __init__(self, cfg: Settings, publisher: ContentPublisher | None = None,
                 registry=None):
        self.cfg = cfg
        self.publisher = publisher
        self.registry = registry
        self.manifest_ids: list[str] = []

    def __call__(self, media: list[EmbeddedMedia], ctx: dict) -> list[str]:
        notes: list[str] = []
        ok: list[tuple[EmbeddedMedia, str]] = []
        ceiling = self.cfg.attachment_inbound_max_bytes
        for m in media:
            label = m.title or m.id
            if m.problem or m.data is None:
                notes.append(f"Embedded image '{label}' could not be extracted "
                             f"({m.problem or 'no data'}); not delivered.")
                continue
            if m.size > ceiling:
                notes.append(
                    f"Embedded image '{label}' ({m.size} bytes) exceeds the inbound "
                    f"ceiling ({ceiling} bytes); not delivered. The sender is expected "
                    "to downsample or omit large images.")
                continue
            real = ac.sniff(m.data, m.declared_type)
            declared = ac.base_type(m.declared_type)
            if real is None:
                notes.append(f"Embedded image '{label}' declares '{m.declared_type}' but "
                             "its bytes are not a JPEG, PNG, PDF or plain text "
                             "(ATTACHMENT_KIND_NOT_RECOGNISED); delivered as declared.")
                ctype = declared or "application/octet-stream"
            else:
                if declared and declared != real:
                    notes.append(f"Embedded image '{label}' declares '{m.declared_type}' "
                                 f"but its bytes are {real} (CONTENT_TYPE_MISMATCH); "
                                 f"delivered as {real}.")
                ctype = real
            ok.append((m, ctype))
        if not ok:
            return notes

        mode = self.cfg.resolved_attachment_delivery()
        if mode == "arex":
            if self.publisher is None or not self.publisher.serves_content:
                notes.append("attachment_delivery=arex but no ARex content publisher is "
                             "configured; embedded images were not delivered.")
                return notes
            return notes + self._deliver_arex(ok, ctx)
        return notes + self._deliver_inline(ok, ctx)

    # -- inline -------------------------------------------------------------- #
    def _deliver_inline(self, ok, ctx) -> list[str]:
        import base64
        notes = []
        for m, ctype in ok:
            dr = {"resourceType": "DocumentReference", "_fullUrl": _urn(),
                  "status": "current",
                  "type": {"text": m.title or "Embedded image"},
                  "date": ac.iso(ac.utcnow()),
                  "subject": {"reference": ctx["patient_url"]},
                  "context": {"related": [{"reference": ctx["service_request_url"]}]},
                  "content": [{"attachment": {
                      "contentType": ctype, "size": m.size,
                      "title": m.title or m.id,
                      "data": base64.b64encode(m.data).decode("ascii")}}]}
            ctx["entries"].append(_entry("POST", "DocumentReference", dr))
            ctx["service_request"].setdefault("supportingInfo", []).append(
                {"reference": dr["_fullUrl"]})
            notes.append(f"Image '{m.title or m.id}' received embedded in the CDA; "
                         "surfaced to the receiver as an inline DocumentReference "
                         f"({m.size} bytes, SHA-256 {m.sha256}).")
        return notes

    # -- ARex ---------------------------------------------------------------- #
    def _deliver_arex(self, ok, ctx) -> list[str]:
        cfg = self.cfg
        client_id = cfg.arex_receiver_client_id
        org = None
        client = self.registry.find(client_id) if self.registry else None
        if client is not None:
            org = client.organization_for(cfg.ode_use_case)
        if not org:
            return [f"ARex receiver client '{client_id}' is not registered with the "
                    "bridge (or plays no organization); embedded images were not "
                    "delivered. Register it in the ARex client registry."]
        res = self.publisher.publish(
            ctx["referral_id"], org, client_id,
            [PublishObject(m.data, ctype, m.title or m.id) for m, ctype in ok])
        manifest = copy.deepcopy(res.manifest)
        entries = copy.deepcopy(res.entries)
        manifest["subject"] = {"reference": ctx["patient_url"]}
        for dr in entries:
            dr["subject"] = {"reference": ctx["patient_url"]}
            dr["context"] = {"related": [{"reference": ctx["service_request_url"]}]}
        manifest_ref = f"List/{res.manifest_id}"
        ctx["entries"].append({"fullUrl": _urn(),
                               "resource": manifest,
                               "request": {"method": "PUT", "url": manifest_ref}})
        for dr in entries:
            ctx["entries"].append({"fullUrl": _urn(), "resource": dr,
                                   "request": {"method": "PUT",
                                               "url": f"DocumentReference/{dr['id']}"}})
        ctx["service_request"].setdefault("supportingInfo", []).append(
            {"reference": manifest_ref})
        ctx["task"].setdefault("input", []).append({
            "type": {"text": "ARex attachment manifest"},
            "valueReference": {"reference": manifest_ref}})
        self.manifest_ids.append(res.manifest_id)
        return [f"Image '{m.title or m.id}' received embedded in the CDA; published to "
                f"the receiver as an ARex manifest entry (manifest {res.manifest_id}, "
                f"{m.size} bytes, SHA-256 {m.sha256}, expires {res.expires})."
                for m, _ in ok]


def _entry(method: str, url: str, resource: dict) -> dict:
    return {"fullUrl": resource["_fullUrl"],
            "resource": {k: v for k, v in resource.items() if not k.startswith("_")},
            "request": {"method": method, "url": url}}


# --------------------------------------------------------------------------- #
# Cases 2/3: outbound
# --------------------------------------------------------------------------- #
@dataclass
class OutboundAttachment:
    kind: str                       # "embed" | "link"
    title: str
    content_type: str
    size: int
    sha256: str
    data: bytes | None = None       # embed
    url: str | None = None          # link
    expires: str | None = None      # link


@dataclass
class OutboundResult:
    attachments: list[OutboundAttachment] = field(default_factory=list)
    loss_notes: list[str] = field(default_factory=list)
    findings: list[dict] = field(default_factory=list)


def flatten(resources: list[dict]) -> list[dict]:
    out: list[dict] = []
    for r in resources or []:
        if r.get("resourceType") == "Bundle":
            out.extend(flatten([e.get("resource") for e in r.get("entry", [])
                                if e.get("resource")]))
        else:
            out.append(r)
    return out


def content_entry_of(dr: dict) -> ContentEntry | None:
    contents = dr.get("content") or []
    att = (contents[0] or {}).get("attachment") if contents else None
    if not att:
        return None
    return ContentEntry(id=dr.get("id") or "", url=att.get("url") or "",
                        content_type=att.get("contentType"), size=att.get("size"),
                        sha256=ac.read_digest(att),
                        name=att.get("title") or (dr.get("type") or {}).get("text"))


def prepare_outbound(result_resources: list[dict], *, cfg: Settings,
                     fetcher: ContentFetcher | None,
                     links: CapabilityLinks | None) -> OutboundResult:
    """Cases 2 and 3 for everything attachment-like in `result_resources`."""
    out = OutboundResult()
    res = flatten(result_resources)
    manifests = [r for r in res if ac.is_manifest(r)]
    drs, held = [], set()
    for d in (r for r in res if r.get("resourceType") == "DocumentReference"):
        att = ((d.get("content") or [{}])[0] or {}).get("attachment") or {}
        name = att.get("title") or d.get("description") or d.get("id") or "attachment"
        if "entered-in-error" in (d.get("status"), d.get("docStatus")) or answer_text.has_modifier(d):
            why = "has an extension that changes its meaning" if answer_text.has_modifier(d) else "was entered in error"
            out.loss_notes.append(f"Attachment '{name}' {why}: not sent.")
            held.add(f"DocumentReference/{d.get('id')}")
            continue
        if d.get("status") == "superseded":
            out.loss_notes.append(f"Attachment '{name}' was replaced by a newer one. It is sent, and marked as replaced.")
            d = d | {"content": [d["content"][0] | {"attachment": att | {"title": f"REPLACED BY A NEWER ONE: {name}"}}, *d["content"][1:]]} if att else d
        if len(d.get("content") or []) > 1:
            out.loss_notes.append(f"Attachment '{name}' has {len(d['content'])} files. Only the first is sent.")
        drs.append(d)
    threshold = cfg.attachment_embed_max_bytes
    claimed: set[str] = set()

    for man in manifests:
        facts = ac.ManifestFacts.of(man)
        if man.get("status") == "entered-in-error" or answer_text.has_modifier(man):
            out.loss_notes.append(f"ARex manifest {man.get('id')} was entered in error, or has an extension that changes its meaning: its files are not sent.")
            claimed |= set(facts.entries)
            continue
        by_id = {f"DocumentReference/{d.get('id')}": d for d in drs if d.get("id")}
        entries: list[ContentEntry] = []
        for ref in sorted(set(facts.entries) - held):
            dr = by_id.get(ref)
            ce = content_entry_of(dr) if dr else None
            if ce is None:
                out.findings.append({"code": "ENTRY_INCOMPLETE", "message": ref})
                out.loss_notes.append(f"ARex manifest {man.get('id')}: content entry "
                                      f"{ref} is missing from the payload "
                                      "(ENTRY_INCOMPLETE); not carried.")
                continue
            claimed.add(ref)
            entries.append(ce)
        _handle_manifest(out, man, facts, entries, threshold, fetcher, links)

    for d in drs:
        if f"DocumentReference/{d.get('id')}" in claimed:
            continue
        att = ((d.get("content") or [{}])[0] or {}).get("attachment") or {}
        title = att.get("title") or (d.get("type") or {}).get("text") or d.get("id") or "attachment"
        if att.get("data"):
            _handle_inline(out, att, title, threshold)
        elif att.get("url") and (ac.is_content_entry(d) or ac.read_digest(att)):
            out.findings.append({"code": "ENTRY_NOT_IN_A_MANIFEST", "message": d.get("id")})
            out.loss_notes.append(f"Attachment '{title}' is an ARex content entry that no "
                                  "manifest lists (ENTRY_NOT_IN_A_MANIFEST); not pulled.")
        else:
            out.loss_notes.append(f"Attachment '{title}' has no file that the bridge can send: not carried.")
    for r in res:
        if answer_text.is_held_back(r):
            continue                            # its text is not sent either, and a loss note says so
        for att in r.get("presentedForm") or []:            # a report as a file
            title = att.get("title") or (r.get("code") or {}).get("text") or "report"
            if att.get("data"):
                _handle_inline(out, att, title, threshold)
            else:
                out.loss_notes.append(f"Report '{title}' has no file that the bridge can send: not carried.")
    out.loss_notes += [f"{r['resourceType']} '{r.get('id') or 'without a number'}' is not carried: send a file as a DocumentReference."
                       for r in res if r.get("resourceType") in ("Media", "Binary")]
    return out


def _handle_inline(out: OutboundResult, att: dict, title: str, threshold: int) -> None:
    import base64
    try:
        data = base64.b64decode(att["data"], validate=False)
    except Exception:
        out.loss_notes.append(f"Attachment '{title}' has undecodable inline data; not carried.")
        return
    real = ac.sniff(data, att.get("contentType"))
    ctype = real or ac.base_type(att.get("contentType")) or "application/octet-stream"
    if len(data) > threshold:
        out.loss_notes.append(
            f"Attachment '{title}' ({len(data)} bytes) is inline FHIR data above the embed "
            f"threshold ({threshold} bytes) and has no ARex manifest to link to; not "
            "carried. Publish it under an ARex manifest to deliver it by link.")
        return
    out.attachments.append(OutboundAttachment(
        "embed", title, ctype, len(data), ac.sha256_hex(data), data=data))
    out.loss_notes.append(f"Image '{title}' carried from inline FHIR data as embedded "
                          "CDA narrative (no retrieval needed).")


def _handle_manifest(out: OutboundResult, man: dict, facts: ac.ManifestFacts,
                     entries: list[ContentEntry], threshold: int,
                     fetcher: ContentFetcher | None,
                     links: CapabilityLinks | None) -> None:
    mid = man.get("id") or ""
    if not entries:
        return
    first = entries[0].url or ""
    i = first.find("/Binary/")
    base = first[:i] if i >= 0 else None
    expires = ac.parse_instant(facts.expires)
    small = [e for e in entries if e.size is not None and e.size <= threshold]
    large = [e for e in entries if e not in small]

    if small:
        if fetcher is None:
            out.loss_notes.append(f"No ARex content fetcher is configured; {len(small)} "
                                  f"image(s) of manifest {mid} were not carried.")
        else:
            result = fetcher.pull(mid, base, small, embedded_manifest=man)
            for f in result.findings:
                out.findings.append({"code": f.code, "message": f.message})
                out.loss_notes.append(f"ARex finding {f.code} (manifest {mid}): {f.message}")
            if result.state == "stopped":
                out.loss_notes.append(
                    f"ARex pull of manifest {mid} stopped ({result.stopped_because}); "
                    f"{len(small)} image(s) were not retrieved.")
            by_id = {o.entry_id: o for o in result.objects}
            for e in small:
                o = by_id.get(e.id)
                title = e.name or e.id
                if o is not None and o.status == "saved" and o.data is not None:
                    out.attachments.append(OutboundAttachment(
                        "embed", title, o.content_type or "application/octet-stream",
                        o.size, o.sha256 or "", data=o.data))
                    out.loss_notes.append(
                        f"Image '{title}' pulled via ARex, digest verified; carried as "
                        "embedded CDA narrative.")
                elif result.state != "stopped":
                    out.loss_notes.append(
                        f"Image '{title}' was not carried: ARex pull status "
                        f"'{o.status if o else 'not-pulled'}'.")

    for e in large:
        title = e.name or e.id
        link = None
        if links is not None and base and e.url and e.sha256 and e.size is not None:
            link = links.mint(mid, base, e, expires)
        if link is None:
            why = ("no bridge_public_base_url is configured" if links is None else
                   "the manifest has expired or its entry is incomplete")
            out.loss_notes.append(
                f"Image '{title}' ({e.size} bytes) is above the embed threshold "
                f"({threshold} bytes) but no capability link could be minted ({why}); "
                "not carried.")
            continue
        out.attachments.append(OutboundAttachment(
            "link", title, ac.base_type(e.content_type) or "application/octet-stream",
            e.size or 0, e.sha256 or "", url=link.url, expires=ac.iso(link.expires)))
        out.loss_notes.append(
            f"Image '{title}' available at {link.url}; expires {ac.iso(link.expires)}; "
            "human retrieval; bridge pulls via ARex.")
