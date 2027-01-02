"""Referral records + directory — core stateful services.

The bridge passes clinical data on and does not keep it, except in the `mailbox`, if that is how it sends. For each referral it keeps only what
it needs to match the next message and to write one: see `Episode`.

`CorrelationStore` holds the records in memory; `SqliteStore` holds them in a file, so they
outlive a restart. To use another database, subclass `CorrelationStore` and replace the
methods marked "storage", then pass the store to `Adapter(store=...)`.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import sqlite3
import threading
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .audit import NotRecorded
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
    # Who assigned the referral id (an OID), as the message said it.
    authority: str = ""
    # When the referral was first closed. The record is deleted a set time after this.
    closed: str | None = None
    history: list[str] = field(default_factory=list)
    # ARex manifests the bridge published for this episode (inbound images).
    manifest_ids: list[str] = field(default_factory=list)
    # The ODE Native server's delivery receipt (ohia-test-server): its id.
    receipt_id: str | None = None
    # SHA-256 of the request as received, to know it when it comes again; how many loss notes
    # its answer had; and the file written for it.
    received_sha256: str | None = None
    # A document that came without an order (document_request.py), and the documents of a request, to know them when they come again.
    came_alone: bool = False
    documents_sha256: str | None = None
    loss_count: int = 0
    file: str | None = None
    # What every later 360X message repeats: ids, patient, the two practices.
    context: ReferralContext | None = None
    # The receiver has accepted. A decline is part of PCC-55 before this, PCC-56 after.
    accepted: bool = False
    # A cancellation is a request until the receiver confirms: None | requested | confirmed.
    # `closing`: the other side was told, and the FHIR server has not yet been changed.
    cancellation: str | None = None
    cancellation_task_id: str | None = None
    # What a person was told to check, as fingerprints: the same is not written twice.
    checks: list[str] = field(default_factory=list)
    # The patient (PID) with the birth date that the dentist's own referral gave before it was corrected: an answer can
    # still have that. Empty again once an answer has the new one.
    earlier_patients: list[str] = field(default_factory=list)
    # On a FHIR server a corrected referral is a new one. The Tasks that it replaced, and what of them is still open there.
    replaced_tasks: list[str] = field(default_factory=list)
    to_close: list[str] = field(default_factory=list)
    # The appointment last notified: {"id", "authority", "start", "end", "provider"}.
    appointment: dict | None = None

    def __post_init__(self):
        if self.context:
            self.authority = self.context.authority

    def note(self, msg: str) -> None:
        self.history.append(f"{datetime.now(timezone.utc).isoformat()} {msg}")


class CorrelationStore:
    """The referral records, in memory: gone after a restart.

    A referral id is only unique together with who assigned it, so that is the key. A changed
    record is kept only after `save`.
    """

    def __init__(self, keep_days: float = 90):
        if not keep_days >= 0:                  # "nan" is neither
            raise ValueError("the days to keep a closed referral can not be less than 0")
        self.keep_days = keep_days
        self._episodes: dict[tuple[str, str], Episode] = {}
        self._mailbox: list[tuple[str, str, dict]] = []

    def save(self, ep: Episode) -> Episode:
        """A record without a request (an answer to a referral that the bridge does not know) can
        not be used to write a message, so its time runs from the start."""
        # While `closing`, the FHIR server still has to be told: the record is needed for that.
        if (ep.status in CLOSED and ep.cancellation != "closing") or not ep.context:
            ep.closed = ep.closed or _now()
        try:
            self._put(ep)
            self.delete_old()
        except Exception as exc:
            raise NotRecorded(f"referral {ep.referral_id}: this was done, but the bridge could not save its "
                              "record of it. Do not send it again before you have checked.") from exc
        return ep

    def get(self, referral_id: str, authority: str | None = None) -> Episode | None:
        """Without an authority (the FHIR side does not carry one), the id alone must be
        enough: two practices using the same number is an error, not a guess."""
        if not referral_id:
            return None
        if authority:
            self.delete_old()
            return next((e for e in self._find(referral_id) if e.authority == authority), None)
        found = self.with_number(referral_id)
        if len(found) > 1:
            raise ValueError(f"referral id {referral_id} was used by more than one practice")
        return found[0] if found else None

    def with_number(self, referral_id: str) -> list[Episode]:
        """The records of every practice that uses this number. A request counts before a stray answer."""
        self.delete_old()
        found = self._find(referral_id) if referral_id else []
        return [e for e in found if e.context] or found

    def all(self) -> list[dict]:
        self.delete_old()
        return [asdict(e) for e in self._all()]

    def delete_old(self) -> None:
        """Delete what was closed longer ago than `keep_days`. Runs whenever the store is used."""
        self._delete_closed_before(_now(-min(self.keep_days, 36500)))

    def put_in_mailbox(self, referral_id: str, authority: str, transaction: str, event: str | None, package) -> None:
        """Keep a message until the practice collects it. It has clinical content, and is deleted with the referral's record."""
        content = ({"content_type": "application/zip", "encoding": "base64", "content": base64.b64encode(package).decode("ascii")}
                   if isinstance(package, bytes) else {"content_type": "application/json", "content": package})
        self._put_message(referral_id, authority, {"at": _now(), "transaction": transaction, "event": event, "package": content})

    def mailbox(self, ep: Episode) -> list[dict]:
        """The messages for the practice about this referral, the oldest first."""
        self.delete_old()
        return self._messages(ep.referral_id, ep.authority)

    # ------------------------------ storage ------------------------------ #
    def _put_message(self, referral_id: str, authority: str, message: dict) -> None:
        self._mailbox.append((referral_id, authority, copy.deepcopy(message)))

    def _messages(self, referral_id: str, authority: str) -> list[dict]:
        return copy.deepcopy([m for r, a, m in self._mailbox if (r, a) == (referral_id, authority)])

    def _put(self, ep: Episode) -> None:
        """Add the record, or replace the one with the same referral id and authority."""
        self._episodes[(ep.referral_id, ep.authority)] = copy.deepcopy(ep)

    def _find(self, referral_id: str) -> list[Episode]:
        """The records with this referral id: copies, not what is stored."""
        return [e for e in self._all() if e.referral_id == referral_id]

    def _all(self) -> list[Episode]:
        return copy.deepcopy(list(self._episodes.values()))

    def _delete_closed_before(self, when: str) -> None:
        for key, e in list(self._episodes.items()):
            if e.closed and e.closed < when:
                self._episodes.pop(key, None)
                self._mailbox = [m for m in self._mailbox if m[:2] != key]

    def close(self) -> None:
        pass


