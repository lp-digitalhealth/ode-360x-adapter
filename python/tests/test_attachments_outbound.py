"""Attachments cases 2 and 3 (outbound): pull via ARex + embed, or a capability link
the bridge serves by pulling at click time."""
from __future__ import annotations

import base64
import re
import time
import xml.etree.ElementTree as ET

import pytest
from starlette.testclient import TestClient

import arex_support as S
from ode_adapter import arex_common as ac, registry
import ode_adapter.plugins  # noqa: F401
from ode_adapter.arex_client import ArexFetcher
from ode_adapter.capability_links import CapabilityLinks
from ode_adapter.config import Settings
from ode_adapter.engine import Adapter
from ode_adapter.ports import ContentEntry
from tools.stub_360x_sender import build_referral_request

pytest.importorskip("jwt")
BASE = "https://bridge.example.org"
CID = "bridge-client"
NS = {"v3": "urn:hl7-org:v3"}
SMALL, BIG = S.jpeg(200, 3), S.png(3000)


class Rig:
    def __init__(self, **cfg_kw):
        self.now = time.time()
        self.key = S.key("RS384", "bridge-client")
        self.dental = S.FakeDentalArex(CID, self.key.public_jwk())
        self.dental.add("small", SMALL, "image/jpeg")
        self.dental.add("big", BIG, "image/png")
        cfg_kw.setdefault("attachment_embed_max_bytes", 1000)
        cfg_kw.setdefault("bridge_public_base_url", BASE)
        self.cfg = Settings(**cfg_kw)
        self.fetcher = ArexFetcher(client_id=CID, private_key=self.key,
                                   http=self.dental.client, resolver=S.resolver)
        self.links = (CapabilityLinks("s3cret", self.cfg.bridge_public_base_url,
                                      self.cfg.capability_link_ttl_days,
                                      clock=lambda: self.now)
                      if self.cfg.bridge_public_base_url else None)
        self.adapter = Adapter(fhir=registry.create("fhir", "generic-r4", dry_run=True),
                               codec=registry.create("codec", "json-envelope"),
                               outbound=registry.create("transport", "capture"),
                               fetcher=self.fetcher, links=self.links, config=self.cfg)

    def resources(self, expires="2099-01-01T00:00:00Z"):
        d = self.dental
        return [{"resourceType": "ClinicalImpression", "summary": "No active oral infection."},
                d.make_manifest(expires=expires), d.entry("small", "Bitewing"),
                d.entry("big", "CBCT slice")]

    def event(self, resources=None, ref="REF-OUT-1"):
        task = {"resourceType": "Task", "id": "t1", "status": "completed",
                "identifier": [{"system": "urn:ohia:referral-id", "value": ref}]}
        if not self.adapter.store.get(ref):
            self.adapter.handle_inbound(build_referral_request(ref))
        return self.adapter.handle_task_event(
            task, result_resources=resources if resources is not None else self.resources(),
            patient={"name": [{"given": ["Wilma"], "family": "Stonewright"}]})


def cda_of(out) -> ET.Element:
    return ET.fromstring(out["packaged"]["documents"][0]["content"])


def media(root):
    return [(v.get("mediaType"), base64.b64decode(v.text)) for v in
            root.iter("{urn:hl7-org:v3}value") if v.get("representation") == "B64"]


def links_in(root):
    return [a.get("href") for a in root.iter("{urn:hl7-org:v3}linkHtml")]


# ----------------------------------------------------------------- case 2
def test_small_image_pulled_verified_and_embedded_as_observation_media():
    rig = Rig()
    out = rig.event()
    root = cda_of(out)
    assert media(root) == [("image/jpeg", SMALL)]                 # exact verified bytes
    assert root.find(".//v3:observationMedia", NS) is not None
    assert any("pulled via ARex, digest verified; carried as embedded CDA narrative" in n
               and "Bitewing" in n for n in out["loss_notes"])
    # one token for the one pull; big image was NOT pulled now
    assert len(rig.dental.token_requests) == 1
    assert not [r for r in rig.dental.requests if r[1].endswith("/big")]
    assert any("ARex finding SIGNATURE_NOT_VERIFIED" in n for n in out["loss_notes"])


def test_a_manifest_entered_in_error_sends_none_of_its_files():
    rig = Rig()
    text, manifest, *entries = rig.resources()
    out = rig.event([text, manifest | {"status": "entered-in-error"}, *entries])
    assert media(cda_of(out)) == [] and not rig.dental.token_requests and "linkHtml" not in out["packaged"]["documents"][0]["content"]
    assert any("its files are not sent" in n for n in out["loss_notes"])


def test_embed_threshold_is_configurable():
    rig = Rig(attachment_embed_max_bytes=10_000)
    out = rig.event()
    assert len(media(cda_of(out))) == 2 and not links_in(cda_of(out))
    assert len(rig.dental.token_requests) == 1                   # both in one pull


