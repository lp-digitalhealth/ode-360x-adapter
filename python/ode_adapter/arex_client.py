"""ARex content consumer — the `ContentFetcher` port ("fetcher", "arex").

Implements spec/mapping/attachments.md *Pulling*: discovery, RS384/ES384 client
assertion, ONE token per manifest, published-manifest check, object download,
size + SHA-256 verification (only verified bytes are returned), the safety rules
(https, public address, ARex-origin only, never follow redirects) and the limits
(20 objects, 10 MB each, 50 MB per pull). A gap the draft leaves open is a named
finding, not an exception. The manifest signature is NOT verified and is always
reported as SIGNATURE_NOT_VERIFIED.

Needs the optional extra `arex` (cryptography for signing, httpx for transport).
Behaves like the OHIA test server's Java ArexClient.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlencode, urlsplit

from . import arex_common as ac
from .arex_jwt import SigningKey
from .config import Settings, settings as _default_settings
from .ports import (ContentEntry, ContentFetcher, Finding, PulledObject,
                    PullResult)
from .registry import register

log = logging.getLogger("ode_adapter.arex.client")

MAX_OBJECTS = 20
MAX_OBJECT_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
ASSERTION_LIFETIME_SECONDS = 120


class _Stop(Exception):
    pass


@dataclass
class _Resp:
    status: int = 0
    error: str | None = None
    body: bytes = b""
    content_type: str | None = None
    truncated: bool = False
    redirect: bool = False

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


@register("fetcher", "arex")
class ArexFetcher(ContentFetcher):
    def __init__(self, *, client_id: str | None = None,
                 private_key: str | SigningKey | None = None,
                 kid: str | None = None, allow_insecure: bool | None = None,
                 http: Any = None, resolver: ac.Resolver | None = None,
                 clock: Callable[[], float] = time.time,
                 config: Settings | None = None,
                 max_objects: int = MAX_OBJECTS,
                 max_object_bytes: int = MAX_OBJECT_BYTES,
                 max_total_bytes: int = MAX_TOTAL_BYTES,
                 timeout_seconds: float = 30.0):
        cfg = config or _default_settings
        self.client_id = client_id or cfg.resolved_arex_client_id()
        self._key_source = private_key if private_key is not None else cfg.arex_private_key
        self._kid = kid or cfg.arex_kid or None
        self._key: SigningKey | None = (
            self._key_source if isinstance(self._key_source, SigningKey) else None)
        self.guard = ac.UrlGuard(
            cfg.arex_allow_insecure_targets if allow_insecure is None else allow_insecure,
            resolver)
        self._http = http
        self._clock = clock
        self.max_objects = max_objects
        self.max_object_bytes = max_object_bytes
        self.max_total_bytes = max_total_bytes
        self.timeout = timeout_seconds

    # ------------------------------------------------------------------ API
    def pull(self, manifest_id: str, arex_base: str | None,
             entries: list[ContentEntry], *,
             embedded_manifest: dict | None = None) -> PullResult:
        run = _Run(entries)
        try:
            with self._session() as http:
                self._do_pull(run, http, manifest_id, arex_base, entries,
                              embedded_manifest)
        except _Stop:
            pass
        return run.result()

    # ------------------------------------------------------------------ steps
    def _do_pull(self, run: "_Run", http, manifest_id, arex_base, entries,
                 embedded) -> None:
        if not entries:
            raise run.stop("NO_OBJECTS", "The manifest has no content entries to pull.")
        base = (arex_base or self._derive_base(run, entries[0].url)).rstrip("/")
        self._check_url(run, base, "the ARex base")
        origin = ac.origin_of(base)

        run.finding("SIGNATURE_NOT_VERIFIED",
                    "The manifest signature is not verified: this bridge does not "
                    "check signatures yet. The ARex draft defines the signing form "
                    "(FHIR Canonical JSON); no key source was found in it.")
        if embedded is not None:
            exp = ac.parse_instant(ac.ManifestFacts.of(embedded).expires)
            if exp is not None and exp.timestamp() <= self._clock():
                run.finding("MANIFEST_EXPIRED_PER_PAYLOAD",
                            "The embedded manifest's arex-expires has passed; "
                            "the pull is still tried.")

        token_endpoint, advertised = self._discover(run, http, base, origin)
        self._check_url(run, token_endpoint, "the token endpoint")
        if ac.origin_of(token_endpoint) != origin:
            raise run.stop("UNSAFE_URL_REFUSED",
                           f"Refused the token endpoint ({token_endpoint}): not on the "
                           f"ARex origin {origin}.")
        scopes = self._scopes(advertised)
        token = self._request_token(run, http, token_endpoint, manifest_id, advertised,
                                    scopes)
        self._read_published_manifest(run, http, base, manifest_id, embedded, token)
        self._pull_objects(run, http, base, origin, token_endpoint, manifest_id,
                           advertised, scopes, token, entries)

    @staticmethod
    def _derive_base(run: "_Run", first_url: str) -> str:
        i = (first_url or "").find("/Binary/")
        if i < 0:
            raise run.stop("UNSAFE_URL_REFUSED",
                           f"The content URL is not an ARex Binary URL: {first_url!r}")
        return first_url[:i]

    def _discover(self, run, http, base, origin) -> tuple[str, dict]:
        candidates = [f"{base}/.well-known/smart-configuration",
                      f"{origin_root(base)}/.well-known/smart-configuration"]
        for url in dict.fromkeys(candidates):
            try:
                self.guard.validate(url)
            except ac.UrlRefused as exc:
                run.finding(exc.code, f"Refused discovery URL {url}: {exc}")
                continue
            doc = self._get_json(run, http, url, None)
            if isinstance(doc, dict) and isinstance(doc.get("token_endpoint"), str):
                run.step(f"discovery {url}")
                return doc["token_endpoint"], doc
        raise run.stop("TOKEN_ENDPOINT_NOT_DISCOVERED",
                       f"No SMART discovery document with a token_endpoint at {candidates}.")

    @staticmethod
    def _scopes(advertised: dict) -> str:
        scopes = [ac.SCOPE_LIST, ac.SCOPE_BINARY]
        offered = set(advertised.get("scopes_supported") or [])
        scopes += [s for s in ac.EXTRA_SCOPES if s in offered]
        return " ".join(scopes)

    def _signing_key(self, run) -> SigningKey:
        if self._key is None:
            src = self._key_source
            if not src:
                raise run.stop("TOKEN_REFUSED",
                               "No ARex signing key is configured (arex_private_key), "
                               "so no client assertion can be signed.")
            try:
                self._key = SigningKey.load(src, self._kid)
            except ValueError as exc:
                raise run.stop("TOKEN_REFUSED", f"The ARex signing key is unusable: {exc}")
        return self._key

    def _request_token(self, run, http, token_endpoint, manifest_id, advertised,
                       scopes) -> str:
        dtype = ac.DETAILS_TYPE
        types = advertised.get("authorization_details_types_supported")
        if isinstance(types, list) and types and dtype not in types:
            dtype = str(types[0])
            run.finding("AUTHORIZATION_DETAILS_TYPE_ADJUSTED",
                        f"The server advertises authorization_details type '{dtype}', "
                        f"not '{ac.DETAILS_TYPE}'; used theirs.")
        key = self._signing_key(run)
        r = _Resp(error="not sent")
        for attempt in (1, 2):
            now = int(self._clock())
            assertion = key.sign_jwt({
                "iss": self.client_id, "sub": self.client_id, "aud": token_endpoint,
                "iat": now, "exp": now + ASSERTION_LIFETIME_SECONDS,
                "jti": str(uuid.uuid4())})       # a FRESH assertion on every attempt
            form = urlencode({
                "grant_type": "client_credentials",
                "client_assertion_type": ac.ASSERTION_TYPE,
                "client_assertion": assertion, "scope": scopes,
                "authorization_details": json.dumps(
                    [{"type": dtype, "manifest": manifest_id}])})
            r = self._send(http, "POST", token_endpoint, content=form.encode(),
                           headers={"Content-Type": "application/x-www-form-urlencoded",
                                    "Accept": "application/json"}, limit=1_000_000)
            if r.error is None:
                if attempt == 2:
                    run.finding("TOKEN_REQUEST_RETRIED",
                                "The first token request failed in transport; retried "
                                "once with a new assertion.")
                break
        if r.error is not None:
            raise run.stop("TOKEN_REFUSED", f"The token request failed: {r.error}")
        if r.status != 200:
            raise run.stop("TOKEN_REFUSED",
                           f"The sender refused the token request (HTTP {r.status})"
                           f"{': ' + excerpt(r.text()) if not r.redirect else ' (redirect not followed)'}")
        try:
            token = json.loads(r.body).get("access_token") or ""
        except ValueError:
            token = ""
        if not token:
            raise run.stop("TOKEN_REFUSED", "The token response had no access_token.")
        run.step(f"token for manifest {manifest_id}")
        return token

    def _read_published_manifest(self, run, http, base, manifest_id, embedded,
                                 token) -> None:
        url = f"{base}/List/{manifest_id}"
        self._check_url(run, url, "the published manifest URL")
        doc = self._get_json(run, http, url, token)
        if not isinstance(doc, dict):
            run.finding("PUBLISHED_MANIFEST_UNAVAILABLE",
                        f"The published manifest could not be read at {url}; "
                        "continued with the embedded copy.")
            return
        facts = ac.ManifestFacts.of(doc)
        if facts.status != "current":
            run.finding("MANIFEST_NOT_CURRENT",
                        f"The published manifest's status is '{facts.status}', "
                        "not 'current'.")
            raise run.stop("MANIFEST_NOT_CURRENT",
                           f"The published manifest is '{facts.status}'; nothing pulled.")
        if embedded is not None and not facts.same_as(ac.ManifestFacts.of(embedded)):
            run.finding("PUBLISHED_MANIFEST_DIFFERS",
                        "The published manifest differs from the embedded copy "
                        "(entries, expiry or requesting organization); the published "
                        "one is authoritative.")

    def _pull_objects(self, run, http, base, origin, token_endpoint, manifest_id,
                      advertised, scopes, token, entries) -> None:
        total = 0
        for n, e in enumerate(entries, 1):
            if n > self.max_objects:
                run.finding("OBJECT_LIMIT", f"More than {self.max_objects} objects; "
                            "the rest were skipped.")
                run.set(e.id, PulledObject(e.id, "not-pulled"))
                continue
            if not e.id or not e.url or not e.sha256 or e.size is None:
                run.finding("ENTRY_INCOMPLETE",
                            f"{e.id or '<no id>'}: the entry lacks an id, url, size "
                            "or SHA-256; not pulled.")
                run.set(e.id, PulledObject(e.id or "?", "not-pulled"))
                continue
            refusal = self._refuse_unsafe(base, origin, e)
            if refusal:
                run.finding(refusal[0], f"{e.id}: {refusal[1]}")
                run.set(e.id, PulledObject(e.id, "refused"))
                continue
            if e.size > self.max_object_bytes or total + e.size > self.max_total_bytes:
                run.finding("OBJECT_TOO_LARGE",
                            f"{e.id} declares {e.size} bytes, over the pull limits.")
                run.set(e.id, PulledObject(e.id, "not-pulled"))
                continue
            r = self._fetch_object(http, e, token)
            if r.status == 401 and r.error is None:   # token may have run out: one new token
                token = self._request_token(run, http, token_endpoint, manifest_id,
                                            advertised, scopes)
                r = self._fetch_object(http, e, token)
            obj = self._judge(run, e, r)
            run.set(e.id, obj)
            if obj.status == "saved":
                total += obj.size

    def _refuse_unsafe(self, base, origin, e: ContentEntry):
        try:
            self.guard.validate(e.url)
        except ac.UrlRefused as exc:
            return exc.code, str(exc)
        if not e.url.startswith(base + "/Binary/"):
            return "UNSAFE_URL_REFUSED", "the object URL is not under the ARex base"
        if ac.origin_of(e.url) != origin:
            return "UNSAFE_URL_REFUSED", f"the object URL is not on the ARex origin {origin}"
        return None

    def _fetch_object(self, http, e: ContentEntry, token: str) -> _Resp:
        limit = min(self.max_object_bytes, (e.size or 0) + 1)   # +1 proves a size mismatch
        return self._send(http, "GET", e.url, limit=limit, headers={
            "Authorization": f"Bearer {token}", "Accept": e.content_type or "*/*"})

    def _judge(self, run, e: ContentEntry, r: _Resp) -> PulledObject:
        if r.redirect:
            run.finding("UNSAFE_URL_REFUSED",
                        f"{e.id}: the server answered with a redirect; redirects are "
                        "never followed.")
            return PulledObject(e.id, "refused")
        if r.error is not None:
            run.finding("TRANSFER_ERROR", f"{e.id}: {r.error}")
            return PulledObject(e.id, "error")
        if r.status != 200:
            return PulledObject(e.id, f"http-{r.status}")
        actual = ac.sha256_hex(r.body)
        if len(r.body) != e.size:
            run.finding("SIZE_MISMATCH", f"{e.id}: declared {e.size} bytes, received "
                        f"{len(r.body)}{' or more' if r.truncated else ''}. Not saved.")
            return PulledObject(e.id, "size-mismatch", None, len(r.body), actual)
        if actual.lower() != e.sha256.lower():
            run.finding("DIGEST_MISMATCH", f"{e.id}: declared {e.sha256}, computed "
                        f"{actual}. Not saved.")
            return PulledObject(e.id, "digest-mismatch", None, len(r.body), actual)
        real = ac.sniff(r.body, e.content_type)
        declared = ac.base_type(e.content_type)
        if real is None:
            run.finding("ATTACHMENT_KIND_NOT_RECOGNISED",
                        f"{e.id} declares '{e.content_type}'; its bytes are not a JPEG, "
                        "PNG, PDF or plain text. Handled as opaque, never opened.")
        elif declared and declared != real:
            run.finding("CONTENT_TYPE_MISMATCH",
                        f"{e.id} declares '{e.content_type}' but its bytes are {real}; "
                        f"handled as {real}.")
        run.step(f"object {e.id}: {len(r.body)} bytes, sha-256 verified")
        return PulledObject(e.id, "saved", real or "application/octet-stream",
                            len(r.body), actual, r.body)

    # ------------------------------------------------------------------ HTTP
    def _check_url(self, run, url: str, what: str) -> None:
        try:
            self.guard.validate(url)
        except ac.UrlRefused as exc:
            raise run.stop(exc.code, f"Refused {what} ({url}): {exc}")

    def _get_json(self, run, http, url: str, token: str | None):
        headers = {"Accept": "application/fhir+json, application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = self._send(http, "GET", url, headers=headers, limit=2_000_000)
        if r.error or r.status != 200:
            return None
        try:
            return json.loads(r.body)
        except ValueError:
            return None

    def _send(self, http, method: str, url: str, *, headers: dict,
              content: bytes | None = None, limit: int) -> _Resp:
        out = _Resp()
        try:
            with http.stream(method, url, headers=headers, content=content,
                             follow_redirects=False) as resp:
                out.status = resp.status_code
                out.content_type = resp.headers.get("content-type")
                if 300 <= resp.status_code < 400:
                    out.redirect = True
                    return out
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf += chunk
                    if len(buf) > limit:
                        out.truncated = True
                        del buf[limit:]
                        break
                out.body = bytes(buf)
        except Exception as exc:    # transport-level: reset, timeout, TLS, DNS ...
            # Never include request headers (they carry tokens) in the message.
            out.error = f"{type(exc).__name__}"
            log.debug("ARex transport error for %s: %s", urlsplit(url).netloc, out.error)
        return out

    @contextmanager
    def _session(self):
        if self._http is not None:
            yield self._http
            return
        try:
            import httpx
        except ImportError as exc:      # pragma: no cover
            raise ac.ArexDependencyError(
                "The ARex consumer needs httpx: pip install 'ode-360x-adapter[arex]'"
            ) from exc
        with httpx.Client(timeout=self.timeout, follow_redirects=False) as client:
            yield client


def origin_root(url: str) -> str:
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}"


def excerpt(text: str, n: int = 200) -> str:
    return text if len(text) <= n else text[:n] + "..."


class _Run:
    def __init__(self, entries: list[ContentEntry]):
        self.entries = entries
        self.findings: list[Finding] = []
        self.steps: list[str] = []
        self.by_entry: dict[str, PulledObject] = {}
        self.stopped: str | None = None

    def step(self, text: str) -> None:
        self.steps.append(text)

    def finding(self, code: str, message: str) -> None:
        if not any(f.code == code and f.message == message for f in self.findings):
            self.findings.append(Finding(code, message))

    def set(self, entry_id: str, obj: PulledObject) -> None:
        self.by_entry[entry_id] = obj

    def stop(self, code: str, message: str) -> _Stop:
        if not any(f.code == code for f in self.findings):
            self.finding(code, message)
        self.stopped = code
        self.steps.append(f"stopped: {message}")
        return _Stop(message)

    def result(self) -> PullResult:
        objects = [self.by_entry.get(e.id) or PulledObject(e.id, "not-pulled")
                   for e in self.entries]
        return PullResult("stopped" if self.stopped else "complete", self.stopped,
                          self.findings, objects)
