"""ARex consumer (ContentFetcher 'arex') against an independent fake dental ARex
server. Covers *Pulling*, the safety rules and the limits."""
from __future__ import annotations

import json
import logging
import time

import pytest

import arex_support as S
from ode_adapter import arex_common as ac, arex_jwt
from ode_adapter.arex_client import ArexFetcher
from ode_adapter.ports import ContentEntry

pytest.importorskip("jwt")

CID = "bridge-client"


def make(alg="RS384", **fake_kw):
    key = S.key(alg, "bridge-client")
    dental = S.FakeDentalArex(CID, key.public_jwk())
    fetcher = ArexFetcher(client_id=CID, private_key=key, http=dental.client,
                          resolver=S.resolver, allow_insecure=False)
    return dental, fetcher


def two(dental):
    dental.add("e1", S.jpeg(80, 1), "image/jpeg")
    dental.add("e2", S.png(50), "image/png")
    return [ContentEntry(i, f"{dental.base}/Binary/{i}", ct, len(d), ac.sha256_hex(d), i)
            for i, (d, ct) in dental.objects.items()]


def codes(res):
    return res.finding_codes()


def test_happy_path_verified_bytes_and_one_token_per_manifest():
    dental, f = make()
    entries = two(dental)
    res = f.pull("MAN-1", dental.base, entries, embedded_manifest=dental.make_manifest())
    assert res.state == "complete" and res.stopped_because is None
    assert [o.status for o in res.objects] == ["saved", "saved"]
    assert res.objects[0].data == S.jpeg(80, 1) and res.objects[1].data == S.png(50)
    assert res.objects[0].content_type == "image/jpeg"
    assert res.objects[0].sha256 == ac.sha256_hex(S.jpeg(80, 1))
    assert len(dental.token_requests) == 1                      # ONE token for 2 objects
    assert codes(res) == ["SIGNATURE_NOT_VERIFIED"]             # named, never claimed verified
    methods = [m for m, _ in dental.requests]
    assert methods.count("POST") == 1


def test_assertion_and_token_request_shape():
    dental, f = make()
    f.pull("MAN-1", dental.base, two(dental))
    form = dental.token_requests[0]
    assert form["grant_type"] == "client_credentials"
    assert form["client_assertion_type"] == ac.ASSERTION_TYPE
    assert form["scope"] == "system/List.rs system/Binary.r"
    assert json.loads(form["authorization_details"]) == [
        {"type": "arex-manifest", "manifest": "MAN-1"}]
    import jwt
    hdr = jwt.get_unverified_header(form["client_assertion"])
    claims = jwt.decode(form["client_assertion"], options={"verify_signature": False})
    assert hdr["alg"] == "RS384" and hdr["kid"] == "kid-bridge-client"
    assert claims["iss"] == claims["sub"] == CID
    assert claims["aud"] == f"{dental.base}/auth/token"        # exact
    assert 0 < claims["exp"] - time.time() <= 125 and claims["exp"] - claims["iat"] == 120
    assert claims["jti"]


def test_es384_client():
    dental, f = make("ES384")
    res = f.pull("MAN-1", dental.base, two(dental))
    assert [o.status for o in res.objects] == ["saved", "saved"]


def test_two_manifests_two_tokens_and_unique_jti():
    dental, f = make()
    entries = two(dental)
    f.pull("MAN-1", dental.base, entries)
    f.pull("MAN-1", dental.base, entries)
    assert len(dental.token_requests) == 2
    import jwt
    jtis = {jwt.decode(t["client_assertion"], options={"verify_signature": False})["jti"]
            for t in dental.token_requests}
    assert len(jtis) == 2


def test_extra_scopes_requested_only_when_offered():
    dental, f = make()
    dental.advertise_scopes += ["system/DocumentReference.r", "system/Provenance.r"]
    f.pull("MAN-1", dental.base, two(dental))
    assert dental.token_requests[0]["scope"].split() == [
        "system/List.rs", "system/Binary.r", "system/DocumentReference.r", "system/Provenance.r"]


def test_digest_mismatch_not_saved():
    dental, f = make()
    entries = two(dental)
    dental.served["e1"] = S.jpeg(80, 9)          # same size, different bytes
    res = f.pull("MAN-1", dental.base, entries)
    assert res.objects[0].status == "digest-mismatch" and res.objects[0].data is None
    assert res.objects[1].status == "saved"
    assert "DIGEST_MISMATCH" in codes(res)