# ----------------------------------------------------------------- case 3
def test_large_image_gets_a_capability_link_capped_at_manifest_expiry():
    rig = Rig()
    exp = ac.iso(ac.utcnow().replace(microsecond=0) + __import__("datetime").timedelta(days=1))
    out = rig.event(rig.resources(expires=exp))
    links = links_in(cda_of(out))
    assert len(links) == 1 and links[0].startswith(f"{BASE}/attachments/")
    note = [n for n in out["loss_notes"] if "available at" in n][0]
    assert "human retrieval; bridge pulls via ARex" in note and links[0] in note
    claims = rig.links.verify(links[0].rsplit("/", 1)[1])
    assert abs(claims["x"] - ac.parse_instant(exp).timestamp()) < 2        # capped at 1 day, not 7
    # the CDA never carries the dental system's URL
    assert rig.dental.base not in ET.tostring(cda_of(out), encoding="unicode")


def test_link_ttl_defaults_to_seven_days_and_is_configurable():
    rig = Rig()
    out = rig.event()
    tok = links_in(cda_of(out))[0].rsplit("/", 1)[1]
    assert abs(rig.links.verify(tok)["x"] - (rig.now + 7 * 86400)) < 5
    rig = Rig(capability_link_ttl_days=2)
    tok = links_in(cda_of(rig.event()))[0].rsplit("/", 1)[1]
    assert abs(rig.links.verify(tok)["x"] - (rig.now + 2 * 86400)) < 5


def test_no_link_when_manifest_expired_or_no_public_base():
    rig = Rig()
    out = rig.event(rig.resources(expires="2001-01-01T00:00:00Z"))
    assert not links_in(cda_of(out))
    assert any("no capability link could be minted" in n for n in out["loss_notes"])
    assert any("MANIFEST_EXPIRED_PER_PAYLOAD" in n for n in out["loss_notes"])
    rig = Rig(bridge_public_base_url="")
    out = rig.event()
    assert not links_in(cda_of(out))
    assert any("bridge_public_base_url" in n for n in out["loss_notes"])


# ----------------------------------------------------------------- the click
@pytest.fixture
def app_for(monkeypatch):
    import ode_adapter.app as appmod

    def make(rig: Rig) -> TestClient:
        monkeypatch.setattr(appmod, "adapter", rig.adapter)
        return TestClient(appmod.app, base_url=BASE)
    return make


def token_of(out) -> str:
    return links_in(cda_of(out))[0].rsplit("/", 1)[1]


def test_click_streams_verified_bytes_multi_use_and_audited(app_for):
    rig = Rig()
    http = app_for(rig)
    tok = token_of(rig.event())
    for _ in range(2):                                          # multi-use
        r = http.get(f"/attachments/{tok}")
        assert r.status_code == 200 and r.content == BIG
        assert r.headers["content-type"] == "image/png"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert "inline" in r.headers["content-disposition"]
    assert len(rig.dental.token_requests) == 1 + 2              # 1 for embed pull + 1 per click
    log = list(rig.links.audit_log)
    assert [e["outcome"] for e in log] == ["served", "served"]
    assert all(e["manifest"] == "MAN-1" and e["entry"] == "big" for e in log)
    assert tok not in str(log)                                  # id only, never the credential


def test_click_proxies_never_redirects(app_for):
    rig = Rig()
    r = app_for(rig).get(f"/attachments/{token_of(rig.event())}", follow_redirects=False)
    assert r.status_code == 200 and "location" not in r.headers


def test_click_on_retracted_manifest_explains_and_serves_nothing(app_for):
    rig = Rig()
    http = app_for(rig)
    tok = token_of(rig.event())
    rig.dental.token_status = 400                               # retracted: token refused
    r = http.get(f"/attachments/{tok}")
    assert r.status_code == 410 and "text/html" in r.headers["content-type"]
    assert "no longer available" in r.text and BIG not in r.content
    assert rig.links.audit_log[-1]["outcome"].startswith("gone")
    rig.dental.token_status = 200
    rig.dental.manifest_status = "retired"                      # published manifest not current
    assert http.get(f"/attachments/{tok}").status_code == 410


def test_click_after_link_expiry_and_tampered_token(app_for):
    rig = Rig()
    http = app_for(rig)
    tok = token_of(rig.event())
    bad = tok[:-3] + ("AAA" if not tok.endswith("AAA") else "BBB")
    r = http.get(f"/attachments/{bad}")
    assert r.status_code == 404 and BIG not in r.content
    assert http.get("/attachments/garbage").status_code == 404
    other = CapabilityLinks("different-secret", BASE).mint(
        "MAN-1", rig.dental.base, ContentEntry(
            "big", f"{rig.dental.base}/Binary/big", "image/png", len(BIG), ac.sha256_hex(BIG)))
    assert http.get(f"/attachments/{other.url.rsplit('/', 1)[1]}").status_code == 404
    rig.now += 8 * 86400
    r = http.get(f"/attachments/{tok}")
    assert r.status_code == 410 and "expired" in r.text
    outcomes = [e["outcome"] for e in rig.links.audit_log]
    assert "invalid-token" in outcomes and "expired" in outcomes