class SqliteStore(CorrelationStore):
    """The referral records in one SQLite file, which one bridge at a time can use.

    The file is not encrypted, and it identifies patients: keep it on an encrypted disk. Only the
    user the bridge runs as can read it (on Windows, set that on its folder), and what is deleted
    is overwritten.
    """

    def __init__(self, path: str | Path, keep_days: float = 90):
        super().__init__(keep_days)
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        except FileExistsError:          # never open it here: to close it again would drop SQLite's lock
            os.chmod(self.path, 0o600)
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
            self._db.execute("CREATE TABLE IF NOT EXISTS mailbox (referral_id TEXT, authority TEXT, message TEXT NOT NULL)")
            self._db.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            self._db.close()
            if "locked" in str(exc):
                raise RuntimeError(f"{self.path} is in use by another bridge. Run one process for each file.") from exc
            raise
        self.delete_old()

    def _put(self, ep: Episode) -> None:
        with self._lock:
            self._db.execute("INSERT INTO referral VALUES (?, ?, ?, ?) ON CONFLICT (referral_id, authority) DO UPDATE SET "
                             "closed = excluded.closed, record = excluded.record",
                             (ep.referral_id, ep.authority, ep.closed, json.dumps(asdict(ep))))

    def _find(self, referral_id: str) -> list[Episode]:
        return self._select("WHERE referral_id = ?", referral_id)

    def _all(self) -> list[Episode]:
        return self._select("ORDER BY rowid")

    def _select(self, where: str, *values) -> list[Episode]:
        with self._lock:
            rows = self._db.execute(f"SELECT record FROM referral {where}", values).fetchall()
        return [_read(json.loads(row[0])) for row in rows]

    def _delete_closed_before(self, when: str) -> None:
        with self._lock:
            old = self._db.execute("SELECT referral_id, authority FROM referral WHERE closed < ?", (when,)).fetchall()
            self._db.executemany("DELETE FROM mailbox WHERE referral_id = ? AND authority = ?", old)      # first: it has the clinical content
            self._db.executemany("DELETE FROM referral WHERE referral_id = ? AND authority = ?", old)

    def _put_message(self, referral_id: str, authority: str, message: dict) -> None:
        with self._lock:
            self._db.execute("INSERT INTO mailbox VALUES (?, ?, ?)", (referral_id, authority, json.dumps(message)))

    def _messages(self, referral_id: str, authority: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT message FROM mailbox WHERE referral_id = ? AND authority = ? ORDER BY rowid",
                                    (referral_id, authority)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._db.close()


def _now(days: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="microseconds")


def _read(record: dict) -> Episode:
    """A record from another version of the bridge can have a field that this one does not know."""
    def make(kind, values):
        return values and kind(**{f.name: values[f.name] for f in fields(kind) if f.name in values})
    c, booked = record.get("context"), record.get("appointment")
    if c:
        c = make(ReferralContext, c | {"orderer": make(Provider, c["orderer"]),
                                       "initiator": make(Party, c["initiator"]),
                                       "recipient": make(Party, c["recipient"])})
    if booked:
        booked = booked | {"provider": make(Provider, booked.get("provider"))}
    return make(Episode, record | {"context": c, "appointment": booked})


class Directory:
    """Direct address <-> ODE Native endpoint / identity. Seed statically here;
    back with a real provider directory (DNS+LDAP / FHIR Endpoint) in production."""

    def __init__(self, mappings: dict[str, str] | None = None):
        self._direct_to_fhir = mappings or {}

    def fhir_endpoint_for(self, direct_address: str) -> str:
        return self._direct_to_fhir.get(direct_address, settings.ode_native_base_url)