def test_size_mismatch_not_saved():
    dental, f = make()
    entries = two(dental)
    dental.served["e1"] = S.jpeg(120, 1)
    res = f.pull("MAN-1", dental.base, entries)
    assert res.objects[0].status == "size-mismatch" and res.objects[0].data is None
    assert "SIZE_MISMATCH" in codes(res)


def test_manifest_not_current_stops_before_objects():
    dental, f = make()
    dental.manifest_status = "retired"
    res = f.pull("MAN-1", dental.base, two(dental))
    assert res.state == "stopped" and res.stopped_because == "MANIFEST_NOT_CURRENT"
    assert all(o.status == "not-pulled" and o.data is None for o in res.objects)
    assert not [r for r in dental.requests if "Binary" in r[1]]


def test_token_refused_stops_pull():
    dental, f = make()
    dental.token_status = 400                    # e.g. invalid_grant after retraction
    res = f.pull("MAN-1", dental.base, two(dental))
    assert res.stopped_because == "TOKEN_REFUSED" and "TOKEN_REFUSED" in codes(res)
    assert not [r for r in dental.requests if "Binary" in r[1]]


def test_bad_signing_key_is_refused_by_server():
    dental, _ = make()
    f = ArexFetcher(client_id=CID, private_key=S.key("RS384", "stranger"),
                    http=dental.client, resolver=S.resolver)
    assert f.pull("MAN-1", dental.base, two(dental)).stopped_because == "TOKEN_REFUSED"


def test_no_signing_key_configured_is_a_named_stop():
    dental, _ = make()
    f = ArexFetcher(client_id=CID, private_key="", http=dental.client, resolver=S.resolver)
    res = f.pull("MAN-1", dental.base, two(dental))
    assert res.stopped_because == "TOKEN_REFUSED"
    assert "signing key" in res.findings[-1].message


def test_discovery_missing_and_origin_fallback():
    dental, f = make()
    dental.discovery_at_base = False
    res = f.pull("MAN-1", dental.base, two(dental))
    assert res.stopped_because == "TOKEN_ENDPOINT_NOT_DISCOVERED"
    dental.discovery_at_origin = True            # fallback: <origin>/.well-known/...
    res = f.pull("MAN-1", dental.base, two(dental))
    assert res.state == "complete"


def test_published_manifest_unavailable_continues():
    dental, f = make()
    dental.manifest_missing = True
    res = f.pull("MAN-1", dental.base, two(dental))
    assert res.state == "complete" and "PUBLISHED_MANIFEST_UNAVAILABLE" in codes(res)
    assert res.objects[0].status == "saved"


def test_published_manifest_differs_from_embedded():
    dental, f = make()
    entries = two(dental)
    embedded = dental.make_manifest(expires="2098-01-01T00:00:00Z")
    res = f.pull("MAN-1", dental.base, entries, embedded_manifest=embedded)
    assert "PUBLISHED_MANIFEST_DIFFERS" in codes(res) and res.state == "complete"


def test_embedded_manifest_expired_per_payload_still_pulls():
    dental, f = make()
    entries = two(dental)
    res = f.pull("MAN-1", dental.base, entries,
                 embedded_manifest=dental.make_manifest(expires="2001-01-01T00:00:00Z"))
    assert "MANIFEST_EXPIRED_PER_PAYLOAD" in codes(res) and res.state == "complete"


def test_authorization_details_type_adjusted():
    dental, f = make()
    dental.advertise_types = ["arex-other"]
    res = f.pull("MAN-1", dental.base, two(dental))
    assert "AUTHORIZATION_DETAILS_TYPE_ADJUSTED" in codes(res)
    assert json.loads(dental.token_requests[0]["authorization_details"])[0]["type"] == "arex-other"


def test_token_transport_error_retried_once_with_fresh_assertion():
    dental, f = make()
    dental.fail_first_token_post = True
    res = f.pull("MAN-1", dental.base, two(dental))
    assert res.state == "complete" and "TOKEN_REQUEST_RETRIED" in codes(res)
    assert dental._token_posts == 2 and len(dental.token_requests) == 1


