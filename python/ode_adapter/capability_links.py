"""Capability links (attachments case 3): a signed, expiring, multi-use URL the bridge
hosts for an image that is too large to embed in the outbound CDA.

The token is self-contained (HMAC-SHA256, stdlib only): it carries the facts the bridge
needs to pull the object via ARex at click time (manifest id, ARex base, the content
entry) and an expiry capped at the manifest's own `arex-expires`. Possession of the
link is the credential (bearer security): keep TTLs short, audit every retrieval.
Tampered or expired tokens are rejected.
"""
from __future__ import annotations

from collections import deque
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from .ports import ContentEntry

log = logging.getLogger("ode_adapter.audit")
ROUTE = "/attachments"


class LinkInvalid(Exception):
    """Unparseable, tampered or wrongly signed token."""


class LinkExpired(Exception):
    def __init__(self, claims: dict):
        super().__init__("expired")
        self.claims = claims


@dataclass
class MintedLink:
    url: str
    expires: datetime
    token_id: str


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class CapabilityLinks:
    def __init__(self, secret: str | bytes | None, public_base_url: str,
                 ttl_days: float = 7, clock: Callable[[], float] = time.time):
        if isinstance(secret, str):
            secret = secret.encode()
        # No configured secret: a random per-process key (links die on restart).
        self._secret = secret or secrets.token_bytes(32)
        self.base = public_base_url.rstrip("/")
        self.ttl_days = ttl_days
        self.clock = clock
        self.log_to = None                  # the bridge's audit log (audit.py)
        self.audit_log: deque[dict] = deque(maxlen=1000)     # the last retrieval attempts, never the token

    def _sig(self, payload: str) -> str:
        return _b64(hmac.new(self._secret, payload.encode(), hashlib.sha256).digest())

    def mint(self, manifest_id: str, arex_base: str, entry: ContentEntry,
             manifest_expires: datetime | None = None) -> MintedLink | None:
        """None when no link can be minted (no public base URL, or the manifest has
        already expired). The expiry is min(now + TTL, manifest expiry)."""
        if not self.base:
            return None
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        exp = now + timedelta(days=self.ttl_days)
        if manifest_expires is not None:
            exp = min(exp, manifest_expires)
        if exp <= now:
            return None
        tid = secrets.token_hex(6)
        claims = {"i": tid, "m": manifest_id, "b": arex_base, "x": int(exp.timestamp()),
                  "e": {"id": entry.id, "url": entry.url, "ct": entry.content_type,
                        "n": entry.size, "h": entry.sha256, "t": entry.name}}
        payload = _b64(zlib.compress(json.dumps(claims, separators=(",", ":")).encode()))
        token = f"v1.{payload}.{self._sig(payload)}"
        return MintedLink(f"{self.base}{ROUTE}/{token}", exp, tid)

    def verify(self, token: str) -> dict:
        """The claims of a valid, unexpired token. Raises LinkInvalid / LinkExpired."""
        try:
            version, payload, sig = token.split(".")
            if version != "v1" or not hmac.compare_digest(sig, self._sig(payload)):
                raise LinkInvalid()
            claims = json.loads(zlib.decompress(_unb64(payload), 0, 1_000_000))
            claims["x"], claims["e"]["id"], claims["m"], claims["b"]   # shape check
        except LinkInvalid:
            raise
        except Exception:
            raise LinkInvalid()
        if self.clock() >= claims["x"]:
            raise LinkExpired(claims)
        return claims

    @staticmethod
    def entry_of(claims: dict) -> ContentEntry:
        e = claims["e"]
        return ContentEntry(id=e["id"], url=e["url"], content_type=e.get("ct"),
                            size=e.get("n"), sha256=e.get("h"), name=e.get("t"))

    def record(self, token_id: str | None, manifest_id: str | None,
               entry_id: str | None, outcome: str, requester: str | None) -> None:
        """Audit-log one retrieval: when, which token (id only), which object, outcome."""
        item = {"at": datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(),
                "token_id": token_id, "manifest": manifest_id, "entry": entry_id,
                "outcome": outcome, "requester": requester}
        self.audit_log.append(item)
        if self.log_to and outcome == "invalid-token":        # anyone can send these
            self.log_to.refused("/attachments")
        elif self.log_to:
            self.log_to.write("image-link-used", **{k: v for k, v in item.items() if k != "at"})
        log.info("capability-link retrieval token_id=%s manifest=%s entry=%s outcome=%s "
                 "requester=%s", token_id, manifest_id, entry_id, outcome, requester)
