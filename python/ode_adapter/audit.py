"""The audit log: what the bridge did with each message, one JSON object on each line.

It holds no clinical content. An error's words and the loss notes can quote the message, so only
the kind of error and the number of notes are logged. The bridge only adds to the file; how long
to keep it is for whoever runs the bridge.

    python -m ode_adapter.audit <file>      # the fingerprints of a message or a Bundle you kept
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path


class NotAudited(RuntimeError):
    """The log can not be written, so nothing was done."""


class NotRecorded(RuntimeError):
    """The work is done (a message sent, FHIR handed on) and the bridge could not write down that it was."""


def fingerprint(what) -> str:
    """SHA-256 of the bytes as they are. Of JSON: of its one normal form, so that spaces and the
    order of the fields do not matter."""
    if isinstance(what, str):
        what = what.encode("utf-8", "surrogatepass")
    if not isinstance(what, (bytes, bytearray)):
        what = json.dumps(what, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(what).hexdigest()


class AuditLog:
    """Every piece of work starts with an entry: if that can not be written, it is not done."""

    def __init__(self, path: str | Path | None = None, bridge: str | None = None):
        self.path, self.bridge = Path(path) if path else None, bridge
        self._now = threading.local()               # the work that this thread is doing
        self._lock = threading.Lock()
        self._refused, self._refused_at = 0, None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._append(b"")                       # not writable: say so at the start

    def write(self, action: str, **facts) -> None:
        if not self.path:
            return
        entry = {"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "bridge": self.bridge,
                 "action": action, **{k: v[:200] if isinstance(v, str) else v for k, v in facts.items()}}
        self._append(json.dumps({k: v for k, v in entry.items() if v not in (None, "")}).encode() + b"\n")

    def _append(self, line: bytes) -> None:
        """Opened each time, so that the file can be moved away (rotated) while the bridge runs."""
        try:
            with self._lock:
                handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                try:
                    if os.write(handle, line) != len(line):
                        raise OSError("the disk is full")
                    os.fsync(handle)
                finally:
                    os.close(handle)
        except OSError as exc:
            raise NotAudited(f"the audit log can not be written ({type(exc).__name__}): nothing was done") from exc

    # ------------------------------ one piece of work ------------------------------ #
    def about(self, **facts) -> None:
        """Facts for every later entry about this piece of work."""
        self._now.facts.update(facts)

    def add(self, action: str, **facts) -> None:
        """Something that is done already. If it can not be logged, the work goes on, and its caller
        is told at the end."""
        try:
            self.write(action, **{**self._now.facts, **facts})
        except NotAudited as exc:
            self._now.broken = exc

    def refused(self, where: str) -> None:
        """A caller without the right token. Anyone can cause these, so at most one entry a minute,
        with how many there were since the last one."""
        with self._lock:
            self._refused += 1
            if self._refused_at is not None and time.monotonic() - self._refused_at < 60:
                return
            count, self._refused, self._refused_at = self._refused, 0, time.monotonic()
        self.write("sign-in-refused", where=where, count=count)


def audited(action: str, start):
    """Log a handler of the engine: that it started (`start(*args)` gives the facts), and how it ended."""
    def wrap(handler):
        @functools.wraps(handler)
        def wrapped(self, *args, **kw):
            log, now = self.audit, self.audit._now
            now.facts, now.broken = {"work": uuid.uuid4().hex[:12]}, None
            log.write(action, **now.facts, **start(*args, **kw))
            try:
                out = handler(self, *args, **kw)
            except Exception as exc:
                refused = isinstance(exc, (KeyError, TypeError, ValueError, NotImplementedError, RecursionError))
                log.add("finished", result="refused" if refused else "failed", error=type(exc).__name__,
                        error_at=_where(exc))
                raise
            log.add("finished", result="ok", referral_id=out.get("referral_id"), transaction=out.get("transaction"),
                    event=out.get("event"), outcome=out.get("action") or out.get("business_status"),
                    loss_notes=len(out.get("loss_notes") or []))
            if now.broken:
                raise NotRecorded("this was done, but the audit log could not be written. "
                                  "Do not send it again before you have checked.") from now.broken
            return out
        return wrapped
    return wrap


def _where(exc: BaseException) -> str:
    """The place in the code, instead of the words of the error."""
    last = traceback.extract_tb(exc.__traceback__)[-1]
    return f"{Path(last.filename).name}:{last.lineno}"


if __name__ == "__main__":
    content = Path(sys.argv[1]).read_bytes()
    print(fingerprint(content), " the file as it is")
    try:
        print(fingerprint(json.loads(content)), " its JSON")
    except ValueError:
        pass
