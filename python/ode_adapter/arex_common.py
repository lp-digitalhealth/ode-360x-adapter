"""ARex shared helpers (stdlib only): profile/extension URLs, content sniffing, the
URL safety guard, reference normalisation, manifest facts. See
spec/mapping/attachments.md. Used by the consumer, the content server and the engine.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit

AREX_NS = "http://fhir.onyxhealth.io/us/arex"
PROFILE_MANIFEST = f"{AREX_NS}/StructureDefinition/arex-manifest"
PROFILE_CONTENT_ENTRY = f"{AREX_NS}/StructureDefinition/arex-content-entry"
EXT_EXPIRES = f"{AREX_NS}/StructureDefinition/arex-expires"
EXT_REQUIRES_TOKEN = f"{AREX_NS}/StructureDefinition/arex-requires-access-token"
EXT_TXN_CONTEXT = f"{AREX_NS}/StructureDefinition/arex-transaction-context"
EXT_DIGEST = f"{AREX_NS}/StructureDefinition/arex-digest"
CS_MANIFEST_TYPE = f"{AREX_NS}/CodeSystem/arex-manifest-type"

#: authorization_details type: the test server's own choice (the draft names none).
DETAILS_TYPE = "arex-manifest"
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
SCOPE_LIST = "system/List.rs"
SCOPE_BINARY = "system/Binary.r"
EXTRA_SCOPES = ("system/DocumentReference.r", "system/Provenance.r")
TOKEN_LIFETIME_SECONDS = 300
ASSERTION_MAX_LIFETIME_SECONDS = 300      # the ceiling; the consumer uses 120

# Shared finding vocabulary (same codes as the test server).
FINDING_CODES = (
    "TOKEN_ENDPOINT_NOT_DISCOVERED", "AUTHORIZATION_DETAILS_TYPE_ADJUSTED",
    "TOKEN_REFUSED", "TOKEN_REQUEST_RETRIED", "MANIFEST_NOT_CURRENT",
    "MANIFEST_EXPIRED_PER_PAYLOAD", "PUBLISHED_MANIFEST_UNAVAILABLE",
    "PUBLISHED_MANIFEST_DIFFERS", "ENTRY_INCOMPLETE", "ENTRY_NOT_IN_A_MANIFEST",
    "UNSAFE_URL_REFUSED", "HOST_NOT_FOUND", "OBJECT_TOO_LARGE", "OBJECT_LIMIT",
    "SIZE_MISMATCH", "DIGEST_MISMATCH", "TRANSFER_ERROR", "CONTENT_TYPE_MISMATCH",
    "ATTACHMENT_KIND_NOT_RECOGNISED", "SIGNATURE_NOT_VERIFIED")


class ArexDependencyError(RuntimeError):
    """The optional `arex` extra (cryptography, httpx) is not installed."""


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- #
# Content classification: by BYTES, never by the declaration
# --------------------------------------------------------------------------- #
def sniff(data: bytes | None, declared: str | None = None) -> str | None:
    """image/jpeg | image/png | application/pdf | text/plain, or None. Plain text has
    no signature, so it is recognised only when declared text/plain and the bytes are
    valid UTF-8 without control characters."""
    if not data:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:5] == b"%PDF-":
        return "application/pdf"
    if declared and declared.split(";")[0].strip().lower() == "text/plain" \
            and len(data) <= 200_000:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if all(ord(c) >= 0x20 or c in "\t\n\r" for c in text):
            return "text/plain"
    return None


def base_type(content_type: str | None) -> str | None:
    return content_type.split(";")[0].strip().lower() if content_type else None


# --------------------------------------------------------------------------- #
# References, digests, manifests
# --------------------------------------------------------------------------- #
_TYPE_ID = re.compile(r"(?:^|/)([A-Z][A-Za-z]+)/([A-Za-z0-9\-.]{1,64})(?:/_history/[^/]+)?$")


def normalize_ref(reference: str | None) -> str | None:
    """`Type/id` for a literal reference, relative or absolute; others unchanged."""
    if not reference:
        return reference
    r = reference.strip().split("?", 1)[0]
    m = _TYPE_ID.search(r)
    return f"{m.group(1)}/{m.group(2)}" if m and not r.startswith("urn:") else r


def digest_extension(sha256: str) -> dict:
    return {"url": EXT_DIGEST, "extension": [
        {"url": "algorithm", "valueCode": "sha-256"},
        {"url": "value", "valueString": sha256}]}


def read_digest(attachment: dict) -> str | None:
    for ext in attachment.get("extension", []):
        if str(ext.get("url", "")).endswith("arex-digest"):
            for part in ext.get("extension", []):
                if part.get("url") == "value":
                    return part.get("valueString")
    return None


def has_profile(resource: dict, suffix: str) -> bool:
    return any(str(p).endswith(suffix)
               for p in (resource.get("meta") or {}).get("profile", []))


def is_manifest(res: dict) -> bool:
    return res.get("resourceType") == "List" and has_profile(res, "arex-manifest")


def is_content_entry(res: dict) -> bool:
    return (res.get("resourceType") == "DocumentReference"
            and has_profile(res, "arex-content-entry"))


def parse_instant(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass
class ManifestFacts:
    status: str | None = None
    expires: str | None = None
    requesting_org: str | None = None
    business_identifier: str | None = None
    entries: frozenset = field(default_factory=frozenset)

    @classmethod
    def of(cls, manifest: dict) -> "ManifestFacts":
        expires = org = business = None
        for ext in manifest.get("extension", []):
            url = str(ext.get("url", ""))
            if url.endswith("arex-expires"):
                expires = ext.get("valueInstant")
            elif url.endswith("arex-transaction-context"):
                for part in ext.get("extension", []):
                    if part.get("url") == "requestingOrganization":
                        org = normalize_ref(
                            (part.get("valueReference") or {}).get("reference"))
                    elif part.get("url") == "businessIdentifier" and business is None:
                        ident = part.get("valueIdentifier") or {}
                        business = f"{ident.get('system', '')}|{ident.get('value', '')}"
        entries = frozenset(
            normalize_ref((e.get("item") or {}).get("reference"))
            for e in manifest.get("entry", []) if (e.get("item") or {}).get("reference"))
        return cls(manifest.get("status"), expires, org, business, entries)

    def same_as(self, other: "ManifestFacts") -> bool:
        return (parse_instant(self.expires) == parse_instant(other.expires)
                and self.requesting_org == other.requesting_org
                and self.entries == other.entries)


# --------------------------------------------------------------------------- #
# URL safety guard (https + public address + same origin; no redirects elsewhere)
# --------------------------------------------------------------------------- #
class UrlRefused(Exception):
    """A URL failed a safety rule. `code` is the finding code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


