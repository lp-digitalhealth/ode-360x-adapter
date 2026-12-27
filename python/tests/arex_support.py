"""In-process stand-ins for the ARex / ohia-test-server tests. No network is used:
servers are FastAPI apps driven through Starlette's TestClient (an httpx.Client), and
host-name resolution is a stub.

* FakeDentalArex  — an independent ARex content server (a dental system) the bridge
                    PULLS from. Verifies assertions with PyJWT, not with the bridge's
                    own code, and has switches for every negative case.
* FakeTestServer  — the OHIA test server: POST /ode/receive/{useCase}, receipts, /fhir,
                    and an ARex CLIENT that calls back to the bridge's publisher.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import sys
import time
import uuid
from urllib.parse import parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from fastapi import FastAPI, Request                         # noqa: E402
from fastapi.responses import JSONResponse, Response         # noqa: E402
from starlette.testclient import TestClient                  # noqa: E402

from ode_adapter import arex_common as ac                    # noqa: E402
from ode_adapter.arex_jwt import SigningKey                  # noqa: E402

PUBLIC_IP = "93.184.216.34"
TOKEN = "test-shared-token-DO-NOT-LEAK"   # a made-up value, only used by the fakes

_KEYS: dict[str, SigningKey] = {}


def key(alg: str = "RS384", name: str = "default") -> SigningKey:
    """Test keys are generated at test time, never committed. Cached per process."""
    k = f"{alg}:{name}"
    if k not in _KEYS:
        _KEYS[k] = SigningKey.generate(alg, kid=f"kid-{name}")
    return _KEYS[k]


def resolver(host: str) -> list[str]:
    """Stub DNS: names starting with internal/loopback/linklocal resolve to non-public
    addresses, `nxdomain...` does not resolve, everything else is public."""
    if host.startswith("internal"):
        return ["10.1.2.3"]
    if host.startswith("loopback"):
        return ["127.0.0.1"]
    if host.startswith("linklocal"):
        return ["169.254.169.254"]
    if host.startswith("nxdomain"):
        raise socket.gaierror("no such host")
    return [PUBLIC_IP]


def jpeg(n: int = 64, seed: int = 1) -> bytes:
    return b"\xff\xd8\xff\xe0" + bytes((seed + i) % 251 for i in range(n))


def png(n: int = 64) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + bytes(i % 251 for i in range(n))


def pdf() -> bytes:
    return b"%PDF-1.4\n% fake\n%%EOF\n"


def registry_json(client_id: str, jwk: dict, org: str,
                  by_use_case: dict | None = None) -> dict:
    return {"clients": [{"clientId": client_id, "requestingOrganization": org,
                         "organizationsByUseCase": by_use_case or {},
                         "jwks": {"keys": [jwk]}}]}


def content_entry(entry_id: str, url: str, data: bytes, ctype: str = "image/jpeg",
                  name: str = "photo", declared_sha: str | None = None,
                  declared_size: int | None = None) -> dict:
    return {"resourceType": "DocumentReference", "id": entry_id,
            "meta": {"profile": [ac.PROFILE_CONTENT_ENTRY]}, "status": "current",
            "content": [{"attachment": {
                "extension": [ac.digest_extension(declared_sha or ac.sha256_hex(data))],
                "contentType": ctype, "url": url,
                "size": len(data) if declared_size is None else declared_size,
                "title": name}}]}


def manifest(manifest_id: str, entry_ids: list[str], org: str = "Organization/org-x",
             expires: str = "2099-01-01T00:00:00Z", status: str = "current",
             referral: str = "REF-1") -> dict:
    return {"resourceType": "List", "id": manifest_id,
            "meta": {"profile": [ac.PROFILE_MANIFEST]}, "status": status, "mode": "snapshot",
            "extension": [
                {"url": ac.EXT_EXPIRES, "valueInstant": expires},
                {"url": ac.EXT_TXN_CONTEXT, "extension": [
                    {"url": "businessIdentifier", "valueIdentifier": {
                        "system": "urn:ohia:referral-id", "value": referral}},
                    {"url": "requestingOrganization", "valueReference": {"reference": org}}]}],
            "entry": [{"item": {"reference": f"DocumentReference/{i}"}} for i in entry_ids]}


# --------------------------------------------------------------------------- #
# A dental system's ARex content server (independent of the bridge's own code)
# --------------------------------------------------------------------------- #
class FakeDentalArex:
    """Serves one manifest and its objects under /arex. Switch attributes to break it."""

    def __init__(self, client_id: str, client_jwk: dict,
                 host: str = "https://dental.example.org", manifest_id: str = "MAN-1"):
        import jwt as pyjwt        # PyJWT: independent verification of the bridge's JWTs
        self.pyjwt = pyjwt
        self.client_id, self.jwk, self.host = client_id, client_jwk, host.rstrip("/")
        self.manifest_id = manifest_id
        self.objects: dict[str, tuple[bytes, str]] = {}       # id -> (bytes, ctype)
        self.served: dict[str, bytes] = {}                    # override: id -> served bytes
        self.manifest_status = "current"
        self.published_manifest: dict | None = None
        self.manifest_missing = False
        self.discovery_at_base = True
        self.discovery_at_origin = False
        self.advertise_types: list[str] | None = ["arex-manifest"]
        self.advertise_scopes = ["system/List.rs", "system/Binary.r"]
        self.token_status = 200                    # set 400 to refuse (e.g. retracted)
        self.fail_first_token_post = False
        self.expire_first_token = False            # first object GET -> 401
        self.redirect_object: str | None = None
        self.token_endpoint_override: str | None = None
        self.token_requests: list[dict] = []
        self.requests: list[tuple[str, str]] = []  # (method, path)
        self.evil_hits = 0
        self._seen_jti: set[str] = set()
        self._tokens: dict[str, float] = {}
        self._token_posts = 0
        self._object_gets = 0
        self.app = self._build()
        self.client = TestClient(self.app, base_url=self.host)

    @property
    def base(self) -> str:
        return f"{self.host}/arex"

    @property
    def token_endpoint(self) -> str:
        return self.token_endpoint_override or f"{self.base}/auth/token"

    def add(self, entry_id: str, data: bytes, ctype: str = "image/jpeg") -> str:
        self.objects[entry_id] = (data, ctype)
        return f"{self.base}/Binary/{entry_id}"

    def entry(self, entry_id: str, name: str = "photo") -> dict:
        data, ctype = self.objects[entry_id]
        return content_entry(entry_id, f"{self.base}/Binary/{entry_id}", data, ctype, name)

    def make_manifest(self, **kw) -> dict:
        return manifest(self.manifest_id, list(self.objects), **kw)

    def _build(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.middleware("http")
        async def record(request: Request, call_next):
            fake.requests.append((request.method, request.url.path))
            return await call_next(request)

        def disc():
            return {"issuer": fake.base, "token_endpoint": fake.token_endpoint,
                    "authorization_details_types_supported": fake.advertise_types,
                    "scopes_supported": fake.advertise_scopes}

        @app.get("/arex/.well-known/smart-configuration")
        def d_base():
            return disc() if fake.discovery_at_base else Response(status_code=404)

        @app.get("/.well-known/smart-configuration")
        def d_origin():
            return disc() if fake.discovery_at_origin else Response(status_code=404)

        @app.post("/arex/auth/token")
        async def token(request: Request):
            fake._token_posts += 1
            if fake.fail_first_token_post and fake._token_posts == 1:
                raise RuntimeError("connection reset")
            form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
            fake.token_requests.append(form)
            if fake.token_status != 200:
                return JSONResponse({"error": "invalid_grant"}, status_code=fake.token_status)
            try:
                pub = fake.pyjwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(fake.jwk)) \
                    if fake.jwk["kty"] == "RSA" else \
                    fake.pyjwt.algorithms.ECAlgorithm.from_jwk(json.dumps(fake.jwk))
                claims = fake.pyjwt.decode(
                    form["client_assertion"], pub, algorithms=["RS384", "ES384"],
                    audience=fake.token_endpoint, options={"require": ["exp", "iss", "sub"]})
            except Exception:
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            if claims["iss"] != fake.client_id or claims["sub"] != fake.client_id \
                    or claims["jti"] in fake._seen_jti or claims["exp"] - time.time() > 300:
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            fake._seen_jti.add(claims["jti"])
            tok = uuid.uuid4().hex
            fake._tokens[tok] = time.time() + 300
            return {"access_token": tok, "token_type": "bearer", "expires_in": 300}

        def authed(request: Request) -> bool:
            h = request.headers.get("authorization", "")
            return h.startswith("Bearer ") and h[7:] in fake._tokens

        @app.get("/arex/List/{mid}")
        def get_list(mid: str, request: Request):
            if not authed(request):
                return Response(status_code=401)
            if fake.manifest_missing or mid != fake.manifest_id:
                return Response(status_code=404)
            m = fake.published_manifest or fake.make_manifest(status=fake.manifest_status)
            m = {**m, "status": fake.manifest_status}
            return JSONResponse(m, media_type="application/fhir+json")

        @app.get("/arex/Binary/{bid}")
        def get_bin(bid: str, request: Request):
            fake._object_gets += 1
            if fake.expire_first_token and fake._object_gets == 1:
                return Response(status_code=401)
            if not authed(request):
                return Response(status_code=401)
            if fake.redirect_object == bid:
                return Response(status_code=302,
                                headers={"Location": "https://evil.example.org/evil"})
            if bid not in fake.objects:
                return Response(status_code=404)
            data, ctype = fake.objects[bid]
            return Response(fake.served.get(bid, data), media_type=ctype)

        @app.get("/evil")
        def evil():
            fake.evil_hits += 1
            return Response(b"evil")

        return app


# --------------------------------------------------------------------------- #
# The OHIA test server stand-in
# --------------------------------------------------------------------------- #
class FakeTestServer:
    """Implements what the bridge plugin calls: bearer-protected /ode/receive/{uc},
    /hie/connie/fhir, /fhir (store, Task/SR search, PATCH), /ode/receipts/{id}. After a
    `receive` it acts as an ARex CLIENT of the bridge: on the first receipt read it
    pulls the manifest's objects from the bridge's publisher (callback), then reports
    state=complete with findings and objects, like the real server."""

    def __init__(self, bridge_http: TestClient | None = None,
                 signing_key: SigningKey | None = None,
                 client_id: str = "ohia-test-server", token: str = TOKEN):
        self.token = token
        self.bridge_http = bridge_http
        self.key = signing_key
        self.client_id = client_id
        self.calls: list[dict] = []
        self.store: dict[tuple[str, str], dict] = {}
        self.receipts: dict[str, dict] = {}
        self.pulled: dict[str, bytes] = {}
        self.fail_with: dict[str, tuple[int, dict]] = {}   # route key -> (status, body)
        self.omit_x_receipt_id = False
        self.app = self._build()
        self.client = TestClient(self.app, base_url="https://server.example.org")

    # -- helpers ------------------------------------------------------------- #
    def _ok(self, request: Request) -> bool:
        return request.headers.get("authorization") == f"Bearer {self.token}"

    def _build(self) -> FastAPI:
        app = FastAPI()
        s = self

        @app.middleware("http")
        async def record(request: Request, call_next):
            s.calls.append({"method": request.method, "path": request.url.path,
                            "query": request.url.query,
                            "auth": request.headers.get("authorization"),
                            "ctype": request.headers.get("content-type")})
            if not s._ok(request):
                return Response("unauthorized", status_code=401,
                                headers={"WWW-Authenticate": "Bearer"})
            return await call_next(request)

        def store_bundle(bundle: dict) -> dict:
            out = []
            for e in bundle.get("entry", []):
                r = e["resource"]
                rid = r.get("id") or uuid.uuid4().hex[:8]
                s.store[(r["resourceType"], rid)] = {**r, "id": rid}
                out.append({"response": {"status": "200 OK",
                                         "location": f"{r['resourceType']}/{rid}"},
                            "resource": {**r, "id": rid}})
            return {"resourceType": "Bundle", "type": "transaction-response", "entry": out}

        @app.post("/ode/receive/{use_case}")
        async def receive(use_case: str, request: Request):
            if "receive" in s.fail_with:
                st, body = s.fail_with["receive"]
                return JSONResponse(body, status_code=st)
            if use_case not in ("uc03", "uc04a", "uc07"):
                return JSONResponse({"error": "unknown use case"}, status_code=422)
            bundle = json.loads(await request.body())
            resp = store_bundle(bundle)
            rid = uuid.uuid4().hex[:12]
            s.receipts[rid] = {"id": rid, "state": "pending", "useCase": use_case,
                               "bundle": bundle}
            headers = {"Link": f'<https://server.example.org/ode/receipts/{rid}>; rel="receipt"'}
            if not s.omit_x_receipt_id:
                headers["X-Receipt-Id"] = rid
            return JSONResponse(resp, media_type="application/fhir+json", headers=headers)

        @app.post("/hie/connie/fhir")
        async def hie(request: Request):
            return JSONResponse(store_bundle(json.loads(await request.body())))

        @app.post("/fhir")
        async def fhir_tx(request: Request):
            if "store" in s.fail_with:
                st, body = s.fail_with["store"]
                return JSONResponse(body, status_code=st)
            return JSONResponse(store_bundle(json.loads(await request.body())))

        @app.patch("/fhir/{rtype}/{rid}")
        async def patch(rtype: str, rid: str, request: Request):
            ops = json.loads(await request.body())
            res = s.store.get((rtype, rid), {"resourceType": rtype, "id": rid})
            for op in ops:
                res[op["path"].lstrip("/")] = op["value"]
            s.store[(rtype, rid)] = res
            return res

        @app.get("/fhir/{rtype}/{rid}")
        def read(rtype: str, rid: str):
            r = s.store.get((rtype, rid))
            return JSONResponse(r) if r else JSONResponse(          # as in the server's API_REFERENCE.md
                {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "code": "not-found"}]}, status_code=404)

        @app.get("/fhir/{rtype}")
        def search(rtype: str, request: Request):
            ident = request.query_params.get("identifier", "")
            sysm, _, val = ident.partition("|")
            hits = [r for (t, _), r in s.store.items() if t == rtype and any(
                i.get("system") == sysm and i.get("value") == val
                for i in r.get("identifier", []))]
            return {"resourceType": "Bundle", "type": "searchset",
                    "entry": [{"resource": h} for h in hits]}

        @app.get("/ode/receipts/{rid}")
        def receipt(rid: str):
            r = s.receipts.get(rid)
            if r is None:
                return Response(status_code=404)
            has_manifest = any(ac.is_manifest(e["resource"]) for e in r["bundle"]["entry"])
            if r["state"] == "pending" and (s.bridge_http is not None or not has_manifest):
                s._callback(r)
            return {k: v for k, v in r.items() if k != "bundle"}

        return app

    # -- the ARex callback: this server is an ARex CLIENT of the bridge --------- #
    def _callback(self, r: dict) -> None:
        findings: list[dict] = []
        objects: list[dict] = []
        stopped = None
        bundle = r["bundle"]
        res = [e["resource"] for e in bundle["entry"]]
        mans = [x for x in res if ac.is_manifest(x)]
        r["manifestId"] = mans[0]["id"] if mans else None
        r["accepted"] = True
        if not mans:
            r["state"] = "complete"
            r["findings"] = [{"code": "NO_AREX_MANIFEST", "message": "nothing to pull"}]
            r["objects"] = []
            return
        man = mans[0]
        by_id = {f"DocumentReference/{x['id']}": x for x in res
                 if ac.is_content_entry(x)}
        entries = []
        for item in man["entry"]:
            dr = by_id[ac.normalize_ref(item["item"]["reference"])]
            att = dr["content"][0]["attachment"]
            entries.append((dr["id"], att["url"], att["size"], ac.read_digest(att)))
        base = entries[0][1].split("/Binary/")[0]
        origin = base.rsplit("/arex", 1)[0]
        http = self.bridge_http
        disc = http.get(f"{base}/.well-known/smart-configuration").json()
        te = disc["token_endpoint"]
        now = int(time.time())
        assertion = self.key.sign_jwt({"iss": self.client_id, "sub": self.client_id,
                                       "aud": te, "iat": now, "exp": now + 120,
                                       "jti": str(uuid.uuid4())})
        tr = http.post(te, data={
            "grant_type": "client_credentials",
            "client_assertion_type": ac.ASSERTION_TYPE, "client_assertion": assertion,
            "scope": "system/List.r system/DocumentReference.r system/Provenance.r system/Binary.r",
            "authorization_details": json.dumps(
                [{"type": "arex-manifest", "manifest": man["id"]}])})
        if tr.status_code != 200:
            findings.append({"code": "TOKEN_REFUSED",
                             "message": f"bridge refused the token (HTTP {tr.status_code})"})
            stopped = "TOKEN_REFUSED"
        else:
            tok = tr.json()["access_token"]
            h = {"Authorization": f"Bearer {tok}"}
            pub = http.get(f"{base}/List/{man['id']}", headers=h)
            if pub.status_code != 200 or pub.json().get("status") != "current":
                findings.append({"code": "MANIFEST_NOT_CURRENT", "message": "not current"})
                stopped = "MANIFEST_NOT_CURRENT"
            else:
                for eid, url, size, digest in entries:
                    g = http.get(url, headers={**h, "Accept": "image/jpeg"})
                    if g.status_code != 200:
                        objects.append({"entryId": eid, "status": f"http-{g.status_code}"})
                        continue
                    if len(g.content) != size or ac.sha256_hex(g.content) != digest:
                        findings.append({"code": "DIGEST_MISMATCH", "message": eid})
                        objects.append({"entryId": eid, "status": "digest-mismatch"})
                        continue
                    self.pulled[eid] = g.content
                    objects.append({"entryId": eid, "status": "saved"})
                findings.append({"code": "SIGNATURE_NOT_VERIFIED",
                                 "message": "manifest signature not verified (draft)"})
        r.update({"state": "complete", "findings": findings, "objects": objects,
                  "stoppedBecause": stopped})


def tc(app: FastAPI, base: str) -> TestClient:
    return TestClient(app, base_url=base)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# --------------------------------------------------------------------------- #
# A Referral Note CDA carrying observationMedia
# --------------------------------------------------------------------------- #
def cda_with_media(media: list[tuple[str, str, bytes, str]]) -> str:
    """The sample Referral Note with extra observationMedia. `media` items:
    (ID, mediaType, bytes, caption)."""
    with open(os.path.join(ROOT, "samples", "referral_request.xml"), encoding="utf-8") as fh:
        cda = fh.read()
    narrative = "".join(f'<renderMultiMedia referencedObject="{i}"><caption>{cap}</caption>'
                        "</renderMultiMedia>" for i, _t, _d, cap in media)
    entries = "".join(
        f'<entry><observationMedia classCode="OBS" moodCode="EVN" ID="{i}">'
        '<templateId root="2.16.840.1.113883.10.20.6.2.1"/>'
        f'<value xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="ED" '
        f'mediaType="{t}" representation="B64">{b64(d)}</value></observationMedia></entry>'
        for i, t, d, _c in media)
    section = ('<component><section><code code="55113-5" codeSystem="2.16.840.1.113883.6.1" '
               f'displayName="Key images"/><title>Images</title><text>{narrative}</text>'
               f"{entries}</section></component>")
    return cda.replace("</structuredBody>", section + "</structuredBody>")
