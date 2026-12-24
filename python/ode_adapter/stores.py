"""Correlation store + directory — core stateful services.

These are infrastructure the engine owns (not ports), but both are written behind
simple classes so they can be subclassed for a persistent store or a real provider
directory without touching the engine.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone

from .config import settings
from .hl7v2 import ReferralContext


@dataclass
class Episode:
    referral_id: str
    direct_message_id: str
    submission_set_id: str
    sender_direct_address: str
    recipient_direct_address: str
    task_id: str | None = None
    service_request_id: str | None = None
    status: str = "requested"
    # COW: granular dental business-status (see config.COW_BUSINESS_STATUS).
    business_status: str | None = None
    # Which side opened this episode in the harness: "dental" or "medical".
    initiated_by: str | None = None
    created: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    history: list[str] = field(default_factory=list)
    # The FHIR the bridge wrote for this episode, so a harness "inbox" can read it
    # (in dry-run there is no live server to query). Newest last.
    inbox: list[dict] = field(default_factory=list)
    # Loss notes the bridge emitted for this episode (dental content degraded, images
    # delivered by a non-inline path, receipt findings ...). Newest last, de-duplicated.
    loss_notes: list[str] = field(default_factory=list)
    # ARex manifests the bridge published for this episode (inbound images).
    manifest_ids: list[str] = field(default_factory=list)
    # The ODE Native server's delivery receipt (ohia-test-server): id + last state read.
    receipt_id: str | None = None
    receipt: dict | None = None
    # The request as received, to know it when it comes again, and the file written for it.
    received: str | None = field(default=None, repr=False)
    file: str | None = None
    # What every later 360X message repeats: ids, patient, the two practices.
    context: ReferralContext | None = None
    # The receiver has accepted. A decline is part of PCC-55 before this, PCC-56 after.
    accepted: bool = False
    # A cancellation is a request until the receiver confirms: None | requested | confirmed.
    cancellation: str | None = None
    cancellation_task_id: str | None = None
    # The appointment last notified: {"id", "authority", "start", "end", "provider"}.
    appointment: dict | None = None

    def add_loss_notes(self, notes) -> None:
        for n in notes or []:
            if n not in self.loss_notes:
                self.loss_notes.append(n)

    def note(self, msg: str) -> None:
        self.history.append(f"{datetime.now(timezone.utc).isoformat()} {msg}")

    def add_to_inbox(self, resources: list[dict]) -> None:
        for res in resources or []:
            self.inbox.append({k: v for k, v in res.items()
                               if not k.startswith("_")})


class CorrelationStore:
    """In-memory episode store. Subclass for SQLite/Postgres in production
    (episodes must outlive restarts and tolerate late/out-of-order messages).

    A referral id is only unique together with who assigned it, so that is the key.
    """

    def __init__(self):
        self._episodes: dict[tuple[str, str], Episode] = {}

    def create(self, ep: Episode) -> Episode:
        self._episodes[(ep.referral_id, ep.context.authority if ep.context else "")] = ep
        return ep

    def get(self, referral_id: str, authority: str | None = None) -> Episode | None:
        """Without an authority (the FHIR side does not carry one), the id alone must be
        enough: two practices using the same number is an error, not a guess."""
        if authority:
            return (self._episodes.get((referral_id, authority))
                    or self._episodes.get((referral_id, "")))
        found = [e for (rid, _), e in self._episodes.items() if rid == referral_id]
        if len(found) > 1:
            raise ValueError(f"referral id {referral_id} was used by more than one practice")
        return found[0] if found else None

    def all(self) -> list[dict]:
        return [{k: v for k, v in asdict(e).items() if k != "received"} for e in self._episodes.values()]


class Directory:
    """Direct address <-> ODE Native endpoint / identity. Seed statically here;
    back with a real provider directory (DNS+LDAP / FHIR Endpoint) in production."""

    def __init__(self, mappings: dict[str, str] | None = None):
        self._direct_to_fhir = mappings or {}

    def fhir_endpoint_for(self, direct_address: str) -> str:
        return self._direct_to_fhir.get(direct_address, settings.ode_native_base_url)
