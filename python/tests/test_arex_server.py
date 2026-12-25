"""The bridge's ARex content server: ContentPublisher + HTTP routes (spec: *ARex
content server*). Negative cases first-class: bad assertion, replay, wrong audience,
token for another manifest, retraction, expiry, digest check, 404-never-403."""
from __future__ import annotations

import json
import logging
import os
import time
import uuid

import pytest
from fastapi import FastAPI

import arex_support as S
from ode_adapter import arex_common as ac, arex_jwt, registry
from ode_adapter.arex_server import ArexPublisher, ClientRegistry, build_router
from ode_adapter.ports import PublishObject

BASE = "https://bridge.example.org"
ORG = "Organization/org-recv"
TE = f"{BASE}/arex/auth/token"


class Env:
    def __init__(self, tmp_path):
        self.now = time.time()
        self.key = S.key("RS384", "recv")
        reg = ClientRegistry.from_dict(S.registry_json("recv", self.key.public_jwk(), ORG))
        self.pub = ArexPublisher(data_dir=str(tmp_path / "data"), public_base_url=BASE,
                                 registry=reg, clock=lambda: self.now,
                                 signing_key=S.key("RS384", "bridge"))
        app = FastAPI()
        app.include_router(build_router(self.pub), prefix="/arex")
        self.http = S.tc(app, BASE)

    def publish(self, referral="REF-1", objs=None, org=ORG, client="recv"):
        objs = objs or [PublishObject(S.jpeg(64), "image/jpeg", "bitewing"),
                        PublishObject(S.png(32), "image/png", "pano")]
        return self.pub.publish(referral, org, client, objs)

    def assertion(self, key=None, **ov):
        now = int(self.now)
        claims = {"iss": "recv", "sub": "recv", "aud": TE, "iat": now, "exp": now + 120,
                  "jti": str(uuid.uuid4())}
        claims.update(ov)
        claims = {k: v for k, v in claims.items() if v is not None}
        return (key or self.key).sign_jwt(claims)

    def token_form(self, manifest_id, assertion=None, **ov):
        form = {"grant_type": "client_credentials",
                "client_assertion_type": ac.ASSERTION_TYPE,
                "client_assertion": assertion if assertion is not None else self.assertion(),
                "authorization_details": json.dumps(
                    [{"type": "arex-manifest", "manifest": manifest_id}])}
        form.update(ov)
        return {k: v for k, v in form.items() if v is not None}

    def token(self, manifest_id, assertion=None, **ov):
        return self.http.post(TE, data=self.token_form(manifest_id, assertion, **ov))

    def access(self, manifest_id) -> str:
        r = self.token(manifest_id)
        assert r.status_code == 200, r.text
        return r.json()["access_token"]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def auth(tok):
    return {"Authorization": f"Bearer {tok}"}


# ----------------------------------------------------------------- publish
def test_registered_plugin_names():
    import ode_adapter.plugins  # noqa: F401
    assert "arex-server" in registry.available("publisher")
    assert "none" in registry.available("publisher")
    assert "arex" in registry.available("fetcher")


def test_publish_shapes(env):
    res = env.publish()
    m = res.manifest
    assert m["resourceType"] == "List" and m["status"] == "current"
    assert ac.PROFILE_MANIFEST in m["meta"]["profile"]
    facts = ac.ManifestFacts.of(m)
    assert facts.requesting_org == ORG
    assert facts.business_identifier == "urn:ohia:referral-id|REF-1"
    days = (ac.parse_instant(facts.expires).timestamp() - env.now) / 86400
    assert 29.9 < days < 30.1
    assert len(res.entries) == 2 and len(m["entry"]) == 2
    for dr in res.entries:
        att = dr["content"][0]["attachment"]
        assert ac.PROFILE_CONTENT_ENTRY in dr["meta"]["profile"]
        assert att["url"] == f"{BASE}/arex/Binary/{dr['id']}"
        assert len(ac.read_digest(att)) == 64 and att["size"] > 0
    # bytes on disk, never in the manifest
    assert os.path.isfile(os.path.join(env.pub.data_dir, "objects", res.entries[0]["id"]))