Resolver = Callable[[str], "list[str]"]


def default_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({i[4][0] for i in infos})


def origin_of(url: str) -> str:
    u = urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    return f"{u.scheme.lower()}://{(u.hostname or '').lower()}:{port}"


class UrlGuard:
    """Every URL in an ARex payload comes from a stranger: it must be https, resolve
    only to public addresses, and (checked by the caller) sit on the ARex origin.
    `allow_insecure` (TEST ONLY) relaxes https and the public-address rule."""

    def __init__(self, allow_insecure: bool = False, resolver: Resolver | None = None):
        self.allow_insecure = allow_insecure
        self.resolver = resolver or default_resolver

    def validate(self, url: str) -> str:
        try:
            u = urlsplit(url)
            host = u.hostname
        except ValueError:
            raise UrlRefused("UNSAFE_URL_REFUSED", f"not a valid URL: {url!r}")
        if u.scheme not in ("https", "http") or not host:
            raise UrlRefused("UNSAFE_URL_REFUSED", f"not an http(s) URL: {url!r}")
        if u.username or u.password:
            raise UrlRefused("UNSAFE_URL_REFUSED", "URL carries credentials")
        if u.scheme != "https" and not self.allow_insecure:
            raise UrlRefused("UNSAFE_URL_REFUSED", f"not https: {url}")
        if self.allow_insecure:
            return url
        try:
            addrs = [host] if _is_ip(host) else self.resolver(host)
        except (socket.gaierror, OSError):
            raise UrlRefused("HOST_NOT_FOUND", f"host does not resolve: {host}")
        if not addrs:
            raise UrlRefused("HOST_NOT_FOUND", f"host does not resolve: {host}")
        for a in addrs:
            try:
                ip = ipaddress.ip_address(a)
            except ValueError:
                raise UrlRefused("UNSAFE_URL_REFUSED", f"unreadable address for {host}")
            if not ip.is_global or ip.is_multicast:
                raise UrlRefused("UNSAFE_URL_REFUSED",
                                 f"{host} resolves to a non-public address")
        return url


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
