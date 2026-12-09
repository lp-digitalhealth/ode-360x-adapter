"""JWS helpers: RS384 / ES384 only, cross-checked against PyJWT."""
from __future__ import annotations

import json
import sys

import pytest

import arex_support as S
from ode_adapter import arex_common as ac, arex_jwt
from ode_adapter.arex_jwt import SigningKey


@pytest.mark.parametrize("alg", ["RS384", "ES384"])
def test_roundtrip_and_header(alg):
    k = S.key(alg)
    tok = k.sign_jwt({"iss": "c", "sub": "c"})
    header, claims, sig, signing_input = arex_jwt.parse_unverified(tok)
    assert header["alg"] == alg and header["kid"] == k.kid and claims["iss"] == "c"
    assert arex_jwt.verify_signature(header, sig, signing_input, [k.public_jwk()])


@pytest.mark.parametrize("alg", ["RS384", "ES384"])
def test_pyjwt_verifies_our_signature_and_we_verify_pyjwt(alg):
    jwt = pytest.importorskip("jwt")
    k = S.key(alg)
    tok = k.sign_jwt({"iss": "c", "aud": "x"})
    pub = jwt.PyJWK(k.public_jwk()).key
    assert jwt.decode(tok, pub, algorithms=[alg], audience="x")["iss"] == "c"
    from cryptography.hazmat.primitives import serialization
    pem = k.pem()
    other = jwt.encode({"iss": "c"}, serialization.load_pem_private_key(pem, None),
                       algorithm=alg, headers={"kid": k.kid})
    h, _c, sig, si = arex_jwt.parse_unverified(other)
    assert arex_jwt.verify_signature(h, sig, si, [k.public_jwk()])


def test_tampered_payload_and_wrong_key_fail():
    k, other = S.key("RS384"), S.key("RS384", "other")
    tok = k.sign_jwt({"iss": "c"})
    h, p, s = tok.split(".")
    forged = ".".join([h, arex_jwt.b64u(json.dumps({"iss": "evil"}).encode()), s])
    hh, _c, sig, si = arex_jwt.parse_unverified(forged)
    assert not arex_jwt.verify_signature(hh, sig, si, [k.public_jwk()])
    hh, _c, sig, si = arex_jwt.parse_unverified(tok)
    assert not arex_jwt.verify_signature(hh, sig, si, [other.public_jwk()])


def test_alg_none_and_hs256_never_verify():
    k = S.key("RS384")
    for alg in ("none", "HS256", "RS256"):
        header = {"alg": alg}
        assert not arex_jwt.verify_signature(header, b"x", "a.b", [k.public_jwk()])


def test_weak_rsa_key_refused():
    from cryptography.hazmat.primitives.asymmetric import rsa
    with pytest.raises(ValueError):
        SigningKey(rsa.generate_private_key(65537, 1024))


def test_ec_wrong_curve_refused():
    from cryptography.hazmat.primitives.asymmetric import ec
    with pytest.raises(ValueError):
        SigningKey(ec.generate_private_key(ec.SECP256R1()))


def test_private_key_never_in_repr_or_public_jwk():
    k = S.key("RS384")
    assert "PRIVATE" not in repr(k) and "PRIVATE" not in str(k)
    jwk = k.public_jwk()
    assert "d" not in jwk and "p" not in jwk and "q" not in jwk


def test_load_from_path_and_pem(tmp_path):
    k = S.key("ES384")
    path = tmp_path / "k.pem"
    path.write_bytes(k.pem())
    assert SigningKey.load(str(path)).alg == "ES384"
    assert SigningKey.load(k.pem().decode(), kid="z").kid == "z"
    with pytest.raises(ValueError):
        SigningKey.load(str(tmp_path / "missing.pem"))


def test_missing_cryptography_gives_clear_message(monkeypatch):
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives", None)
    with pytest.raises(ac.ArexDependencyError, match="ode-360x-adapter\\[arex\\]"):
        arex_jwt._crypto()
