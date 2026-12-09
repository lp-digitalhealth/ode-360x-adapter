"""Minimal JWS (RS384 / ES384) for ARex client assertions. Needs the optional
`cryptography` package (extra `arex`); imported lazily so the core stays
zero-dependency. Only RS384 (RSA >= 2048) and ES384 (P-384) are supported, by design.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any

from .arex_common import ArexDependencyError

ALLOWED_ALGS = ("RS384", "ES384")


def _crypto():
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
        from cryptography.hazmat.primitives.asymmetric.utils import (
            decode_dss_signature, encode_dss_signature)
        from cryptography.exceptions import InvalidSignature
    except ImportError as exc:      # pragma: no cover - exercised only without extra
        raise ArexDependencyError(
            "ARex signing needs the optional 'cryptography' package: "
            "pip install 'ode-360x-adapter[arex]'") from exc
    return {"hashes": hashes, "serialization": serialization, "ec": ec,
            "padding": padding, "rsa": rsa, "dss_dec": decode_dss_signature,
            "dss_enc": encode_dss_signature, "InvalidSignature": InvalidSignature}


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_dec(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _int_b64u(n: int, length: int | None = None) -> str:
    length = length or max(1, (n.bit_length() + 7) // 8)
    return b64u(n.to_bytes(length, "big"))


class JwtInvalid(Exception):
    """A JWT failed to parse or verify (callers must not say why)."""


class SigningKey:
    """The bridge's private key. Never logged: repr and str show only the kid."""

    def __init__(self, private_key: Any, kid: str | None = None):
        c = _crypto()
        self._key = private_key
        if isinstance(private_key, c["rsa"].RSAPrivateKey):
            if private_key.key_size < 2048:
                raise ValueError("RSA keys must be at least 2048 bits")
            self.alg = "RS384"
        elif isinstance(private_key, c["ec"].EllipticCurvePrivateKey):
            if private_key.curve.name != "secp384r1":
                raise ValueError("EC keys must be P-384 for ES384")
            self.alg = "ES384"
        else:
            raise ValueError("unsupported key type (need RSA or EC P-384)")
        self.kid = kid or self._thumbprint()

    def __repr__(self) -> str:
        return f"SigningKey(alg={self.alg}, kid={self.kid})"

    __str__ = __repr__

    @classmethod
    def load(cls, value: str, kid: str | None = None) -> "SigningKey":
        """`value` is a path to a PEM file or the PEM text itself."""
        c = _crypto()
        text = value.strip()
        if "-----BEGIN" in text:
            pem = text.encode("utf-8")
        else:
            if not os.path.isfile(text):
                raise ValueError("arex_private_key is neither a PEM nor an existing file")
            with open(text, "rb") as fh:
                pem = fh.read()
        key = c["serialization"].load_pem_private_key(pem, password=None)
        return cls(key, kid)

    @classmethod
    def generate(cls, alg: str = "RS384", kid: str | None = None) -> "SigningKey":
        c = _crypto()
        if alg == "RS384":
            return cls(c["rsa"].generate_private_key(65537, 2048), kid)
        if alg == "ES384":
            return cls(c["ec"].generate_private_key(c["ec"].SECP384R1()), kid)
        raise ValueError("alg must be RS384 or ES384")

    def pem(self) -> bytes:
        """The private key PEM (for tests that write a key file). Handle with care."""
        s = _crypto()["serialization"]
        return self._key.private_bytes(
            s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption())

    def public_jwk(self) -> dict:
        return public_jwk_of(self._key.public_key(), self.alg, self.kid)

    def _thumbprint(self) -> str:
        jwk = public_jwk_of(self._key.public_key(), self.alg, None)
        keys = ("e", "kty", "n") if jwk["kty"] == "RSA" else ("crv", "kty", "x", "y")
        canon = json.dumps({k: jwk[k] for k in keys}, separators=(",", ":"),
                           sort_keys=True)
        return b64u(hashlib.sha256(canon.encode()).digest())[:16]

    def sign_jwt(self, claims: dict) -> str:
        c = _crypto()
        header = {"alg": self.alg, "typ": "JWT", "kid": self.kid}
        signing_input = (b64u(json.dumps(header, separators=(",", ":")).encode())
                         + "." + b64u(json.dumps(claims, separators=(",", ":")).encode()))
        h = c["hashes"].SHA384()
        if self.alg == "RS384":
            sig = self._key.sign(signing_input.encode(), c["padding"].PKCS1v15(), h)
        else:
            r, s = c["dss_dec"](self._key.sign(signing_input.encode(), c["ec"].ECDSA(h)))
            sig = r.to_bytes(48, "big") + s.to_bytes(48, "big")
        return signing_input + "." + b64u(sig)