def test_401_on_object_gets_one_new_token_and_retries_once():
    dental, f = make()
    dental.expire_first_token = True
    res = f.pull("MAN-1", dental.base, two(dental))
    assert [o.status for o in res.objects] == ["saved", "saved"]
    assert len(dental.token_requests) == 2


# ----------------------------------------------------------------- safety rules
def test_private_loopback_linklocal_addresses_refused_without_contact():
    dental, f = make()
    for host in ("internal.example.org", "loopback.example.org", "linklocal.example.org"):
        before = len(dental.requests)
        res = f.pull("MAN-1", f"https://{host}/arex",
                     [ContentEntry("e1", f"https://{host}/arex/Binary/e1", "image/jpeg",
                                   10, "0" * 64)])
        assert res.state == "stopped" and res.stopped_because == "UNSAFE_URL_REFUSED", host
        assert len(dental.requests) == before             # nothing was sent


def test_ip_literal_private_refused():
    dental, f = make()
    res = f.pull("MAN-1", "https://127.0.0.1/arex",
                 [ContentEntry("e1", "https://127.0.0.1/arex/Binary/e1", "image/jpeg", 1, "0" * 64)])
    assert res.stopped_because == "UNSAFE_URL_REFUSED"


def test_http_refused_unless_insecure_allowed():
    dental, f = make()
    http_base = "http://dental.example.org/arex"
    res = f.pull("MAN-1", http_base, [ContentEntry(
        "e1", f"{http_base}/Binary/e1", "image/jpeg", 1, "0" * 64)])
    assert res.stopped_because == "UNSAFE_URL_REFUSED" and not dental.requests
    # test-only switch: http + private addresses allowed
    key = S.key("RS384", "bridge-client")
    f2 = ArexFetcher(client_id=CID, private_key=key, http=dental.client,
                     resolver=S.resolver, allow_insecure=True)
    dental2, _ = make()
    entries = two(dental2)
    f3 = ArexFetcher(client_id=CID, private_key=key, http=dental2.client,
                     resolver=S.resolver, allow_insecure=True)
    base = "http://internal.example.org/arex"
    dental2.host = "http://internal.example.org"
    entries = [ContentEntry(e.id, f"{base}/Binary/{e.id}", e.content_type, e.size, e.sha256)
               for e in entries]
    res = f3.pull("MAN-1", base, entries)
    assert res.state == "complete" and res.objects[0].status == "saved"


def test_unresolvable_host_is_host_not_found():
    dental, f = make()
    base = "https://nxdomain.example.org/arex"
    res = f.pull("MAN-1", base, [ContentEntry("e1", f"{base}/Binary/e1", "image/jpeg",
                                              1, "0" * 64)])
    assert res.stopped_because == "HOST_NOT_FOUND"


def test_object_off_origin_is_refused_per_object_and_never_requested():
    dental, f = make()
    entries = two(dental)
    entries[0].url = "https://elsewhere.example.org/arex/Binary/e1"
    entries[1].url = f"{dental.base}/../other/Binary/e2".replace("/arex/../other", "/other")
    res = f.pull("MAN-1", dental.base, entries)
    assert res.state == "complete"
    assert [o.status for o in res.objects] == ["refused", "refused"]
    assert "UNSAFE_URL_REFUSED" in codes(res)
    assert not [r for r in dental.requests if "Binary" in r[1]]


def test_object_on_private_host_refused_per_object():
    dental, f = make()
    entries = two(dental)
    entries[0].url = "https://internal.example.org/arex/Binary/e1"
    res = f.pull("MAN-1", dental.base, entries)
    assert res.objects[0].status == "refused" and res.objects[1].status == "saved"


def test_token_endpoint_on_another_origin_refused():
    dental, f = make()
    dental.token_endpoint_override = "https://auth.example.org/arex/auth/token"
    res = f.pull("MAN-1", dental.base, two(dental))
    assert res.stopped_because == "UNSAFE_URL_REFUSED" and not dental.token_requests


def test_redirect_is_not_followed():
    dental, f = make()
    entries = two(dental)
    dental.redirect_object = "e1"
    res = f.pull("MAN-1", dental.base, entries)
    assert res.objects[0].status == "refused" and res.objects[0].data is None
    assert dental.evil_hits == 0                  # the Location was never requested
    assert res.objects[1].status == "saved"


