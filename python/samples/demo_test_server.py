"""Demo: the bridge delivers a 360X referral WITH images to the OHIA test server.

    python samples/demo_test_server.py              # in-process stand-in (no network)
    python samples/demo_test_server.py --live       # the real OHIA test server

What happens (spec/contract/ohia-test-server.md, spec/mapping/attachments.md):

  1. An inbound 360X PCC-55 Referral Note CDA carries two images as base64
     `observationMedia`.
  2. The bridge extracts them (type, size, SHA-256) and publishes them under an ARex
     manifest on ITS OWN content server (/arex/...), then POSTs the referral
     transaction Bundle (manifest + content entries inside) to the test server's
     `POST /ode/receive/{use_case}` with the shared bearer token.
  3. The test server answers at once with a receipt id (X-Receipt-Id), then calls BACK
     to the bridge as an ARex client (signed assertion -> token -> manifest -> objects).
  4. The demo reads the receipt: state, findings, per-object status; findings become
     loss notes.

Stand-in mode needs the dev extras (`pip install -e ".[server,arex]"`) because the
stand-in test server is a small FastAPI app (tests/arex_support.py) and the callback
is signed with a key generated on the fly. Nothing is written outside a temp dir.

LIVE MODE (needs a reachable test server AND a bridge the server can reach):

    export ODE_ADAPTER_ODE_BASE_URL="https://<server-host>"        # server ROOT, no /fhir
    export ODE_ADAPTER_ODE_BEARER_TOKEN="<your-token>"             # never printed
    export ODE_ADAPTER_BRIDGE_PUBLIC_BASE_URL="https://<bridge-host>"   # public https
    export ODE_ADAPTER_AREX_PRIVATE_KEY=...    # optional here (only needed to pull)
    python samples/demo_test_server.py --live --use-case uc04a --port 8000

The demo starts the bridge's ARex content server on --port (put a TLS-terminating
reverse proxy or tunnel in front so `<bridge-host>` reaches it), registers the test
server as an ARex client from its public identity (GET /ode/identity + /arex/jwks.json),
sends the referral and polls the receipt. NOT VERIFIED against a live server by the
authors: no live server was available when this was written.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import struct
import sys
import tempfile
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from ode_adapter import registry                               # noqa: E402
from tools.stub_360x_sender import example_request             # noqa: E402
import ode_adapter.plugins                                      # noqa: E402,F401
from ode_adapter.arex_server import (ArexPublisher, ClientEntry,  # noqa: E402
                                     ClientRegistry)
from ode_adapter.config import Settings                         # noqa: E402
from ode_adapter.engine import Adapter                          # noqa: E402
from ode_adapter.plugins.fhir.ohia_test_server import OhiaTestServerBackend  # noqa: E402

REFERRAL_PREFIX = "BRIDGE-DEMO"


# --------------------------------------------------------------------------- #
def tiny_png(shade: int, size: int = 24) -> bytes:
    """A real, valid grayscale PNG (stdlib only) standing in for a clinical image."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes((shade + x * 3 + y) % 256 for x in range(size))
                    for y in range(size))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def referral_cda(images: list[tuple[str, bytes, str]]) -> str:
    """The sample Referral Note with `images` (id, bytes, caption) as observationMedia."""
    with open(os.path.join(HERE, "referral_request.xml"), encoding="utf-8") as fh:
        cda = fh.read()
    narrative = "".join(f'<renderMultiMedia referencedObject="{i}"><caption>{c}</caption>'
                        "</renderMultiMedia>" for i, _d, c in images)
    entries = "".join(
        f'<entry><observationMedia classCode="OBS" moodCode="EVN" ID="{i}">'
        '<templateId root="2.16.840.1.113883.10.20.6.2.1"/>'
        '<value xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="ED" '
        f'mediaType="image/png" representation="B64">{base64.b64encode(d).decode()}'
        "</value></observationMedia></entry>" for i, d, _c in images)
    section = ('<component><section><code code="55113-5" codeSystem="2.16.840.1.113883.6.1" '
               f'displayName="Key images"/><title>Images</title><text>{narrative}</text>'
               f"{entries}</section></component>")
    return cda.replace("</structuredBody>", section + "</structuredBody>")


def envelope(referral_id: str, images) -> dict:
    return {"direct_message_id": f"<{referral_id}@demo>", "submission_set_id": referral_id,
            "sender_direct_address": "referrals@oncology.direct.example.org",
            "recipient_direct_address": "intake@dentalgroup.direct.example.org",
            "transaction": "PCC-55",
            "hl7v2": example_request(referral_id),
            "documents": [{"id": "doc-1", "mime_type": "text/xml",
                           "content": referral_cda(images)}]}


def report(adapter: Adapter, referral_id: str, out: dict, receipt: dict | None) -> dict:
    ep = adapter.store.get(referral_id)
    print(f"\nreferral id        : {referral_id}")
    print(f"receipt id         : {ep.receipt_id}")
    print(f"manifest(s)        : {ep.manifest_ids}")
    if receipt:
        print(f"receipt state      : {receipt.get('state')}  accepted={receipt.get('accepted')}"
              f"  stoppedBecause={receipt.get('stoppedBecause')}")
        for o in receipt.get("objects", []):
            print(f"  object {o.get('entryId') or o.get('id')}: {o.get('status')}")
        for f in receipt.get("findings", []):
            print(f"  finding {f.get('code')}: {f.get('message')}")
    print("loss notes:")
    for n in out["loss_notes"] + (receipt or {}).get("loss_notes", []):
        print(f"  - {n}")
    return {"referral_id": referral_id, "episode": ep, "receipt": receipt, "out": out}


