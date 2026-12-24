"""End to end with in-process stand-ins (no network):

  360X sender --PCC-55 (CDA + observationMedia)--> bridge --POST /ode/receive/uc04a-->
  FakeTestServer --ARex callback (private_key_jwt, token, List, Binary)--> bridge's
  content server;  FakeTestServer receipt --> bridge inbox / loss notes.
  And the outbound leg: a FakeDentalArex the bridge pulls from for PCC-57.
"""
from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import arex_support as S
from ode_adapter import arex_common as ac, registry
from tools.stub_360x_sender import example_request  # noqa: E402
import ode_adapter.plugins  # noqa: F401
from ode_adapter.arex_client import ArexFetcher
from ode_adapter.arex_server import ArexPublisher, ClientRegistry, build_router
from ode_adapter.capability_links import CapabilityLinks
from ode_adapter.config import Settings
from ode_adapter.engine import Adapter
from ode_adapter.plugins.fhir.ohia_test_server import OhiaTestServerBackend

pytest.importorskip("jwt")
BASE = "https://bridge.example.org"
ORG_UC04A = "Organization/org-barton-springs-dental"
MEDIA = [("M1", "image/jpeg", S.jpeg(400, 1), "Intraoral photo 1"),
         ("M2", "image/png", S.png(300), "Intraoral photo 2")]


class World:
    def __init__(self, tmp_path):
        ts_key = S.key("RS384", "ts")
        reg = ClientRegistry.from_dict(S.registry_json(
            "ohia-test-server", ts_key.public_jwk(),
            "Organization/org-restorative-dental-tx", {"uc04a": ORG_UC04A}))
        self.cfg = Settings(
            fhir_backend="ohia-test-server", ode_use_case="uc04a", ode_delivery="receive",
            dry_run=False, ode_native_bearer_token=S.TOKEN, bridge_public_base_url=BASE,
            arex_data_dir=str(tmp_path / "arex"), attachment_embed_max_bytes=1000)
        self.pub = ArexPublisher(data_dir=self.cfg.arex_data_dir, public_base_url=BASE,
                                 registry=reg, config=self.cfg)
        bridge_app = FastAPI()
        bridge_app.include_router(build_router(self.pub), prefix="/arex")
        self.bridge_http = TestClient(bridge_app, base_url=BASE)
        self.server = S.FakeTestServer(self.bridge_http, ts_key)
        backend = OhiaTestServerBackend(
            base_url="https://server.example.org", dry_run=False, token=S.TOKEN,
            http=self.server.client, delivery="receive", use_case="uc04a")
        # the dental system the bridge pulls from (outbound)
        bkey = S.key("RS384", "bridge-client")
        self.dental = S.FakeDentalArex("bridge-client", bkey.public_jwk())
        self.dental.add("small", S.jpeg(200, 3))
        self.dental.add("big", S.png(3000))
        fetcher = ArexFetcher(client_id="bridge-client", private_key=bkey,
                              http=self.dental.client, resolver=S.resolver)
        self.adapter = Adapter(
            fhir=backend, codec=registry.create("codec", "json-envelope"),
            outbound=registry.create("transport", "capture"), fetcher=fetcher,
            publisher=self.pub, links=CapabilityLinks("k", BASE, 7), config=self.cfg)

    def send_inbound(self, ref="REF-E2E", media=MEDIA):
        return self.adapter.handle_inbound({
            "direct_message_id": "<m@x>", "submission_set_id": "sub-1",
            "sender_direct_address": "med@x", "recipient_direct_address": "dent@y",
            "transaction": "PCC-55", "hl7v2": example_request(ref),
            "documents": [{"id": "d", "mime_type": "text/xml",
                           "content": S.cda_with_media(media)}]})


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_inbound_images_reach_the_test_server_through_arex(world, caplog):
    caplog.set_level(logging.DEBUG)
    w = world
    out = w.send_inbound()
    # 1. delivered to /ode/receive/uc04a with the bearer token; receipt id captured
    post = [c for c in w.server.calls if c["method"] == "POST"][0]
    assert post["path"] == "/ode/receive/uc04a" and post["auth"] == f"Bearer {S.TOKEN}"
    ep = w.adapter.store.get("REF-E2E")
    assert out["receipt"]["id"] == ep.receipt_id and ep.receipt["state"] == "submitted"
    stored = w.server.receipts[ep.receipt_id]["bundle"]
    assert [r for r in (e["resource"] for e in stored["entry"]) if ac.is_manifest(r)]
    # 2. the server (an ARex client) pulls from the bridge when the receipt is read
    receipt = w.adapter.refresh_receipt("REF-E2E")
    assert receipt["state"] == "complete" and receipt["accepted"] is True
    assert [o["status"] for o in receipt["objects"]] == ["saved", "saved"]
    assert sorted(w.server.pulled.values(), key=len) == sorted(
        [S.jpeg(400, 1), S.png(300)], key=len)             # byte-exact, digest-verified
    assert receipt["manifestId"] == ep.manifest_ids[0]
    # 3. the receipt findings surface as loss notes on the episode
    assert any("ARex receipt finding SIGNATURE_NOT_VERIFIED" in n for n in ep.loss_notes)
    assert any("published to the receiver as an ARex manifest entry" in n
               for n in ep.loss_notes)
    # 4. the bridge audit-logged each retrieval; nothing secret in logs or state
    kinds = [(a["kind"], a["status"]) for a in w.pub.access_log]
    assert ("token", 200) in kinds and ("manifest", 200) in kinds and ("object", 200) in kinds
    blob = caplog.text + json.dumps(w.adapter.store.all(), default=str) + json.dumps(
        w.pub.access_log)
    assert S.TOKEN not in blob and "PRIVATE KEY" not in blob