def test_publish_requires_https_public_base_unless_insecure(tmp_path):
    reg = ClientRegistry()
    p = ArexPublisher(data_dir=str(tmp_path), public_base_url="http://bridge.local",
                      registry=reg)
    with pytest.raises(ValueError, match="https"):
        p.publish("R", ORG, "recv", [PublishObject(S.jpeg())])
    p = ArexPublisher(data_dir=str(tmp_path), public_base_url="http://bridge.local",
                      registry=reg, allow_insecure=True)
    assert p.publish("R", ORG, "recv", [PublishObject(S.jpeg())]).manifest_id
    p = ArexPublisher(data_dir=str(tmp_path), public_base_url="", registry=reg)
    with pytest.raises(ValueError, match="bridge_public_base_url"):
        p.publish("R", ORG, "recv", [PublishObject(S.jpeg())])


def test_content_type_classified_from_bytes(env):
    res = env.publish(objs=[PublishObject(S.png(), "image/jpeg", "liar")])
    assert res.entries[0]["content"][0]["attachment"]["contentType"] == "image/png"


# ----------------------------------------------------------------- discovery / jwks
def test_discovery_and_jwks(env):
    d = env.http.get("/arex/.well-known/smart-configuration").json()
    assert d["issuer"] == f"{BASE}/arex" and d["token_endpoint"] == TE
    assert d["grant_types_supported"] == ["client_credentials"]
    assert d["token_endpoint_auth_methods_supported"] == ["private_key_jwt"]
    assert d["token_endpoint_auth_signing_alg_values_supported"] == ["RS384", "ES384"]
    assert d["authorization_details_types_supported"] == ["arex-manifest"]
    assert "system/List.rs" in d["scopes_supported"] and "system/Binary.r" in d["scopes_supported"]
    r = env.http.get("/arex/jwks.json")
    assert r.headers["content-type"].startswith("application/jwk-set+json")
    keys = r.json()["keys"]
    assert len(keys) == 1 and keys[0]["kty"] == "RSA" and "d" not in keys[0]


# ----------------------------------------------------------------- happy path
def test_full_pull_flow_raw_bytes_range_and_binary(env):
    res = env.publish()
    mid, eid = res.manifest_id, res.entries[0]["id"]
    r = env.token(mid)
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 300
    assert r.headers["cache-control"] == "no-store"
    assert body["authorization_details"] == [{"type": "arex-manifest", "manifest": mid}]
    h = auth(body["access_token"])
    m = env.http.get(f"/arex/List/{mid}", headers=h)
    assert m.status_code == 200 and m.json()["status"] == "current"
    b = env.http.get(f"/arex/Binary/{eid}", headers=h)
    assert b.status_code == 200 and b.content == S.jpeg(64)
    assert b.headers["content-type"] == "image/jpeg"
    assert b.headers["x-content-type-options"] == "nosniff"
    part = env.http.get(f"/arex/Binary/{eid}", headers={**h, "Range": "bytes=0-9"})
    assert part.status_code == 206 and part.content == S.jpeg(64)[:10]
    assert part.headers["content-range"] == f"bytes 0-9/{len(S.jpeg(64))}"
    tail = env.http.get(f"/arex/Binary/{eid}", headers={**h, "Range": "bytes=-4"})
    assert tail.status_code == 206 and tail.content == S.jpeg(64)[-4:]
    assert env.http.get(f"/arex/Binary/{eid}", headers={**h, "Range": "bytes=999-"}
                        ).status_code == 416
    fb = env.http.get(f"/arex/Binary/{eid}", headers={**h, "Accept": "application/fhir+json"})
    assert fb.json()["resourceType"] == "Binary"
    import base64
    assert base64.b64decode(fb.json()["data"]) == S.jpeg(64)


def test_ec_client_accepted(tmp_path):
    e = Env(tmp_path)
    ek = S.key("ES384", "recv-ec")
    e.pub.registry.register(__import__("ode_adapter.arex_server", fromlist=["x"]).ClientEntry(
        "ecc", ORG, {}, {"keys": [ek.public_jwk()]}))
    res = e.pub.publish("R", ORG, "ecc", [PublishObject(S.jpeg())])
    now = int(e.now)
    a = ek.sign_jwt({"iss": "ecc", "sub": "ecc", "aud": TE, "exp": now + 100,
                     "jti": "j1"})
    assert e.token(res.manifest_id, a).status_code == 200


def test_search_by_transaction_identifier(env):
    res = env.publish(referral="REF-9")
    h = auth(env.access(res.manifest_id))
    r = env.http.get("/arex/List", params={
        "arex-manifest-transaction-identifier": "urn:ohia:referral-id|REF-9"}, headers=h)
    assert r.json()["total"] == 1
    r = env.http.get("/arex/List", params={
        "arex-manifest-transaction-identifier": "urn:ohia:referral-id|OTHER"}, headers=h)
    assert r.json()["total"] == 0
    assert env.http.get("/arex/List", headers=h).status_code == 400


