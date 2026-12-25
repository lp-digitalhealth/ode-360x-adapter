"""Referral records + directory — core stateful services.

The bridge passes clinical data on and does not keep it. For each referral it keeps only what
it needs to match the next message and to write one: see `Episode`.

`CorrelationStore` holds the records in memory; `SqliteStore` holds them in a file, so they
outlive a restart. To use another database, subclass `CorrelationStore` and replace the four
methods marked "storage", then pass the store to `Adapter(store=...)`.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import settings
from .hl7v2 import Party, Provider, ReferralContext

# Task statuses after which nothing more is expected.
CLOSED = ("completed", "rejected", "cancelled", "failed")


@dataclass
class Episode:
    """The record of one referral. It identifies the patient (`context.patient`), and it holds no
    clinical content. Keep it so: no FHIR, no documents, no message text, and no loss notes,
    which quote medications and the sender's comments."""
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
    # When the referral was closed. The record is deleted a set time after this.
    closed: str | None = None
    history: list[str] = field(default_factory=list)
    # ARex manifests the bridge published for this episode (inbound images).
    manifest_ids: list[str] = field(default_factory=list)
    # The ODE Native server's delivery receipt (ohia-test-server): its id.
    receipt_id: str | None = None
    # SHA-256 of the request as received, to know it when it comes again; how many loss notes
    # its answer had; and the file written for it.
    received_sha256: str | None = None
    loss_count: int = 0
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

    def note(self, msg: str) -> None:
        self.history.append(f"{datetime.now(timezone.utc).isoformat()} {msg}")

    @property
    def authority(self) -> str:
        return self.context.authority if self.context else ""


class CorrelationStore:
    """The referral records, in memory: gone after a restart.

    A referral id is only unique together with who assigned it, so that is the key. A changed
    record is kept only after `save`.
    """

    def __init__(self, keep_days: float = 90):
        if keep_days < 0:
            raise ValueError("the days to keep a closed referral can not be less than 0")
        self.keep_days = keep_days
        self._episodes: dict[tuple[str, str], Episode] = {}

    def save(self, ep: Episode) -> Episode:
        ep.closed = (ep.closed or _now()) if ep.status in CLOSED else None
        self._put(ep)
        self.delete_old()
        return ep

    def get(self, referral_id: str, authority: str | None = None) -> Episode | None:
        """Without an authority (the FHIR side does not carry one), the id alone must be
        enough: two practices using the same number is an error, not a guess."""
        self.delete_old()
        found = {e.authority: e for e in self._find(referral_id)}
        if authority:
            return found.get(authority) or found.get("")
        if len(found) > 1:
            raise ValueError(f"referral id {referral_id} was used by more than one practice")
        return next(iter(found.values()), None)

    def all(self) -> list[dict]:
        self.delete_old()
        return [asdict(e) for e in self._find()]

    def delete_old(self) -> None:
        """Delete what was closed longer ago than `keep_days`. Runs whenever the store is used."""
        self._delete_closed_before(_now(-self.keep_days))

    # ------------------------------ storage ------------------------------ #
    def _put(self, ep: Episode) -> None:
        self._episodes[(ep.referral_id, ep.authority)] = ep

    def _find(self, referral_id: str | None = None) -> list[Episode]:
        """The records with this referral id, or all of them, oldest first."""
        return [e for (rid, _), e in list(self._episodes.items()) if referral_id in (None, rid)]

    def _delete_closed_before(self, when: str) -> None:
        for key, e in list(self._episodes.items()):
            if e.closed and e.closed < when:
                self._episodes.pop(key, None)

    def close(self) -> None:
        pass


class SqliteStore(CorrelationStore):
    """The referral records in one SQLite file, which one bridge at a time can use.

    The file is not encrypted, and it identifies patients: keep it on an encrypted disk. Only the
    user the bridge runs as can read it, and what is deleted is overwritten.
    """

    def __init__(self, path: str | Path, keep_days: float = 90):
        super().__init__(keep_days)
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False, timeout=2)
        try:
            self._db.execute("PRAGMA journal_mode=TRUNCATE")
            self._db.execute("PRAGMA secure_delete=ON")
            # Held until `close`: two bridges on one file would overwrite each other's records.
            self._db.execute("PRAGMA locking_mode=EXCLUSIVE")
            self._db.execute("BEGIN EXCLUSIVE")
            self._db.execute("CREATE TABLE IF NOT EXISTS referral (referral_id TEXT, authority TEXT, "
                             "closed TEXT, record TEXT NOT NULL, PRIMARY KEY (referral_id, authority))")
            self._db.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            self._db.close()
            if "locked" in str(exc):
                raise RuntimeError(f"{self.path} is in use by another bridge. Run one process for each file.") from exc
            raise
        self.delete_old()

    def _put(self, ep: Episode) -> None:
        with self._lock:
            self._db.execute("INSERT INTO referral VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET "
                             "closed = excluded.closed, record = excluded.record",
                             (ep.referral_id, ep.authority, ep.closed, json.dumps(asdict(ep), ensure_ascii=False)))

    def _find(self, referral_id: str | None = None) -> list[Episode]:
        with self._lock:
            rows = self._db.execute("SELECT record FROM referral WHERE ?1 IS NULL OR referral_id = ?1 "
                                    "ORDER BY rowid", (referral_id,)).fetchall()
        return [_read(json.loads(row[0])) for row in rows]

    def _delete_closed_before(self, when: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM referral WHERE closed < ?", (when,))

    def close(self) -> None:
        with self._lock:
            self._db.close()


def _now(days: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="microseconds")


def _read(record: dict) -> Episode:
    """A record from another version of the bridge can have a field that this one does not know."""
    ep = Episode(**{f.name: record[f.name] for f in fields(Episode) if f.name in record})
    if ep.context:
        c = ep.context
        ep.context = ReferralContext(**c | {
            "orderer": Provider(**c["orderer"]) if c["orderer"] else None,
            "initiator": Party(**c["initiator"]), "recipient": Party(**c["recipient"])})
    if ep.appointment and ep.appointment.get("provider"):
        ep.appointment["provider"] = Provider(**ep.appointment["provider"])
    return ep


class Directory:
    """Direct address <-> ODE Native endpoint / identity. Seed statically here;
    back with a real provider directory (DNS+LDAP / FHIR Endpoint) in production."""

    def __init__(self, mappings: dict[str, str] | None = None):
        self._direct_to_fhir = mappings or {}

    def fhir_endpoint_for(self, direct_address: str) -> str:
        return self._direct_to_fhir.get(direct_address, settings.ode_native_base_url)