def test_retracted_manifest_stops_the_receivers_pull_and_is_reported(world):
    w = world
    w.send_inbound()
    ep = w.adapter.store.get("REF-E2E")
    w.pub.retract(ep.manifest_ids[0])
    receipt = w.adapter.refresh_receipt("REF-E2E")
    assert receipt["state"] == "complete" and receipt["stoppedBecause"] == "TOKEN_REFUSED"
    assert not w.server.pulled
    assert any("TOKEN_REFUSED" in n for n in ep.loss_notes)
    assert any(a["status"] == 400 for a in w.pub.access_log if a["kind"] == "token")


def test_inbox_endpoint_exposes_receipt_state_and_loss_notes(world, monkeypatch):
    import ode_adapter.app as appmod
    monkeypatch.setattr(appmod, "adapter", world.adapter)
    http = TestClient(appmod.app)
    world.send_inbound()
    inbox = http.get("/episodes/REF-E2E/inbox").json()
    assert inbox["source"] == "fhir-server"            # find_by_referral hit the (fake) server
    assert {r["resourceType"] for r in inbox["resources"]} >= {"Task", "ServiceRequest"}
    assert inbox["receipt"]["state"] == "complete"
    assert [o["status"] for o in inbox["receipt"]["objects"]] == ["saved", "saved"]
    assert inbox["manifest_ids"] and inbox["loss_notes"]
    assert any("SIGNATURE_NOT_VERIFIED" in n for n in inbox["loss_notes"])
    assert S.TOKEN not in json.dumps(inbox)
    eps = http.get("/episodes").json()["episodes"]
    assert eps[0]["receipt_id"] == inbox["receipt"]["id"]


def test_inbox_survives_a_receipt_read_failure(world, monkeypatch):
    import ode_adapter.app as appmod
    monkeypatch.setattr(appmod, "adapter", world.adapter)
    http = TestClient(appmod.app)
    world.send_inbound()
    world.server.calls.clear()
    world.adapter.fhir._token = "rotated-token"        # server now answers 401
    r = http.get("/episodes/REF-E2E/inbox")
    assert r.status_code == 502
    assert "rotated-token" not in r.text and S.TOKEN not in r.text


def test_backend_failure_maps_to_502_without_the_token(world, monkeypatch):
    import ode_adapter.app as appmod
    monkeypatch.setattr(appmod, "adapter", world.adapter)
    monkeypatch.setattr(appmod.settings, "inbound_token", "a-test-token")
    http = TestClient(appmod.app, raise_server_exceptions=False, headers={"Authorization": "Bearer a-test-token"})
    world.server.fail_with["receive"] = (502, {"error": "HAPI refused it"})
    r = http.post("/360x/inbound", json={
        "direct_message_id": "<m@x>", "submission_set_id": "s",
        "sender_direct_address": "a@x", "recipient_direct_address": "b@y",
        "transaction": "PCC-55", "hl7v2": example_request("R502"),
        "documents": [{"id": "d", "mime_type": "text/xml",
                       "content": S.cda_with_media([])}]})
    assert r.status_code == 502 and S.TOKEN not in r.text
    world.server.fail_with["receive"] = (422, {"error": "not a transaction Bundle"})
    r = http.post("/360x/inbound", json={
        "direct_message_id": "<m@x>", "submission_set_id": "s",
        "sender_direct_address": "a@x", "recipient_direct_address": "b@y",
        "transaction": "PCC-55", "hl7v2": example_request("R422"),
        "documents": [{"id": "d", "mime_type": "text/xml",
                       "content": S.cda_with_media([])}]})
    assert r.status_code == 422


def test_full_loop_inbound_then_outbound_with_embed_and_link(world):
    w = world
    w.send_inbound()
    w.adapter.refresh_receipt("REF-E2E")
    d = w.dental
    task = {"resourceType": "Task", "id": "t1", "status": "completed",
            "identifier": [{"system": "urn:ohia:referral-id", "value": "REF-E2E"}]}
    out = w.adapter.handle_task_event(task, result_resources=[
        {"resourceType": "ClinicalImpression", "summary": "Done"}, d.make_manifest(),
        d.entry("small", "Final bitewing"), d.entry("big", "CBCT")])
    root = ET.fromstring(out["packaged"]["documents"][0]["content"])
    vals = [v for v in root.iter("{urn:hl7-org:v3}value") if v.get("representation") == "B64"]
    assert len(vals) == 1
    hrefs = [a.get("href") for a in root.iter("{urn:hl7-org:v3}linkHtml")]
    assert len(hrefs) == 1 and hrefs[0].startswith(f"{BASE}/attachments/")
    ep = w.adapter.store.get("REF-E2E")
    assert any("available at" in n for n in ep.loss_notes)
    assert any("carried as embedded CDA narrative" in n for n in ep.loss_notes)
