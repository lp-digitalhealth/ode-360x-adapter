"""Attachments case 1: embedded observationMedia in the inbound Referral Note ->
inline DocumentReference or an ARex manifest served by the bridge."""
from __future__ import annotations

import base64
import xml.etree.ElementTree as ET

import pytest

import arex_support as S
from ode_adapter import arex_common as ac, ccda_to_fhir, config, registry
from tools.stub_360x_sender import example_request  # noqa: E402
import ode_adapter.plugins  # noqa: F401
from ode_adapter.arex_server import ArexPublisher, ClientRegistry
from ode_adapter.config import Settings
from ode_adapter.engine import Adapter
from ode_adapter.request_to_fhir import transform_request
from ode_adapter.xdm import XdmDocument

BASE = "https://bridge.example.org"
ORG_UC04A = "Organization/org-barton-springs-dental"


def envelope(cda, ref="REF-IMG-1"):
    return {"direct_message_id": "<m@x>", "submission_set_id": "sub-1",
            "sender_direct_address": "med@x", "recipient_direct_address": "dent@y",
            "transaction": "PCC-55", "hl7v2": example_request(ref),
            "documents": [{"id": "d", "mime_type": "text/xml", "content": cda}]}


def adapter(cfg, publisher=None):
    return Adapter(fhir=registry.create("fhir", "generic-r4", dry_run=True),
                   codec=registry.create("codec", "json-envelope"),
                   outbound=registry.create("transport", "capture"),
                   publisher=publisher, config=cfg)


def arex_adapter(tmp_path, **cfg_kw):
    key = S.key("RS384", "ts")
    reg = ClientRegistry.from_dict(S.registry_json(
        "ohia-test-server", key.public_jwk(), "Organization/org-restorative-dental-tx",
        {"uc04a": ORG_UC04A}))
    cfg = Settings(fhir_backend="ohia-test-server", ode_use_case="uc04a",
                   bridge_public_base_url=BASE, arex_data_dir=str(tmp_path / "d"), **cfg_kw)
    pub = ArexPublisher(data_dir=cfg.arex_data_dir, public_base_url=BASE, registry=reg,
                        config=cfg)
    return adapter(cfg, pub), pub


def by_type(bundle, t):
    """Without the original note, which is attached to every referral (test_request_to_fhir.py)."""
    return [e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == t
            and config.PROFILE_ODE_DOCUMENT not in e["resource"].get("meta", {}).get("profile", [])]


def _convert(cda, **kw):
    return transform_request([XdmDocument("note", "text/xml", cda)], **kw)


def manifests(bundle):
    return [r for r in by_type(bundle, "List") if ac.is_manifest(r)]


MEDIA = [("MEDIA1", "image/jpeg", S.jpeg(300, 1), "Bitewing, right"),
         ("MEDIA2", "image/png", S.png(120), "Panoramic")]


def test_extraction_type_size_sha_caption():
    root = ET.fromstring(S.cda_with_media(MEDIA))
    got = ccda_to_fhir.extract_observation_media(root)
    assert [m.id for m in got] == ["MEDIA1", "MEDIA2"]
    assert got[0].title == "Bitewing, right" and got[0].declared_type == "image/jpeg"
    assert got[0].size == len(S.jpeg(300, 1)) and got[0].data == S.jpeg(300, 1)
    assert got[0].sha256 == ac.sha256_hex(S.jpeg(300, 1))


def test_no_media_leaves_bundle_unchanged():
    cda = S.cda_with_media([])
    notes: list[str] = []
    b = _convert(cda, referral_id="R", loss_notes=notes)
    assert not by_type(b, "DocumentReference") and not manifests(b)
    assert not any("mage" in n for n in notes)


def test_inline_mode_documentreference_with_data_linked_to_referral():
    cfg = Settings(attachment_delivery="inline")
    a = adapter(cfg)
    out = a.handle_inbound(envelope(S.cda_with_media(MEDIA)))
    b = out["bundle"]
    drs = by_type(b, "DocumentReference")
    assert len(drs) == 2 and not manifests(b)
    att = drs[0]["content"][0]["attachment"]
    assert base64.b64decode(att["data"]) == S.jpeg(300, 1)
    assert att["contentType"] == "image/jpeg" and att["size"] == len(S.jpeg(300, 1))
    sr = by_type(b, "ServiceRequest")[0]
    pat = [e["fullUrl"] for e in b["entry"] if e["resource"]["resourceType"] == "Patient"][0]
    assert drs[0]["subject"]["reference"] == pat
    sr_url = [e["fullUrl"] for e in b["entry"] if e["resource"]["resourceType"] == "ServiceRequest"][0]
    assert drs[0]["context"]["related"][0]["reference"] == sr_url
    refs = [x["reference"] for x in sr["supportingInfo"]]
    dr_urls = [e["fullUrl"] for e in b["entry"] if e["resource"]["resourceType"] == "DocumentReference"]
    assert all(u in refs for u in dr_urls)
    assert any("inline DocumentReference" in n for n in out["loss_notes"])
    ep = a.store.get("REF-IMG-1")
    assert ep.loss_count == len(out["loss_notes"]) and ep.manifest_ids == []


def test_default_transform_without_engine_is_inline():
    b = _convert(S.cda_with_media(MEDIA[:1]), referral_id="R")
    assert by_type(b, "DocumentReference")[0]["content"][0]["attachment"]["data"]


def test_inbound_ceiling_omits_with_loss_note():
    cfg = Settings(attachment_delivery="inline", attachment_inbound_max_bytes=200)
    out = adapter(cfg).handle_inbound(envelope(S.cda_with_media(MEDIA)))
    drs = by_type(out["bundle"], "DocumentReference")
    assert len(drs) == 1                                      # the 120-byte png only
    assert any("exceeds the inbound ceiling" in n and "Bitewing" in n
               for n in out["loss_notes"])


