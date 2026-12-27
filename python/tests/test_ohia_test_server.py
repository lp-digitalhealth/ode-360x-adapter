"""The `ohia-test-server` FhirBackend against an in-process stand-in server."""
from __future__ import annotations

import json
import logging

import pytest

import arex_support as S
from ode_adapter import config, registry
import ode_adapter.plugins  # noqa: F401
from ode_adapter.config import Settings
from ode_adapter.plugins.fhir.ohia_test_server import OhiaTestServerBackend
from ode_adapter.ports import BackendBadInput, BackendError

ROOT = "https://server.example.org"
TOKEN = S.TOKEN


def bundle(ref="REF-T1"):
    return {"resourceType": "Bundle", "type": "transaction", "entry": [
        {"resource": {"resourceType": "ServiceRequest", "id": "sr-1",
                      "identifier": [{"system": config.SYS_REFERRAL_ID, "value": ref}]},
         "request": {"method": "PUT", "url": "ServiceRequest/sr-1"}},
        {"resource": {"resourceType": "Task", "id": "task-1",
                      "identifier": [{"system": config.SYS_REFERRAL_ID, "value": ref}],
                      "status": "requested"},
         "request": {"method": "PUT", "url": "Task/task-1"}}]}


def backend(server=None, **kw):
    server = server or S.FakeTestServer()
    kw.setdefault("delivery", "receive")
    kw.setdefault("use_case", "uc04a")
    b = OhiaTestServerBackend(base_url=ROOT, dry_run=False, token=TOKEN,
                              http=server.client, **kw)
    return server, b


def test_registered_as_fhir_ohia_test_server():
    assert "ohia-test-server" in registry.available("fhir")
    assert registry.get("fhir", "ohia-test-server") is OhiaTestServerBackend


def test_default_config_values():
    c = Settings()
    assert c.ode_delivery == "receive" and c.ode_use_case == "uc03"
    assert c.attachment_embed_max_bytes == 512 * 1024
    assert c.attachment_inbound_max_bytes == 512 * 1024
    assert c.capability_link_ttl_days == 7 and c.arex_manifest_ttl_days == 30
    assert c.arex_allow_insecure_targets is False
    assert c.resolved_attachment_delivery() == "inline"
    assert Settings(fhir_backend="ohia-test-server").resolved_attachment_delivery() == "arex"
    assert Settings(attachment_delivery="inline",
                    fhir_backend="ohia-test-server").resolved_attachment_delivery() == "inline"
    assert Settings().resolved_arex_client_id() == Settings().adapter_id
    assert Settings(arex_client_id="x").resolved_arex_client_id() == "x"


def test_secrets_not_in_settings_repr():
    c = Settings(ode_native_bearer_token=TOKEN, arex_private_key="-----BEGIN PRIVATE KEY-----x",
                 capability_link_secret="hmac-secret", medplum_client_secret="msecret")
    r = repr(c)
    for secret in (TOKEN, "BEGIN PRIVATE KEY", "hmac-secret", "msecret"):
        assert secret not in r


def test_env_names(monkeypatch):
    import importlib
    monkeypatch.setenv("ODE_ADAPTER_ODE_BEARER_TOKEN", "t")
    monkeypatch.setenv("ODE_ADAPTER_ODE_DELIVERY", "hie")
    monkeypatch.setenv("ODE_ADAPTER_ODE_USE_CASE", "uc07")
    monkeypatch.setenv("ODE_ADAPTER_ATTACHMENT_DELIVERY", "arex")
    monkeypatch.setenv("ODE_ADAPTER_ATTACHMENT_EMBED_MAX_BYTES", "1000")
    monkeypatch.setenv("ODE_ADAPTER_ATTACHMENT_INBOUND_MAX_BYTES", "2000")
    monkeypatch.setenv("ODE_ADAPTER_CAPABILITY_LINK_TTL_DAYS", "2")
    monkeypatch.setenv("ODE_ADAPTER_BRIDGE_PUBLIC_BASE_URL", "https://b.example.org")
    monkeypatch.setenv("ODE_ADAPTER_AREX_CLIENT_ID", "me")
    monkeypatch.setenv("ODE_ADAPTER_AREX_PRIVATE_KEY", "/k.pem")
    monkeypatch.setenv("ODE_ADAPTER_AREX_MANIFEST_TTL_DAYS", "5")
    monkeypatch.setenv("ODE_ADAPTER_AREX_ALLOW_INSECURE_TARGETS", "true")
    c = Settings()
    assert (c.ode_native_bearer_token, c.ode_delivery, c.ode_use_case) == ("t", "hie", "uc07")
    assert c.attachment_delivery == "arex" and c.attachment_embed_max_bytes == 1000
    assert c.attachment_inbound_max_bytes == 2000 and c.capability_link_ttl_days == 2
    assert c.bridge_public_base_url == "https://b.example.org" and c.arex_client_id == "me"
    assert c.arex_private_key == "/k.pem" and c.arex_manifest_ttl_days == 5
    assert c.arex_allow_insecure_targets is True