# --------------------------------------------------------------------------- #
def run_standin(quiet: bool = False) -> dict:
    """Everything in-process: a stand-in test server that calls back to the bridge."""
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import arex_support as S                                  # stand-ins (tests/)
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    from ode_adapter.arex_server import build_router

    base = "https://bridge.example.org"
    ts_key = S.key("RS384", "demo-server")
    clients = ClientRegistry.from_dict(S.registry_json(
        "ohia-test-server", ts_key.public_jwk(), "Organization/org-restorative-dental-tx",
        {"uc04a": "Organization/org-barton-springs-dental"}))
    tmp = tempfile.mkdtemp(prefix="ode-adapter-demo-")
    cfg = Settings(fhir_backend="ohia-test-server", ode_use_case="uc04a", dry_run=False,
                   ode_native_bearer_token=S.TOKEN, bridge_public_base_url=base,
                   arex_data_dir=tmp)
    pub = ArexPublisher(data_dir=tmp, public_base_url=base, registry=clients, config=cfg)
    app = FastAPI()
    app.include_router(build_router(pub), prefix="/arex")
    server = S.FakeTestServer(TestClient(app, base_url=base), ts_key)
    backend = OhiaTestServerBackend(base_url="https://server.example.org", dry_run=False,
                                    token=S.TOKEN, http=server.client, delivery="receive",
                                    use_case="uc04a")
    adapter = Adapter(fhir=backend, codec=registry.create("codec", "json-envelope"),
                      outbound=registry.create("transport", "capture"), publisher=pub,
                      config=cfg)
    rid = f"{REFERRAL_PREFIX}-{int(time.time())}"
    images = [("MEDIA1", tiny_png(10), "Intraoral photo 1"),
              ("MEDIA2", tiny_png(90), "Intraoral photo 2")]
    out = adapter.handle_inbound(envelope(rid, images))
    receipt = adapter.refresh_receipt(rid)          # first read triggers the stand-in callback
    result = report(adapter, rid, out, receipt) if not quiet else {
        "referral_id": rid, "episode": adapter.store.get(rid), "receipt": receipt, "out": out}
    result["server"] = server
    result["images"] = images
    return result


def run_live(args: argparse.Namespace) -> dict:
    cfg = Settings(fhir_backend="ohia-test-server", dry_run=False,
                   ode_use_case=args.use_case)
    for need, val in (("ODE_ADAPTER_ODE_BASE_URL", cfg.ode_native_base_url
                       if "localhost" not in cfg.ode_native_base_url else ""),
                      ("ODE_ADAPTER_ODE_BEARER_TOKEN", cfg.ode_native_bearer_token),
                      ("ODE_ADAPTER_BRIDGE_PUBLIC_BASE_URL", cfg.bridge_public_base_url)):
        if not val:
            sys.exit(f"--live needs {need} (see the module docstring)")
    import httpx
    root = cfg.ode_native_base_url.rstrip("/").removesuffix("/fhir")
    headers = {"Authorization": f"Bearer {cfg.ode_native_bearer_token}"}
    with httpx.Client(timeout=30, follow_redirects=False) as c:
        ident = c.get(f"{root}/ode/identity", headers=headers)
        ident.raise_for_status()
        ident = ident.json()
        jwks = c.get(ident.get("jwks_uri") or f"{root}/arex/jwks.json")
        jwks.raise_for_status()
    clients = ClientRegistry([ClientEntry(
        ident["client_id"], ident.get("requesting_organization"), {}, jwks.json())])
    cfg.arex_receiver_client_id = ident["client_id"]
    tmp = cfg.arex_data_dir
    pub = ArexPublisher(data_dir=tmp, public_base_url=cfg.bridge_public_base_url,
                        registry=clients, config=cfg)
    from fastapi import FastAPI
    import uvicorn
    from ode_adapter.arex_server import build_router
    app = FastAPI()
    app.include_router(build_router(pub), prefix="/arex")
    import threading
    srv = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=args.port,
                                        log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    time.sleep(1.0)
    backend = registry.create("fhir", "ohia-test-server", base_url=root, dry_run=False)
    adapter = Adapter(fhir=backend, codec=registry.create("codec", "json-envelope"),
                      outbound=registry.create("transport", "capture"), publisher=pub,
                      config=cfg)
    rid = f"{REFERRAL_PREFIX}-{int(time.time())}"      # unique: the server's store is shared
    images = [("MEDIA1", tiny_png(10), "Intraoral photo 1"),
              ("MEDIA2", tiny_png(90), "Intraoral photo 2")]
    out = adapter.handle_inbound(envelope(rid, images))
    receipt = None
    for _ in range(args.poll):
        receipt = adapter.refresh_receipt(rid)
        if receipt and receipt.get("state") != "pending":
            break
        time.sleep(2)
    return report(adapter, rid, out, receipt)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--live", action="store_true",
                    help="use the real OHIA test server (configured by ODE_ADAPTER_* env)")
    ap.add_argument("--use-case", default="uc04a", choices=("uc03", "uc04a", "uc07"))
    ap.add_argument("--port", type=int, default=8000,
                    help="live: port for the bridge's ARex content server")
    ap.add_argument("--poll", type=int, default=30,
                    help="live: receipt polls, 2 s apart")
    args = ap.parse_args(argv)
    res = run_live(args) if args.live else run_standin()
    state = (res["receipt"] or {}).get("state")
    return 0 if state in ("complete", "dry-run") else 1


if __name__ == "__main__":
    sys.exit(main())