# ----------------------------------------------------------------- assertion failures
def _bad_assertions(env):
    now = int(env.now)
    other = S.key("RS384", "stranger")
    from cryptography.hazmat.primitives.asymmetric import rsa
    weak = arex_jwt.SigningKey.__new__(arex_jwt.SigningKey)
    yield "bad signature", env.assertion(key=other)
    yield "unknown client", env.assertion(iss="nobody", sub="nobody")
    yield "iss != sub", env.assertion(sub="someone-else")
    yield "wrong audience", env.assertion(aud=f"{BASE}/arex/auth/token/")
    yield "audience of another server", env.assertion(aud="https://evil.example.org/token")
    yield "expired", env.assertion(exp=now - 120)
    yield "exp beyond 5 minutes", env.assertion(exp=now + 400)
    yield "no exp", env.assertion(exp=None)
    yield "no jti", env.assertion(jti=None)
    yield "blank jti", env.assertion(jti="  ")
    yield "garbage", "not.a.jwt"
    yield "empty", ""
    yield "alg none", ".".join([arex_jwt.b64u(b'{"alg":"none"}'),
                                arex_jwt.b64u(json.dumps({
                                    "iss": "recv", "sub": "recv", "aud": TE,
                                    "exp": now + 60, "jti": "z"}).encode()), ""])
    yield "alg HS256 keyed with the public key", ".".join([
        arex_jwt.b64u(b'{"alg":"HS256"}'), arex_jwt.b64u(json.dumps({
            "iss": "recv", "sub": "recv", "aud": TE, "exp": now + 60, "jti": "h"}).encode()),
        arex_jwt.b64u(b"x" * 32)])


def test_every_assertion_failure_is_the_same_401_invalid_client(env):
    res = env.publish()
    seen = set()
    for why, a in _bad_assertions(env):
        r = env.token(res.manifest_id, a)
        assert r.status_code == 401, why
        assert r.json()["error"] == "invalid_client", why
        seen.add(r.text)
    assert len(seen) == 1            # byte-identical: nothing leaks about the cause


def test_missing_assertion_fields_and_type_are_invalid_client(env):
    res = env.publish()
    f = env.token_form(res.manifest_id)
    for k in ("client_assertion", "client_assertion_type"):
        g = {x: y for x, y in f.items() if x != k}
        assert env.http.post(TE, data=g).status_code == 401
    assert env.http.post(TE, data={**f, "client_assertion_type": "x"}).status_code == 401


def test_replayed_jti_refused(env):
    res = env.publish()
    a = env.assertion()
    assert env.token(res.manifest_id, a).status_code == 200
    r = env.token(res.manifest_id, a)
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"


def test_weak_rsa_registered_key_refused(tmp_path):
    from cryptography.hazmat.primitives.asymmetric import rsa
    e = Env(tmp_path)
    weak_priv = rsa.generate_private_key(65537, 1024)
    weak = arex_jwt.public_jwk_of(weak_priv.public_key(), "RS384", "weak")
    e.pub.registry.register(__import__("ode_adapter.arex_server", fromlist=["x"]).ClientEntry(
        "weak", ORG, {}, {"keys": [weak]}))
    res = e.pub.publish("R", ORG, "weak", [PublishObject(S.jpeg())])
    # sign with the weak key by hand (SigningKey itself refuses weak keys)
    c = arex_jwt._crypto()
    hdr = arex_jwt.b64u(json.dumps({"alg": "RS384", "kid": "weak"}).encode())
    pl = arex_jwt.b64u(json.dumps({"iss": "weak", "sub": "weak", "aud": TE,
                                   "exp": int(e.now) + 60, "jti": "w"}).encode())
    sig = weak_priv.sign(f"{hdr}.{pl}".encode(), c["padding"].PKCS1v15(), c["hashes"].SHA384())
    r = e.token(res.manifest_id, f"{hdr}.{pl}.{arex_jwt.b64u(sig)}")
    assert r.status_code == 401