# ----------------------------------------------------------------- limits and kinds
def test_object_count_limit():
    dental, f = make()
    entries = []
    for i in range(22):
        d = S.jpeg(10, i)
        dental.add(f"o{i}", d)
        entries.append(ContentEntry(f"o{i}", f"{dental.base}/Binary/o{i}", "image/jpeg",
                                    len(d), ac.sha256_hex(d)))
    res = f.pull("MAN-1", dental.base, entries)
    assert "OBJECT_LIMIT" in codes(res)
    assert sum(o.status == "saved" for o in res.objects) == 20
    assert [o.status for o in res.objects[20:]] == ["not-pulled", "not-pulled"]


def test_per_object_and_total_limits():
    dental, _ = make()
    key = S.key("RS384", "bridge-client")
    f = ArexFetcher(client_id=CID, private_key=key, http=dental.client,
                    resolver=S.resolver, max_object_bytes=100, max_total_bytes=150)
    entries = []
    for i, n in enumerate((60, 500, 60, 60)):
        d = S.jpeg(n, i)
        dental.add(f"o{i}", d)
        entries.append(ContentEntry(f"o{i}", f"{dental.base}/Binary/o{i}", "image/jpeg",
                                    len(d), ac.sha256_hex(d)))
    res = f.pull("MAN-1", dental.base, entries)
    st = [o.status for o in res.objects]
    assert st[0] == "saved" and st[1] == "not-pulled" and "OBJECT_TOO_LARGE" in codes(res)
    assert st[2] == "saved" and st[3] == "not-pulled"       # 3rd would exceed the total


def test_server_sending_more_than_declared_is_cut_off():
    dental, f = make()
    entries = two(dental)
    dental.served["e1"] = b"\xff\xd8\xff" + b"x" * 5_000_000
    res = f.pull("MAN-1", dental.base, entries)
    assert res.objects[0].status == "size-mismatch" and res.objects[0].data is None


def test_content_type_classified_by_bytes():
    dental, f = make()
    png = S.png(40)
    dental.add("p", png, "image/jpeg")                       # a lie
    dental.add("blob", b"\x00\x01\x02binary", "application/octet-stream")
    dental.add("t", b"plain note", "text/plain")
    entries = [ContentEntry(i, f"{dental.base}/Binary/{i}", ct, len(d), ac.sha256_hex(d))
               for i, (d, ct) in dental.objects.items()]
    res = f.pull("MAN-1", dental.base, entries)
    by = {o.entry_id: o for o in res.objects}
    assert by["p"].content_type == "image/png" and "CONTENT_TYPE_MISMATCH" in codes(res)
    assert by["blob"].content_type == "application/octet-stream"
    assert "ATTACHMENT_KIND_NOT_RECOGNISED" in codes(res)
    assert by["t"].content_type == "text/plain" and by["t"].status == "saved"


def test_incomplete_entries_not_pulled():
    dental, f = make()
    entries = two(dental)
    entries[0].sha256 = None
    res = f.pull("MAN-1", dental.base, entries)
    assert res.objects[0].status == "not-pulled" and "ENTRY_INCOMPLETE" in codes(res)


def test_http_error_status_reported_per_object():
    dental, f = make()
    entries = two(dental)
    del dental.objects["e1"]
    res = f.pull("MAN-1", dental.base, entries)
    assert res.objects[0].status == "http-404" and res.objects[1].status == "saved"


def test_no_entries_is_a_stop():
    dental, f = make()
    assert f.pull("MAN-1", dental.base, []).stopped_because == "NO_OBJECTS"


def test_token_and_key_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    dental, f = make()
    f.pull("MAN-1", dental.base, two(dental))
    form = dental.token_requests[0]
    toks = list(dental._tokens)
    assert toks and all(t not in caplog.text for t in toks)
    assert form["client_assertion"] not in caplog.text
    assert "PRIVATE KEY" not in caplog.text


def test_registered_via_registry_and_config(tmp_path):
    from ode_adapter import registry
    import ode_adapter.plugins  # noqa: F401
    from ode_adapter.config import Settings
    key = S.key("RS384", "bridge-client")
    p = tmp_path / "k.pem"
    p.write_bytes(key.pem())
    cfg = Settings(arex_private_key=str(p), arex_client_id="from-config")
    f = registry.create("fetcher", "arex", config=cfg, resolver=S.resolver,
                        http=S.FakeDentalArex("from-config", key.public_jwk()).client)
    assert f.client_id == "from-config"