# ----------------------------------------------------------------- delivery + receipt
@pytest.mark.parametrize("delivery,path", [
    ("receive", "/ode/receive/uc04a"), ("hie", "/hie/connie/fhir"), ("store", "/fhir")])
def test_delivers_per_ode_delivery(delivery, path):
    server, b = backend(delivery=delivery)
    out = b.submit_referral_bundle(bundle())
    post = [c for c in server.calls if c["method"] == "POST"][0]
    assert post["path"] == path and post["ctype"] == "application/fhir+json"
    assert out["type"] == "transaction-response"
    if delivery == "receive":
        assert out["_receipt"]["id"] and out["_receipt"]["link"].endswith(out["_receipt"]["id"])
    else:
        assert "_receipt" not in out


def test_receipt_from_link_header_alone():
    server = S.FakeTestServer()
    server.omit_x_receipt_id = True
    _, b = backend(server)
    out = b.submit_referral_bundle(bundle())
    assert out["_receipt"]["id"] == list(server.receipts)[0]


def test_bearer_token_on_every_call_with_capital_b():
    server, b = backend()
    b.submit_referral_bundle(bundle())
    b.update_task_status("task-1", "accepted", business_status="accepted")
    b.update_request_status("sr-1", "completed")
    b.get_task("task-1")
    b.find_by_referral("REF-T1")
    rid = b.receipt_id_for("REF-T1")
    b.get_receipt(rid)
    assert len(server.calls) >= 7
    assert all(c["auth"] == f"Bearer {TOKEN}" for c in server.calls)


def test_wrong_token_is_a_backend_error_without_the_token():
    server = S.FakeTestServer()
    b = OhiaTestServerBackend(base_url=ROOT, dry_run=False, token="WRONG-secret-value",
                              http=server.client, delivery="store")
    with pytest.raises(BackendError) as ei:
        b.submit_referral_bundle(bundle())
    assert "WRONG-secret-value" not in str(ei.value) and ei.value.status == 401


def test_error_mapping_and_no_retry():
    server, b = backend()
    server.fail_with["receive"] = (422, {"error": "not a transaction Bundle"})
    with pytest.raises(BackendBadInput) as e1:
        b.submit_referral_bundle(bundle())
    assert e1.value.status == 422 and "not a transaction" in str(e1.value)
    assert len([c for c in server.calls if c["method"] == "POST"]) == 1   # never retried
    server.fail_with["receive"] = (502, {"resourceType": "OperationOutcome", "issue": [
        {"severity": "error", "code": "exception", "diagnostics": "HAPI refused X"}]})
    with pytest.raises(BackendError) as e2:
        b.submit_referral_bundle(bundle())
    assert "HAPI refused X" in str(e2.value) and e2.value.status == 502
    for code in (413, 415):
        server.fail_with["receive"] = (code, {})
        with pytest.raises(BackendBadInput):
            b.submit_referral_bundle(bundle())


def test_oversize_bundle_refused_before_sending():
    server, b = backend()
    big = bundle()
    big["entry"][0]["resource"]["note"] = "x" * (10 * 1024 * 1024 + 1)
    with pytest.raises(BackendBadInput, match="10485760"):
        b.submit_referral_bundle(big)
    assert not server.calls