def test_other_request_errors(env):
    res = env.publish()
    mid = res.manifest_id
    assert env.token(mid, grant_type="password").json()["error"] == "unsupported_grant_type"
    assert env.token(mid, authorization_details=None).status_code == 400
    assert env.token(mid, authorization_details="not json").json()["error"] == "invalid_request"
    two = json.dumps([{"type": "arex-manifest", "manifest": mid},
                      {"type": "arex-manifest", "manifest": "x"}])
    assert env.token(mid, authorization_details=two).json()["error"] == "invalid_request"
    wrong_type = json.dumps([{"type": "other", "manifest": mid}])
    assert env.token(mid, authorization_details=wrong_type).json()["error"] == "invalid_request"
    assert env.token(mid, scope="system/Everything.*").json()["error"] == "invalid_scope"
    r = env.token(mid, scope="system/List.rs")
    assert r.status_code == 200 and r.json()["scope"] == "system/List.rs"
    r = env.http.post(TE, json={"a": 1})
    assert r.status_code == 415
    # the test server's own client asks for these scopes: they must work
    assert env.token(mid, scope="system/List.r system/DocumentReference.r "
                                "system/Provenance.r system/Binary.r").status_code == 200


def test_unknown_manifest_and_other_clients_manifest_are_invalid_grant(env):
    env.publish()
    assert env.token("nope").json()["error"] == "invalid_grant"
    env.pub.registry.register(__import__("ode_adapter.arex_server", fromlist=["x"]).ClientEntry(
        "other", ORG, {}, {"keys": [S.key("RS384", "recv").public_jwk()]}))
    res = env.pub.publish("R2", ORG, "other", [PublishObject(S.jpeg())])
    r = env.token(res.manifest_id)           # authenticated as `recv`, manifest is `other`'s
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_client_must_play_the_manifest_organization(env):
    res = env.publish(org="Organization/someone-else")
    assert env.token(res.manifest_id).json()["error"] == "invalid_grant"


def test_organization_by_use_case_counts(tmp_path):
    e = Env(tmp_path)
    e.pub.registry.register(__import__("ode_adapter.arex_server", fromlist=["x"]).ClientEntry(
        "uc", None, {"uc04a": "Organization/org-uc04"},
        {"keys": [e.key.public_jwk()]}))
    res = e.pub.publish("R", "Organization/org-uc04", "uc", [PublishObject(S.jpeg())])
    a = e.assertion(iss="uc", sub="uc")
    assert e.token(res.manifest_id, a).status_code == 200


# ----------------------------------------------------------------- token scope: one manifest
def test_token_for_another_manifest_is_404_never_403(env):
    a, b = env.publish("REF-A"), env.publish("REF-B")
    tok = env.access(a.manifest_id)
    h = auth(tok)
    assert env.http.get(f"/arex/List/{a.manifest_id}", headers=h).status_code == 200
    assert env.http.get(f"/arex/List/{b.manifest_id}", headers=h).status_code == 404
    assert env.http.get(f"/arex/Binary/{b.entries[0]['id']}", headers=h).status_code == 404
    assert env.http.get(f"/arex/Binary/{a.entries[0]['id']}", headers=h).status_code == 200
    assert env.http.get("/arex/Binary/does-not-exist", headers=h).status_code == 404
    codes = {env.http.get(f"/arex/Binary/{x}", headers=h).status_code
             for x in (b.entries[0]["id"], "nope", "../etc/passwd")}
    assert 403 not in codes


def test_no_or_bad_token_is_401_with_bearer_challenge(env):
    res = env.publish()
    for headers in ({}, auth("garbage"), {"Authorization": "Basic abc"}):
        r = env.http.get(f"/arex/List/{res.manifest_id}", headers=headers)
        assert r.status_code == 401
        assert r.headers["www-authenticate"].startswith("Bearer")
    assert env.http.get(f"/arex/Binary/{res.entries[0]['id']}").status_code == 401


def test_token_lasts_300_seconds(env):
    res = env.publish()
    tok = env.access(res.manifest_id)
    env.now += 299
    assert env.http.get(f"/arex/List/{res.manifest_id}", headers=auth(tok)).status_code == 200
    env.now += 2
    assert env.http.get(f"/arex/List/{res.manifest_id}", headers=auth(tok)).status_code == 401


def test_retraction_stops_retrieval_at_once(env):
    res = env.publish()
    tok = env.access(res.manifest_id)
    h = auth(tok)
    eid = res.entries[0]["id"]
    assert env.http.get(f"/arex/Binary/{eid}", headers=h).status_code == 200
    env.pub.retract(res.manifest_id)
    assert env.http.get(f"/arex/Binary/{eid}", headers=h).status_code == 404
    assert env.http.get(f"/arex/List/{res.manifest_id}", headers=h).status_code == 404
    assert env.token(res.manifest_id).json()["error"] == "invalid_grant"
    assert not os.path.exists(os.path.join(env.pub.data_dir, "objects", eid))