def public_jwk_of(public_key: Any, alg: str, kid: str | None) -> dict:
    c = _crypto()
    if isinstance(public_key, c["rsa"].RSAPublicKey):
        nums = public_key.public_numbers()
        jwk = {"kty": "RSA", "n": _int_b64u(nums.n), "e": _int_b64u(nums.e)}
    else:
        nums = public_key.public_numbers()
        jwk = {"kty": "EC", "crv": "P-384", "x": _int_b64u(nums.x, 48),
               "y": _int_b64u(nums.y, 48)}
    jwk.update({"alg": alg, "use": "sig"})
    if kid:
        jwk["kid"] = kid
    return jwk


def public_key_from_jwk(jwk: dict, alg: str):
    """The public key for a JWK usable with `alg`, or None (wrong type, weak key)."""
    c = _crypto()
    try:
        if alg == "RS384" and jwk.get("kty") == "RSA":
            n = int.from_bytes(b64u_dec(jwk["n"]), "big")
            e = int.from_bytes(b64u_dec(jwk["e"]), "big")
            if n.bit_length() < 2048:
                return None
            return c["rsa"].RSAPublicNumbers(e, n).public_key()
        if alg == "ES384" and jwk.get("kty") == "EC" and jwk.get("crv") == "P-384":
            x = int.from_bytes(b64u_dec(jwk["x"]), "big")
            y = int.from_bytes(b64u_dec(jwk["y"]), "big")
            return c["ec"].EllipticCurvePublicNumbers(x, y, c["ec"].SECP384R1()).public_key()
    except (KeyError, ValueError, TypeError):
        return None
    return None


def parse_unverified(token: str) -> tuple[dict, dict, bytes, str]:
    """(header, claims, signature, signing_input). Raises JwtInvalid."""
    try:
        h, p, s = token.split(".")
        header = json.loads(b64u_dec(h))
        claims = json.loads(b64u_dec(p))
        sig = b64u_dec(s)
    except Exception:
        raise JwtInvalid("malformed")
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise JwtInvalid("malformed")
    return header, claims, sig, f"{h}.{p}"


def verify_signature(header: dict, signature: bytes, signing_input: str,
                     jwks_keys: list[dict]) -> bool:
    """True if some key in `jwks_keys` (matching `kid` when the header has one)
    verifies the signature under the header's RS384/ES384."""
    c = _crypto()
    alg = header.get("alg")
    if alg not in ALLOWED_ALGS:
        return False
    kid = header.get("kid")
    h = c["hashes"].SHA384()
    for jwk in jwks_keys:
        if kid is not None and jwk.get("kid") != kid:
            continue
        pub = public_key_from_jwk(jwk, alg)
        if pub is None:
            continue
        try:
            if alg == "RS384":
                pub.verify(signature, signing_input.encode(), c["padding"].PKCS1v15(), h)
            else:
                if len(signature) != 96:
                    continue
                r = int.from_bytes(signature[:48], "big")
                s = int.from_bytes(signature[48:], "big")
                pub.verify(c["dss_enc"](r, s), signing_input.encode(), c["ec"].ECDSA(h))
            return True
        except c["InvalidSignature"]:
            continue
    return False