def test_transport_error_message_does_not_contain_token():
    import httpx

    class Boom:
        def request(self, *a, **k):
            raise httpx.ConnectError(f"cannot connect with Bearer {TOKEN}")

    b = OhiaTestServerBackend(base_url=ROOT, dry_run=False, token=TOKEN, http=Boom(),
                              delivery="store")
    with pytest.raises(BackendError) as ei:
        b.submit_referral_bundle(bundle())
    assert TOKEN not in str(ei.value)


def test_token_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    server, b = backend()
    b.submit_referral_bundle(bundle())
    server.fail_with["receive"] = (502, {"error": "x"})
    with pytest.raises(BackendError):
        b.submit_referral_bundle(bundle())
    assert TOKEN not in caplog.text and TOKEN not in repr(b)


# ----------------------------------------------------------------- reads / writes
def test_patch_get_and_fetch_results():
    server, b = backend()
    b.submit_referral_bundle(bundle())
    t = b.update_task_status("task-1", "completed", business_status="outcome-final",
                             outputs=[{"type": {"text": "r"}, "valueReference": {
                                 "reference": "ServiceRequest/sr-1"}}], note="done")
    patch = [c for c in server.calls if c["method"] == "PATCH"][0]
    assert patch["path"] == "/fhir/Task/task-1"
    assert patch["ctype"] == "application/json-patch+json"
    assert t["status"] == "completed"
    assert b.get_task("task-1")["status"] == "completed"
    assert [r["resourceType"] for r in b.fetch_results("task-1")] == ["ServiceRequest"]
    assert b.update_request_status("sr-1", "revoked")["status"] == "revoked"


def test_find_by_referral_uses_identifier_search():
    server, b = backend()
    b.submit_referral_bundle(bundle("REF-Z"))
    found = b.find_by_referral("REF-Z")
    assert {r["resourceType"] for r in found} == {"Task", "ServiceRequest"}
    gets = [c for c in server.calls if c["method"] == "GET" and c["path"].startswith("/fhir/")]
    assert {g["path"] for g in gets} == {"/fhir/Task", "/fhir/ServiceRequest", "/fhir/Appointment", "/fhir/Communication"}
    assert all("identifier=urn%3Aohia%3Areferral-id%7CREF-Z" in g["query"]
               or "identifier=urn:ohia:referral-id|REF-Z" in g["query"] for g in gets)
    assert not any("referral-id=" in g["query"].replace("urn", "") for g in gets)
    assert b.find_by_referral("NOPE") == []


def test_watch_tasks_not_supported():
    _, b = backend()
    with pytest.raises(NotImplementedError):
        b.watch_tasks(lambda t: None)


def test_get_receipt_pending_then_complete_and_wait_flag():
    server, b = backend()
    out = b.submit_referral_bundle(bundle())
    rid = out["_receipt"]["id"]
    r = b.get_receipt(rid, wait=True)
    assert r["id"] == rid and r["state"] == "complete"      # no manifest -> nothing to pull
    assert any("wait=true" in c["query"] for c in server.calls if "receipts" in c["path"])


def test_base_url_is_the_root_and_a_fhir_suffix_is_tolerated():
    b = OhiaTestServerBackend(base_url=f"{ROOT}/fhir/", dry_run=True)
    assert b.root == ROOT and b.fhir_base == f"{ROOT}/fhir"


def test_invalid_delivery_or_use_case_rejected():
    with pytest.raises(ValueError):
        OhiaTestServerBackend(base_url=ROOT, delivery="carrier-pigeon")
    with pytest.raises(ValueError):
        OhiaTestServerBackend(base_url=ROOT, delivery="receive", use_case="uc99")


# ----------------------------------------------------------------- dry run
def test_dry_run_makes_no_http_calls():
    class NoHttp:
        def request(self, *a, **k):
            raise AssertionError("HTTP used in dry-run")

    b = OhiaTestServerBackend(base_url=ROOT, dry_run=True, token=TOKEN, http=NoHttp())
    out = b.submit_referral_bundle(bundle())
    assert out["type"] == "transaction-response"
    assert out["_receipt"]["id"].startswith("dry-run-receipt")
    assert b.update_task_status("t", "accepted")["status"] == "accepted"
    assert b.update_request_status("s", "revoked")["status"] == "revoked"
    assert b.get_task("t")["id"] == "t"
    assert b.find_by_referral("R") == [] and b.fetch_results("t") == []
    assert b.get_receipt("x")["state"] == "dry-run"