def test_click_with_digest_mismatch_serves_nothing(app_for):
    rig = Rig()
    http = app_for(rig)
    tok = token_of(rig.event())
    rig.dental.served["big"] = S.png(3000)[:-1] + b"X"
    r = http.get(f"/attachments/{tok}")
    assert r.status_code == 502 and r.content != rig.dental.served["big"]
    assert "not delivered" in r.text
    assert rig.links.audit_log[-1]["outcome"].startswith("failed")


def test_click_is_html_escaped_page_not_reflecting_input(app_for):
    rig = Rig()
    r = app_for(rig).get("/attachments/%3Cscript%3Ealert(1)%3C%2Fscript%3E")
    assert "<script>" not in r.text


# ----------------------------------------------------------------- stopped pulls
def test_pull_stopped_is_a_loss_note_with_the_finding_code():
    rig = Rig()
    rig.dental.token_status = 400
    out = rig.event()
    assert not media(cda_of(out))
    assert any("ARex pull of manifest MAN-1 stopped (TOKEN_REFUSED)" in n
               for n in out["loss_notes"])
    assert any("ARex finding TOKEN_REFUSED" in n for n in out["loss_notes"])
    rig = Rig()
    rig.dental.manifest_status = "retired"
    out = rig.event()
    assert any("MANIFEST_NOT_CURRENT" in n for n in out["loss_notes"])


def test_digest_mismatch_image_not_embedded():
    rig = Rig()
    rig.dental.served["small"] = S.jpeg(200, 9)
    out = rig.event()
    assert not media(cda_of(out))
    assert any("DIGEST_MISMATCH" in n for n in out["loss_notes"])
    assert any("not carried" in n and "digest-mismatch" in n for n in out["loss_notes"])


def test_no_fetcher_configured_reports_not_carried():
    rig = Rig()
    rig.adapter.fetcher = None
    out = rig.event()
    assert any("No ARex content fetcher" in n for n in out["loss_notes"])


# ----------------------------------------------------------------- other shapes
def test_bare_inline_documentreference_embedded_and_large_inline_reported():
    rig = Rig()
    inline = {"resourceType": "DocumentReference", "id": "inl", "status": "current",
              "content": [{"attachment": {"contentType": "image/jpeg", "title": "Photo",
                                          "data": S.b64(SMALL)}}]}
    big_inline = {"resourceType": "DocumentReference", "id": "inl2", "status": "current",
                  "content": [{"attachment": {"contentType": "image/png", "title": "Huge",
                                              "data": S.b64(BIG)}}]}
    out = rig.event([{"resourceType": "ClinicalImpression", "summary": "x"},
                     inline, big_inline])
    assert media(cda_of(out)) == [("image/jpeg", SMALL)]
    assert any("Huge" in n and "above the embed threshold" in n for n in out["loss_notes"])
    assert not rig.dental.requests                              # no ARex traffic at all


def test_entry_not_in_a_manifest_is_not_pulled():
    rig = Rig()
    res = rig.resources()
    orphan = rig.dental.entry("small", "Orphan")
    orphan["id"] = "orphan"
    res = [r for r in res if not (r.get("id") == "small")] + [orphan]
    out = rig.event(res)
    assert any("ENTRY_NOT_IN_A_MANIFEST" in n for n in out["loss_notes"])
    assert not [r for r in rig.dental.requests if r[1].endswith("/orphan")]


def test_bundle_of_resources_is_flattened():
    rig = Rig()
    bundle = {"resourceType": "Bundle", "type": "collection",
              "entry": [{"resource": r} for r in rig.resources()]}
    out = rig.event([bundle])
    assert media(cda_of(out)) == [("image/jpeg", SMALL)]


def test_event_without_attachments_is_unchanged():
    rig = Rig()
    out = rig.event([{"resourceType": "ClinicalImpression", "summary": "ok"}])
    assert not media(cda_of(out)) and not rig.dental.requests
    assert not any("ARex" in n for n in out["loss_notes"])


def test_two_manifests_pulled_each_with_its_own_token():
    rig = Rig()
    # one fake server holds the objects of both manifests
    rig.dental.add("other", S.jpeg(90, 5), "image/jpeg")
    m1 = S.manifest("MAN-1", ["small"])
    m2 = S.manifest("MAN-2", ["other"])
    res = [m1, m2, rig.dental.entry("small"), rig.dental.entry("other")]
    rig.dental.manifest_id = "MAN-1"
    out = rig.event(res)
    # MAN-2 is not the fake's published manifest -> its pull continues with
    # PUBLISHED_MANIFEST_UNAVAILABLE; each manifest used its own token request
    assert len(rig.dental.token_requests) == 2
    bodies = [t["authorization_details"] for t in rig.dental.token_requests]
    assert any("MAN-1" in b for b in bodies) and any("MAN-2" in b for b in bodies)
    assert any("PUBLISHED_MANIFEST_UNAVAILABLE" in n for n in out["loss_notes"])
