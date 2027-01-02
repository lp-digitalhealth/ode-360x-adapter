"""The `mailbox` transport: the dentist's answers wait in the bridge until the practice collects them."""
from __future__ import annotations

import base64
import sqlite3

import pytest
from starlette.testclient import TestClient

from kidney import MESSAGES, REFERRAL, envelope, need_messages
from ode_adapter import app as app_module, hl7v2, registry
from ode_adapter.audit import AuditLog
from ode_adapter.config import SYS_REFERRAL_ID
from ode_adapter.engine import Adapter
from ode_adapter.stores import CorrelationStore, SqliteStore

SIGN = {"Authorization": "Bearer t"}


@pytest.fixture(scope="module", autouse=True)
def _messages_are_there():
    need_messages()


def bridge(store=None, transport="mailbox", codec="xdm-zip", **kw) -> Adapter:
    return Adapter(fhir=registry.create("fhir", "generic-r4", dry_run=True), codec=registry.create("codec", codec),
                   outbound=registry.create("transport", transport), store=store, **kw)


def document() -> bytes:
    return (MESSAGES / "01-request-coded" / "document.xml").read_bytes()


def task(status: str, **more) -> dict:
    return {"resourceType": "Task", "status": status, "identifier": [{"system": SYS_REFERRAL_ID, "value": REFERRAL}]} | more


@pytest.fixture
def ask(monkeypatch):
    def made(adapter: Adapter, number: str = REFERRAL, headers=SIGN):
        monkeypatch.setattr(app_module, "adapter", adapter)
        monkeypatch.setattr(app_module.settings, "inbound_token", "t")
        return TestClient(app_module.app).get(f"/360x/outbox/{number}", headers=headers)
    return made


@pytest.mark.parametrize("kind", [CorrelationStore, None])
def test_the_practice_collects_the_package_that_the_bridge_made(tmp_path, ask, kind):
    store = kind() if kind else SqliteStore(tmp_path / "r.sqlite3")
    a = bridge(store)
    a.handle_inbound(document())
    assert ask(a).json() == {"referral_id": REFERRAL, "messages": []}
    made = a.handle_task_event(task("accepted"))["packaged"]
    if not kind:                                                     # after a restart
        store.close()
        a = bridge(SqliteStore(tmp_path / "r.sqlite3"))
    for _ in range(2):                                               # it can be read again
        (message,) = ask(a).json()["messages"]
        assert (message["event"], message["transaction"], message["package"]["content_type"]) == ("accept", "PCC-55", "application/zip")
        package = base64.b64decode(message["package"]["content"])
        assert package == made
    said = hl7v2.parse(a.codec.unpack(package).hl7v2)
    assert (said.referral_id, said.event) == (REFERRAL, "accept")
    a.handle_task_event(task("completed"), result_resources=[
        {"resourceType": "Observation", "status": "final", "code": {"text": "Oral evaluation"}, "valueString": "No infection found"}])
    assert [m["event"] for m in ask(a).json()["messages"]] == ["accept", "outcome"]


def test_a_decline_waits_with_its_reason(ask):
    a = bridge(codec="json-envelope")
    a.handle_inbound(envelope("01-request-coded"))
    a.handle_task_event(task("rejected", statusReason={"text": "No chair free before the date"}))
    (message,) = ask(a).json()["messages"]
    assert message["event"] == "decline" and "No chair free before the date" in message["package"]["content"]["hl7v2"]


def test_nothing_is_given_without_the_token_or_by_guess(ask, tmp_path):
    a = bridge(codec="json-envelope", audit=AuditLog(tmp_path / "audit.jsonl"))
    a.handle_inbound(document())
    a.handle_task_event(task("accepted"))
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        assert ask(a, headers=headers).status_code == 401
    assert ask(a, "REF-UNKNOWN").status_code == 404
    assert ask(a).status_code == 200
    assert '"360x-collected"' in (tmp_path / "audit.jsonl").read_text()
    other = envelope("01-request-coded")
    other["hl7v2"] = other["hl7v2"].replace("2.999.360.8.1", "2.999.360.9.9")
    a.handle_inbound({**other, "documents": []})
    assert len(a.store.with_number(REFERRAL)) == 2
    refused = ask(a)
    assert refused.status_code == 409 and "messages" not in refused.json()


def test_a_bridge_that_keeps_nothing_says_so(ask):
    a = bridge(transport="capture")
    a.handle_inbound(document())
    refused = ask(a)
    assert refused.status_code == 404 and "mailbox" in refused.json()["detail"]


@pytest.mark.parametrize("in_file", [True, False])
def test_the_messages_go_with_the_record(tmp_path, in_file):
    path = tmp_path / "r.sqlite3"
    store = SqliteStore(path) if in_file else CorrelationStore()
    a = bridge(store)
    a.handle_inbound(document())
    a.handle_task_event(task("rejected", statusReason={"text": "No chair free"}))
    ep = store.get(REFERRAL)
    assert len(store.mailbox(ep)) == 1
    store.keep_days = 0
    assert store.mailbox(ep) == [] and store.get(REFERRAL) is None
    if in_file:
        store.close()
        assert sqlite3.connect(path).execute("SELECT count(*) FROM mailbox").fetchone() == (0,)


def test_an_answer_that_can_not_be_kept_is_not_called_sent(monkeypatch):
    a = bridge()
    a.handle_inbound(document())
    monkeypatch.setattr(a.store, "_put_message", lambda *x: (_ for _ in ()).throw(sqlite3.OperationalError("disk full")))
    with pytest.raises(sqlite3.OperationalError):
        a.handle_task_event(task("accepted"))
    assert not a.store.get(REFERRAL).accepted
    monkeypatch.undo()
    assert a.handle_task_event(task("accepted"))["event"] == "accept"          # it can be done again
