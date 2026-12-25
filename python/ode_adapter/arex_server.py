"""ARex content server — the `ContentPublisher` port ("publisher", "arex-server")
and its HTTP face (`build_router`, mounted at /arex by app.py).

Implements spec/mapping/attachments.md *ARex content server*: discovery, jwks.json,
the private_key_jwt token endpoint (RS384/ES384 only, iss = sub = registered client,
`aud` exact, exp <= 5 min, jti single use, RSA >= 2048, identical 401 invalid_client
for every assertion failure), a 300 s opaque token bound to ONE manifest, the manifest
and Binary reads (raw bytes, FHIR Binary on Accept, Range), entitlement rechecked on
every request (404, never 403), digest checked before serving, expiry and retraction.

Mirrors the OHIA test server's ArexController / ArexTokenService /
ClientAssertionVerifier / AccessTokenStore / ArexAccess. Bytes live on disk under
`arex_data_dir`. Needs the optional extra `arex` (cryptography) for assertions and
`server` (fastapi) for the HTTP face; importing this module needs neither.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import parse_qs

from . import arex_common as ac
from . import arex_jwt
from .config import Settings, settings as _default_settings
from .ports import (ContentPublisher, PublishObject, PublishResult)
from .registry import register

try:    # the HTTP face needs fastapi (extra `server`); the rest of the module does not
    from fastapi import APIRouter, Request
    from fastapi.responses import JSONResponse, Response
except ImportError:         # pragma: no cover
    APIRouter = Request = JSONResponse = Response = None  # type: ignore

log = logging.getLogger("ode_adapter.arex.server")

SUPPORTED_SCOPES = {"system/List.rs", "system/List.r", "system/Binary.r",
                    "system/DocumentReference.r", "system/Provenance.r"}
ASSERTION_SKEW_SECONDS = 30


# --------------------------------------------------------------------------- #
# Client registry (operator configuration, like the test server's clients.json)
# --------------------------------------------------------------------------- #
@dataclass
class ClientEntry:
    client_id: str
    requesting_organization: str | None = None
    organizations_by_use_case: dict = field(default_factory=dict)
    jwks: dict = field(default_factory=lambda: {"keys": []})

    def plays(self, organization: str | None) -> bool:
        want = ac.normalize_ref(organization)
        mine = [self.requesting_organization, *self.organizations_by_use_case.values()]
        return want is not None and any(ac.normalize_ref(o) == want for o in mine if o)

    def organization_for(self, use_case: str | None) -> str | None:
        if use_case and use_case in self.organizations_by_use_case:
            return self.organizations_by_use_case[use_case]
        return self.requesting_organization


class ClientRegistry:
    """Registered ARex clients: client id, the organization(s) they play, public JWKS.
    JSON shape = the test server's clients.json: {"clients": [{"clientId", "requestingOrganization",
    "organizationsByUseCase", "jwks": {"keys": [...]}}]}."""

    def __init__(self, clients: list[ClientEntry] | None = None):
        self._clients: dict[str, ClientEntry] = {c.client_id: c for c in clients or []}

    @classmethod
    def from_file(cls, path: str) -> "ClientRegistry":
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return cls.from_dict(doc)

    @classmethod
    def from_dict(cls, doc: dict) -> "ClientRegistry":
        out = []
        for c in doc.get("clients", []):
            out.append(ClientEntry(
                client_id=c["clientId"],
                requesting_organization=c.get("requestingOrganization"),
                organizations_by_use_case=dict(c.get("organizationsByUseCase") or {}),
                jwks=c.get("jwks") or {"keys": []}))
        return cls(out)

    def register(self, entry: ClientEntry) -> None:
        self._clients[entry.client_id] = entry

    def find(self, client_id: str | None) -> ClientEntry | None:
        return self._clients.get(client_id) if client_id else None


# --------------------------------------------------------------------------- #
# Client assertion verification
# --------------------------------------------------------------------------- #
class AssertionRejected(Exception):
    """Any assertion failure. The HTTP answer is the same 401 invalid_client for every
    cause, so no detail is exposed."""


class AssertionVerifier:
    def __init__(self, registry: ClientRegistry,
                 clock: Callable[[], float] = time.time):
        self.registry = registry
        self.clock = clock
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def verify(self, assertion: str, expected_audience: str) -> ClientEntry:
        try:
            return self._verify(assertion, expected_audience)
        except AssertionRejected:
            raise
        except arex_jwt.JwtInvalid:
            raise AssertionRejected()
        except (KeyError, TypeError, ValueError, AttributeError):
            raise AssertionRejected()

    def _verify(self, assertion: str, expected_audience: str) -> ClientEntry:
        header, claims, sig, signing_input = arex_jwt.parse_unverified(assertion)
        if header.get("alg") not in arex_jwt.ALLOWED_ALGS:      # never none / HS*
            raise AssertionRejected()
        iss, sub = claims.get("iss"), claims.get("sub")
        if not isinstance(iss, str) or iss != sub:
            raise AssertionRejected()
        client = self.registry.find(iss)
        if client is None:
            raise AssertionRejected()
        if not arex_jwt.verify_signature(header, sig, signing_input,
                                         client.jwks.get("keys", [])):
            raise AssertionRejected()
        aud = claims.get("aud")
        auds = [aud] if isinstance(aud, str) else aud
        if not isinstance(auds, list) or expected_audience not in auds:
            raise AssertionRejected()
        now = self.clock()
        exp = claims.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            raise AssertionRejected()
        if exp <= now - ASSERTION_SKEW_SECONDS \
                or exp > now + ac.ASSERTION_MAX_LIFETIME_SECONDS:
            raise AssertionRejected()
        nbf = claims.get("nbf")
        if isinstance(nbf, (int, float)) and nbf > now + ASSERTION_SKEW_SECONDS:
            raise AssertionRejected()
        jti = claims.get("jti")
        if not isinstance(jti, str) or not jti.strip():
            raise AssertionRejected()
        with self._lock:
            self._seen = {k: v for k, v in self._seen.items() if v >= now}
            key = f"{client.client_id}|{jti}"
            if key in self._seen:
                raise AssertionRejected()          # replay
            self._seen[key] = exp + ASSERTION_SKEW_SECONDS
        return client


# --------------------------------------------------------------------------- #
# Access tokens: opaque, hashed at rest, 300 s, one client + one manifest
# --------------------------------------------------------------------------- #
@dataclass
class TokenInfo:
    client_id: str
    manifest_id: str
    expires_at: float


class TokenStore:
    def __init__(self, clock: Callable[[], float] = time.time,
                 lifetime: int = ac.TOKEN_LIFETIME_SECONDS):
        self.clock = clock
        self.lifetime = lifetime
        self._tokens: dict[str, TokenInfo] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def issue(self, client_id: str, manifest_id: str) -> str:
        now = self.clock()
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens = {k: v for k, v in self._tokens.items() if v.expires_at > now}
            self._tokens[self._hash(token)] = TokenInfo(
                client_id, manifest_id, now + self.lifetime)
        return token

    def check(self, token: str | None) -> TokenInfo | None:
        if not token:
            return None
        info = self._tokens.get(self._hash(token))
        if info is None or info.expires_at <= self.clock():
            return None
        return info


# --------------------------------------------------------------------------- #
# The publisher
# --------------------------------------------------------------------------- #
@register("publisher", "none")
class NoPublisher(ContentPublisher):
    """Inline attachments only: there is no content server."""

    serves_content = False

    def publish(self, *args, **kwargs) -> PublishResult:
        raise NotImplementedError("no ContentPublisher configured (inline attachments only)")

    def retract(self, manifest_id: str) -> None:
        raise NotImplementedError("no ContentPublisher configured")


def _slug(text: str, n: int = 24) -> str:
    return re.sub(r"[^A-Za-z0-9\-]+", "-", text).strip("-")[:n] or "x"


@register("publisher", "arex-server")
class ArexPublisher(ContentPublisher):
    serves_content = True

    def __init__(self, *, data_dir: str | None = None,
                 public_base_url: str | None = None,
                 registry: ClientRegistry | None = None,
                 ttl_days: float | None = None,
                 clock: Callable[[], float] = time.time,
                 signing_key: "arex_jwt.SigningKey | str | None" = None,
                 allow_insecure: bool | None = None,
                 config: Settings | None = None):
        cfg = config or _default_settings
        self.data_dir = data_dir or cfg.arex_data_dir
        self.public_base_url = (public_base_url if public_base_url is not None
                                else cfg.bridge_public_base_url).rstrip("/")
        if registry is None:
            registry = (ClientRegistry.from_file(cfg.arex_clients_file)
                        if cfg.arex_clients_file else ClientRegistry())
        self.registry = registry
        self.ttl_days = cfg.arex_manifest_ttl_days if ttl_days is None else ttl_days
        self.clock = clock
        self.allow_insecure = (cfg.arex_allow_insecure_targets
                               if allow_insecure is None else allow_insecure)
        self._key_source = signing_key if signing_key is not None else cfg.arex_private_key
        self._kid = cfg.arex_kid or None
        self._signing: arex_jwt.SigningKey | None = (
            signing_key if isinstance(signing_key, arex_jwt.SigningKey) else None)
        self.verifier = AssertionVerifier(registry, clock)
        self.tokens = TokenStore(clock)
        self._lock = threading.Lock()
        os.makedirs(os.path.join(self.data_dir, "manifests"), exist_ok=True)
        os.makedirs(os.path.join(self.data_dir, "objects"), exist_ok=True)
        #: every retrieval, for tests / operators (never contains tokens)
        self.log_to = None                  # the bridge's audit log (audit.py)
        self.access_log: deque[dict] = deque(maxlen=1000)     # the last ones

    # ------------------------------------------------------------- identity
    def issuer(self, fallback_base: str | None = None) -> str:
        base = self.public_base_url or (fallback_base or "").rstrip("/")
        return f"{base}/arex"

    def token_endpoint(self, fallback_base: str | None = None) -> str:
        return f"{self.issuer(fallback_base)}/auth/token"

    def jwks(self) -> dict:
        key = self._key()
        return {"keys": [key.public_jwk()] if key else []}

    def _key(self) -> "arex_jwt.SigningKey | None":
        if self._signing is None and self._key_source:
            self._signing = arex_jwt.SigningKey.load(self._key_source, self._kid)
        return self._signing

    # ------------------------------------------------------------- storage
    def _manifest_path(self, manifest_id: str) -> str:
        return os.path.join(self.data_dir, "manifests", f"{_safe(manifest_id)}.json")

    def _object_path(self, entry_id: str) -> str:
        return os.path.join(self.data_dir, "objects", _safe(entry_id))

    def load(self, manifest_id: str) -> dict | None:
        try:
            with open(self._manifest_path(manifest_id), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def _save(self, record: dict) -> None:
        path = self._manifest_path(record["manifestId"])
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        os.replace(tmp, path)

    # ------------------------------------------------------------- publish
    def publish(self, referral_id: str, requesting_organization: str,
                receiver_client_id: str, objects: list[PublishObject], *,
                patient_ref: str | None = None, patient_display: str | None = None,
                service_request_ref: str | None = None,
                task_ref: str | None = None, title: str | None = None,
                **_ignored) -> PublishResult:
        if not self.public_base_url:
            raise ValueError("bridge_public_base_url must be set to publish ARex content")
        if not self.public_base_url.startswith("https://") and not self.allow_insecure:
            raise ValueError("bridge_public_base_url must be https (the receiver refuses "
                             "anything else); arex_allow_insecure_targets is test-only")
        if not objects:
            raise ValueError("nothing to publish")
        if self.registry.find(receiver_client_id) is None:
            log.warning("ARex receiver client %r is not in the client registry; it "
                        "cannot obtain a token until the operator registers it",
                        receiver_client_id)
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        expires = now + timedelta(days=self.ttl_days)
        manifest_id = f"arex-manifest-{_slug(referral_id, 30)}-{uuid.uuid4().hex[:8]}"
        issuer = self.issuer()
        entries: list[dict] = []
        recs: list[dict] = []
        for i, obj in enumerate(objects, 1):
            entry_id = f"arex-entry-{uuid.uuid4().hex[:12]}"
            digest = ac.sha256_hex(obj.data)
            real = ac.sniff(obj.data, obj.content_type)
            ctype = real or ac.base_type(obj.content_type) or "application/octet-stream"
            name = obj.name or f"attachment-{i}"
            with open(self._object_path(entry_id), "wb") as fh:
                fh.write(obj.data)
            recs.append({"id": entry_id, "contentType": ctype, "size": len(obj.data),
                         "sha256": digest, "name": name})
            entries.append(_content_entry(entry_id, f"{issuer}/Binary/{entry_id}", ctype,
                                          len(obj.data), digest, name, patient_ref,
                                          patient_display, service_request_ref, now))
        manifest = _manifest(manifest_id, issuer, referral_id, requesting_organization,
                             entries, patient_ref, patient_display, task_ref,
                             service_request_ref, title, now, expires)
        record = {"manifestId": manifest_id, "clientId": receiver_client_id,
                  "organization": requesting_organization, "referralId": referral_id,
                  "created": ac.iso(now), "expires": ac.iso(expires),
                  "retracted": False, "entries": recs, "manifest": manifest}
        with self._lock:
            self._save(record)
        log.info("published ARex manifest %s (%d objects) for client %s", manifest_id,
                 len(objects), receiver_client_id)
        return PublishResult(manifest_id, manifest, entries, ac.iso(expires),
                             receiver_client_id)

    def retract(self, manifest_id: str) -> None:
        """Retrieval fails at once; the stored bytes are removed."""
        with self._lock:
            rec = self.load(manifest_id)
            if rec is None:
                raise KeyError(manifest_id)
            rec["retracted"] = True
            self._save(rec)
            for e in rec["entries"]:
                try:
                    os.remove(self._object_path(e["id"]))
                except OSError:
                    pass
        log.info("retracted ARex manifest %s", manifest_id)

    # ------------------------------------------------------------- access
    def entitled(self, client_id: str, manifest_id: str) -> dict | None:
        """The stored record if the client may use the manifest right now, else None.
        Callers must not say which check failed."""
        rec = self.load(manifest_id)
        if rec is None or rec["clientId"] != client_id or rec["retracted"]:
            return None
        exp = ac.parse_instant(rec["expires"])
        if exp is None or self.clock() >= exp.timestamp():
            return None
        client = self.registry.find(client_id)
        if client is None or not client.plays(rec["organization"]):
            return None
        return rec

    def read_object(self, rec: dict, binary_id: str) -> tuple[dict, bytes] | None | str:
        """(entry, bytes) | None (unknown id) | "integrity" (failed its digest)."""
        entry = next((e for e in rec["entries"] if e["id"] == binary_id), None)
        if entry is None:
            return None
        try:
            with open(self._object_path(binary_id), "rb") as fh:
                data = fh.read()
        except OSError:
            return "integrity"
        if ac.sha256_hex(data) != entry["sha256"] or len(data) != entry["size"]:
            return "integrity"
        return entry, data

    def audit(self, kind: str, client_id: str, manifest_id: str, status: int,
              obj: str | None = None) -> None:
        item = {"at": ac.iso(datetime.fromtimestamp(self.clock(), timezone.utc)),
                "kind": kind, "client": client_id, "manifest": manifest_id,
                "object": obj, "status": status}
        self.access_log.append(item)
        if self.log_to and status == 401:                     # anyone can send these
            self.log_to.refused("/arex")
        elif self.log_to:
            self.log_to.write("image-served", **{k: v for k, v in item.items() if k != "at"})
        log.info("arex %s client=%s manifest=%s object=%s status=%s", kind, client_id,
                 manifest_id, obj, status)


def _safe(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9\-._]{1,100}", name or "") or ".." in name:
        raise ValueError("unsafe identifier")
    return name


def _content_entry(entry_id, url, ctype, size, digest, name, patient_ref,
                   patient_display, sr_ref, now) -> dict:
    dr: dict = {
        "resourceType": "DocumentReference", "id": entry_id,
        "meta": {"profile": [ac.PROFILE_CONTENT_ENTRY]},
        "status": "current",
        "type": ({"coding": [{"system": "http://loinc.org", "code": "72170-4",
                              "display": "Photographic image"}], "text": name}
                 if ctype.startswith("image/") else {"text": name}),
        "date": ac.iso(now),
        "content": [{"attachment": {
            "extension": [ac.digest_extension(digest)],
            "contentType": ctype, "url": url, "size": size, "title": name}}]}
    if patient_ref:
        dr["subject"] = {"reference": patient_ref,
                         **({"display": patient_display} if patient_display else {})}
    if sr_ref:
        dr["context"] = {"related": [{"reference": sr_ref}]}
    return dr


def _manifest(manifest_id, issuer, referral_id, org, entries, patient_ref,
              patient_display, task_ref, sr_ref, title, now, expires) -> dict:
    m: dict = {
        "resourceType": "List", "id": manifest_id,
        "meta": {"profile": [ac.PROFILE_MANIFEST]},
        "extension": [
            {"url": ac.EXT_EXPIRES, "valueInstant": ac.iso(expires)},
            {"url": ac.EXT_REQUIRES_TOKEN, "valueBoolean": True},
            {"url": ac.EXT_TXN_CONTEXT, "extension": [
                {"url": "businessIdentifier", "valueIdentifier": {
                    "system": "urn:ohia:referral-id", "value": referral_id}},
                {"url": "requestingOrganization",
                 "valueReference": {"reference": org}}]}],
        "identifier": [{"system": f"{issuer}/manifest-id", "value": manifest_id}],
        "status": "current", "mode": "snapshot",
        "title": title or f"Attachments for referral {referral_id}",
        "code": {"coding": [{"system": ac.CS_MANIFEST_TYPE, "code": "attachment-set",
                             "display": "Attachment set"}]},
        "date": ac.iso(now),
        "entry": [{"item": {"reference": f"DocumentReference/{e['id']}"}}
                  for e in entries]}
    if patient_ref:
        m["subject"] = {"reference": patient_ref,
                        **({"display": patient_display} if patient_display else {})}
    notes = []
    if sr_ref:
        notes.append(f"Referral: {sr_ref}")
    if task_ref:
        notes.append(f"Task: {task_ref}")
    if notes:
        m["note"] = [{"text": "; ".join(notes)}]
    return m


# --------------------------------------------------------------------------- #
# HTTP face
# --------------------------------------------------------------------------- #
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


def build_router(publisher: ArexPublisher):
    """A FastAPI APIRouter serving the ARex routes. Mount with prefix="/arex"."""
    if APIRouter is None:       # pragma: no cover
        raise ac.ArexDependencyError(
            "The ARex HTTP face needs fastapi: pip install 'ode-360x-adapter[server]'")
    router = APIRouter()
    FHIR_JSON = "application/fhir+json"

    def outcome(status: int, code: str, text: str, headers: dict | None = None):
        body = {"resourceType": "OperationOutcome", "issue": [{
            "severity": "error", "code": code, "details": {"text": text}}]}
        return JSONResponse(body, status_code=status, media_type=FHIR_JSON,
                            headers=headers)

    def not_found():
        return outcome(404, "not-found", "Not found.")

    def unauthorized():
        publisher.audit("no-token", "?", "?", 401)
        return outcome(401, "login", "A valid access token is required.",
                       {"WWW-Authenticate": 'Bearer error="invalid_token"'})

    def oauth_error(status: int, error: str, desc: str):
        return JSONResponse({"error": error, "error_description": desc},
                            status_code=status,
                            headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    def bearer(request: Request) -> TokenInfo | None:
        h = request.headers.get("authorization", "")
        if len(h) < 8 or h[:7].lower() != "bearer ":
            return None
        return publisher.tokens.check(h[7:].strip())

    def fallback(request: Request) -> str:
        return str(request.base_url).rstrip("/")

    def entitled(token: TokenInfo, manifest_id: str):
        if token.manifest_id != manifest_id:       # asking for another manifest = missing
            return None
        return publisher.entitled(token.client_id, manifest_id)

    @router.get("/.well-known/smart-configuration")
    def discovery(request: Request):
        return {
            "issuer": publisher.issuer(fallback(request)),
            "token_endpoint": publisher.token_endpoint(fallback(request)),
            "grant_types_supported": ["client_credentials"],
            "token_endpoint_auth_methods_supported": ["private_key_jwt"],
            "token_endpoint_auth_signing_alg_values_supported": ["RS384", "ES384"],
            "scopes_supported": sorted(SUPPORTED_SCOPES),
            "authorization_details_types_supported": [ac.DETAILS_TYPE]}

    @router.get("/jwks.json")
    def jwks():
        return Response(json.dumps(publisher.jwks()),
                        media_type="application/jwk-set+json")

    @router.post("/auth/token")
    async def token(request: Request):
        ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype != "application/x-www-form-urlencoded":
            return oauth_error(415, "invalid_request",
                               "The body must be application/x-www-form-urlencoded.")
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode(
            "utf-8", "replace"), keep_blank_values=True).items()}
        if form.get("grant_type") != "client_credentials":
            return oauth_error(400, "unsupported_grant_type",
                               "Only client_credentials is supported.")
        assertion = form.get("client_assertion", "")
        denied = oauth_error(401, "invalid_client", "Client authentication failed.")
        if form.get("client_assertion_type") != ac.ASSERTION_TYPE or not assertion.strip():
            publisher.audit("token", "?", "?", 401)
            return denied
        try:
            client = publisher.verifier.verify(
                assertion, publisher.token_endpoint(fallback(request)))
        except AssertionRejected:
            publisher.audit("token", "?", "?", 401)
            return denied                         # identical for every cause
        scopes = form.get("scope", "").split() or ["system/Binary.r", "system/List.rs"]
        bad = [s for s in scopes if s not in SUPPORTED_SCOPES]
        if bad:
            return oauth_error(400, "invalid_scope", f"Unsupported scope: {bad[0]}")
        detail = _single_manifest_detail(form.get("authorization_details"))
        if detail is None:
            return oauth_error(
                400, "invalid_request",
                'authorization_details must be a JSON array with one '
                '{"type":"arex-manifest","manifest":"<manifest id>"} object.')
        manifest_id = detail["manifest"]
        if publisher.entitled(client.client_id, manifest_id) is None:
            publisher.audit("token", client.client_id, manifest_id, 400)
            return oauth_error(400, "invalid_grant",
                               "The requested manifest is not available to this client.")
        access = publisher.tokens.issue(client.client_id, manifest_id)
        publisher.audit("token", client.client_id, manifest_id, 200)
        return JSONResponse(
            {"access_token": access, "token_type": "bearer",
             "expires_in": publisher.tokens.lifetime, "scope": " ".join(scopes),
             "authorization_details": [detail]},
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    @router.get("/List/{manifest_id}")
    def manifest(manifest_id: str, request: Request):
        tok = bearer(request)
        if tok is None:
            return unauthorized()
        rec = entitled(tok, manifest_id)
        publisher.audit("manifest", tok.client_id, tok.manifest_id,
                        200 if rec else 404)
        if rec is None:
            return not_found()
        return JSONResponse(rec["manifest"], media_type=FHIR_JSON)

    @router.get("/List")
    def search(request: Request):
        tok = bearer(request)
        if tok is None:
            return unauthorized()
        wanted = request.query_params.get("arex-manifest-transaction-identifier")
        if not wanted:
            return outcome(400, "required", "The search parameter "
                           "arex-manifest-transaction-identifier is required.")
        rec = entitled(tok, tok.manifest_id)
        entries = []
        if rec is not None:
            system, _, value = wanted.rpartition("|")
            ident = ac.ManifestFacts.of(rec["manifest"]).business_identifier or "|"
            m_system, _, m_value = ident.partition("|")
            found = m_value == value and (not system or system == m_system)
            publisher.audit("manifest", tok.client_id, tok.manifest_id, 200 if found else 404)
            if found:
                entries.append({"fullUrl": f"{publisher.issuer(fallback(request))}/List/"
                                           f"{rec['manifestId']}",
                                "resource": rec["manifest"]})
        return JSONResponse({"resourceType": "Bundle", "type": "searchset",
                             "total": len(entries), "entry": entries},
                            media_type=FHIR_JSON)

    @router.get("/Binary/{binary_id}")
    def binary(binary_id: str, request: Request):
        tok = bearer(request)
        if tok is None:
            return unauthorized()
        rec = entitled(tok, tok.manifest_id)
        if rec is None:
            publisher.audit("object", tok.client_id, tok.manifest_id, 404, binary_id)
            return not_found()
        got = publisher.read_object(rec, binary_id)
        if got is None:
            publisher.audit("object", tok.client_id, tok.manifest_id, 404, binary_id)
            return not_found()
        if got == "integrity":      # never serve bytes that do not match the digest
            publisher.audit("object", tok.client_id, tok.manifest_id, 500, binary_id)
            return outcome(500, "exception",
                           "The stored content object failed its integrity check.")
        entry, data = got
        accept = request.headers.get("accept", "")
        if "fhir+json" in accept or "application/json" in accept:
            import base64
            publisher.audit("object", tok.client_id, tok.manifest_id, 200, binary_id)
            return JSONResponse({"resourceType": "Binary", "id": binary_id,
                                 "contentType": entry["contentType"],
                                 "data": base64.b64encode(data).decode()},
                                media_type=FHIR_JSON)
        answer = _octets(data, entry["contentType"], request.headers.get("range"))
        publisher.audit("object", tok.client_id, tok.manifest_id, answer.status_code, binary_id)
        return answer

    def _octets(data: bytes, ctype: str, range_header: str | None):
        hdr = {"Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff"}
        if range_header is None:
            return Response(data, media_type=ctype, headers=hdr)
        m = _RANGE.fullmatch(range_header.strip())
        n = len(data)
        unsat = Response(status_code=416, headers={"Content-Range": f"bytes */{n}"})
        if not m or (not m.group(1) and not m.group(2)):
            return unsat
        if not m.group(1):                       # suffix range
            start, end = max(0, n - int(m.group(2))), n - 1
        else:
            start = int(m.group(1))
            end = n - 1 if not m.group(2) else min(int(m.group(2)), n - 1)
        if start >= n or start > end:
            return unsat
        hdr["Content-Range"] = f"bytes {start}-{end}/{n}"
        return Response(data[start:end + 1], status_code=206, media_type=ctype,
                        headers=hdr)

    return router


def _single_manifest_detail(raw: str | None) -> dict | None:
    if not raw or not raw.strip():
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    if (isinstance(doc, list) and len(doc) == 1 and isinstance(doc[0], dict)
            and doc[0].get("type") == ac.DETAILS_TYPE
            and isinstance(doc[0].get("manifest"), str) and doc[0]["manifest"].strip()):
        return doc[0]
    return None