def test_expiry_ends_retrieval_whatever_the_token_says(env):
    res = env.publish()
    mid = res.manifest_id
    env.now += 29 * 86400
    live = env.pub.tokens.issue("recv", mid)          # a perfectly valid token ...
    assert env.http.get(f"/arex/List/{mid}", headers=auth(live)).status_code == 200
    env.now += 2 * 86400                              # ... but the manifest has expired
    live = env.pub.tokens.issue("recv", mid)
    assert env.http.get(f"/arex/List/{mid}", headers=auth(live)).status_code == 404
    assert env.http.get(f"/arex/Binary/{res.entries[0]['id']}",
                        headers=auth(live)).status_code == 404
    assert env.token(mid).json()["error"] == "invalid_grant"


def test_digest_checked_before_serving(env):
    res = env.publish()
    eid = res.entries[0]["id"]
    h = auth(env.access(res.manifest_id))
    with open(os.path.join(env.pub.data_dir, "objects", eid), "ab") as fh:
        fh.write(b"tampered")
    r = env.http.get(f"/arex/Binary/{eid}", headers=h)
    assert r.status_code == 500 and b"tampered" not in r.content
    other = res.entries[1]["id"]
    assert env.http.get(f"/arex/Binary/{other}", headers=h).status_code == 200


def test_path_traversal_ids_are_not_found(env):
    res = env.publish()
    h = auth(env.access(res.manifest_id))
    for bad in ("..%2F..%2Fetc%2Fpasswd", "%2e%2e", "a%2Fb"):
        assert env.http.get(f"/arex/Binary/{bad}", headers=h).status_code in (404, 405)


def test_tokens_and_assertions_never_logged(env, caplog):
    caplog.set_level(logging.DEBUG)
    res = env.publish()
    a = env.assertion()
    r = env.token(res.manifest_id, a)
    tok = r.json()["access_token"]
    env.http.get(f"/arex/List/{res.manifest_id}", headers=auth(tok))
    env.http.get(f"/arex/Binary/{res.entries[0]['id']}", headers=auth(tok))
    env.token(res.manifest_id, a)       # replay -> failure path logs too
    logged = caplog.text + json.dumps(list(env.pub.access_log))
    assert tok not in logged and a not in logged
    assert env.pub.access_log, "retrievals are audit-logged"


def test_registry_loads_from_json_file(tmp_path):
    path = tmp_path / "clients.json"
    path.write_text(json.dumps(S.registry_json(
        "ohia-test-server", S.key("RS384", "ts").public_jwk(),
        "Organization/org-restorative-dental-tx",
        {"uc04a": "Organization/org-barton-springs-dental"})))
    reg = ClientRegistry.from_file(str(path))
    c = reg.find("ohia-test-server")
    assert c.organization_for("uc04a") == "Organization/org-barton-springs-dental"
    assert c.organization_for("uc07") == "Organization/org-restorative-dental-tx"
    assert c.plays("https://x/fhir/Organization/org-barton-springs-dental")
    assert not c.plays("Organization/other") and reg.find("nope") is None


def test_who_reads_a_manifest_or_an_image_is_in_the_audit_log(env, tmp_path):
    from ode_adapter.audit import AuditLog
    res = env.publish()
    h = auth(env.access(res.manifest_id))
    env.pub.log_to = AuditLog(tmp_path / "audit.jsonl")
    binary = f"/arex/Binary/{res.entries[0]['id']}"
    env.http.get("/arex/List", params={"arex-manifest-transaction-identifier": "REF-1"}, headers=h)
    env.http.get("/arex/List", params={"arex-manifest-transaction-identifier": "REF-9"}, headers=h)
    env.http.get(binary, headers=h)
    env.http.get(binary, headers=h | {"Range": "bytes=9999999-"})
    env.http.get(binary, headers=auth("a guess"))
    got = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert [(e["action"], e.get("kind"), e.get("status")) for e in got] == [
        ("image-served", "manifest", 200), ("image-served", "manifest", 404), ("image-served", "object", 200),
        ("image-served", "object", 416), ("sign-in-refused", None, None)]