def test_declared_type_mismatch_and_undecodable_and_linked_media_notes():
    bad = S.cda_with_media([("M1", "image/jpeg", S.png(40), "liar")])
    out = adapter(Settings(attachment_delivery="inline")).handle_inbound(envelope(bad))
    dr = by_type(out["bundle"], "DocumentReference")[0]
    assert dr["content"][0]["attachment"]["contentType"] == "image/png"
    assert any("CONTENT_TYPE_MISMATCH" in n for n in out["loss_notes"])
    cda = S.cda_with_media([("M2", "image/jpeg", b"x", "bad")]).replace(
        base64.b64encode(b"x").decode(), "@@@not-base64@@@")
    notes: list[str] = []
    _convert(cda, referral_id="R", loss_notes=notes)
    assert any("invalid base64" in n for n in notes)
    linked = S.cda_with_media([("M3", "image/jpeg", b"x", "ref")]).replace(
        'representation="B64"', 'representation="TXT"')
    notes = []
    _convert(linked, referral_id="R", loss_notes=notes)
    assert any("could not be extracted" in n for n in notes)


def test_arex_mode_manifest_and_content_entries_in_bundle(tmp_path):
    a, pub = arex_adapter(tmp_path)
    out = a.handle_inbound(envelope(S.cda_with_media(MEDIA)))
    b = out["bundle"]
    mans = manifests(b)
    assert len(mans) == 1 and ac.is_manifest(mans[0]) and mans[0]["status"] == "current"
    facts = ac.ManifestFacts.of(mans[0])
    assert facts.requesting_org == ORG_UC04A            # org the receiver plays for uc04a
    assert facts.business_identifier == "urn:ohia:referral-id|REF-IMG-1"
    assert ac.parse_instant(facts.expires).timestamp() > ac.utcnow().timestamp()
    drs = by_type(b, "DocumentReference")
    assert len(drs) == 2 and all(ac.is_content_entry(d) for d in drs)
    for d in drs:
        att = d["content"][0]["attachment"]
        assert att["url"].startswith(f"{BASE}/arex/Binary/") and "data" not in att
        assert len(ac.read_digest(att)) == 64 and att["size"] > 0
    assert drs[0]["content"][0]["attachment"]["size"] == len(S.jpeg(300, 1))
    assert ac.read_digest(drs[0]["content"][0]["attachment"]) == ac.sha256_hex(S.jpeg(300, 1))
    # PUT with deterministic ids so the receiver sees exactly what the bridge serves
    reqs = {e["resource"]["id"]: e["request"] for e in b["entry"]
            if e["resource"].get("id")
            and e["resource"]["resourceType"] in ("List", "DocumentReference")}
    assert len(reqs) == 3
    assert all(r["method"] == "PUT" for r in reqs.values())
    assert reqs[mans[0]["id"]]["url"] == f"List/{mans[0]['id']}"
    # linked to the ServiceRequest, Task and patient
    sr = by_type(b, "ServiceRequest")[0]
    task = by_type(b, "Task")[0]
    assert {"reference": f"List/{mans[0]['id']}"} in sr["supportingInfo"]
    assert {"reference": f"List/{mans[0]['id']}"} in [i["valueReference"] for i in task["input"]]
    pat = [e["fullUrl"] for e in b["entry"] if e["resource"]["resourceType"] == "Patient"][0]
    sr_url = [e["fullUrl"] for e in b["entry"] if e["resource"]["resourceType"] == "ServiceRequest"][0]
    assert mans[0]["subject"]["reference"] == pat
    assert all(d["subject"]["reference"] == pat
               and d["context"]["related"][0]["reference"] == sr_url for d in drs)
    # the manifest is recorded on the episode; bytes are served by the bridge's publisher
    ep = a.store.get("REF-IMG-1")
    assert ep.manifest_ids == [mans[0]["id"]] == out["manifest_ids"]
    rec = pub.load(mans[0]["id"])
    assert rec["clientId"] == "ohia-test-server" and rec["organization"] == ORG_UC04A
    assert any("published to the receiver as an ARex manifest entry" in n
               for n in out["loss_notes"])


def test_arex_mode_without_registered_receiver_reports_not_delivered(tmp_path):
    cfg = Settings(fhir_backend="ohia-test-server", bridge_public_base_url=BASE,
                   arex_data_dir=str(tmp_path / "d"))
    pub = ArexPublisher(data_dir=cfg.arex_data_dir, public_base_url=BASE,
                        registry=ClientRegistry(), config=cfg)
    out = adapter(cfg, pub).handle_inbound(envelope(S.cda_with_media(MEDIA)))
    assert not manifests(out["bundle"])
    assert any("not registered" in n and "not delivered" in n for n in out["loss_notes"])


def test_arex_mode_without_publisher_reports_not_delivered():
    cfg = Settings(attachment_delivery="arex")
    out = adapter(cfg).handle_inbound(envelope(S.cda_with_media(MEDIA)))
    assert any("no ARex content publisher" in n for n in out["loss_notes"])
    assert not by_type(out["bundle"], "DocumentReference")


def test_arex_ceiling_applies_too(tmp_path):
    a, _ = arex_adapter(tmp_path, attachment_inbound_max_bytes=200)
    out = a.handle_inbound(envelope(S.cda_with_media(MEDIA)))
    assert len(by_type(out["bundle"], "DocumentReference")) == 1
    assert any("exceeds the inbound ceiling" in n for n in out["loss_notes"])
