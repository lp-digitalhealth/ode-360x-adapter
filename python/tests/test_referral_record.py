"""The record of each referral: it outlives a restart, it holds no clinical content, and it is
deleted some time after the referral closes."""
from __future__ import annotations

import json
import os
import re
import stat
import threading
from datetime import datetime, timedelta, timezone

import pytest

import ode_adapter.plugins  # noqa: F401
from kidney import REFERRAL, envelope, need_messages, package
from ode_adapter import config, registry
from ode_adapter.engine import Adapter
from ode_adapter.hl7v2 import Party, Provider, ReferralContext
from ode_adapter.stores import CorrelationStore, Episode, SqliteStore


@pytest.fixture
def path(tmp_path):
    return tmp_path / "kept" / "referrals.sqlite3"


def bridge(store, fhir=None) -> Adapter:
    return Adapter(fhir=fhir or registry.create("fhir", "generic-r4", dry_run=True),
                   codec=registry.create("codec", "json-envelope"),
                   outbound=registry.create("transport", "capture"), store=store)


def restarted(a: Adapter, path) -> Adapter:
    a.store.close()
    return bridge(SqliteStore(path))


def task(status: str) -> dict:
    return {"resourceType": "Task", "status": status,
            "identifier": [{"system": config.SYS_REFERRAL_ID, "value": REFERRAL}]}


def episode(rid="R-1", authority="1.2.3", **kw) -> Episode:
    return Episode(rid, "<m@x>", "s", "a@x", "b@y", context=ReferralContext(
        rid, authority, f"{rid}^^{authority}^ISO", "PID|1", Provider("1", "Voss"), Party("A", "1"), Party("B", "2")), **kw)


def both(path):
    return [CorrelationStore(), SqliteStore(path)]


def test_the_bridge_answers_after_a_restart_as_it_would_have_before(path):
    """The whole referral, with a restart before every step, gives the same messages."""
    need_messages()

    def play(a, before_each):
        sent = []
        a.handle_inbound(envelope("01-request-coded"))
        for step in (lambda a: a.handle_task_event(task("accepted")),
                     lambda a: a.handle_appointment_event(
                         referral_id=REFERRAL, event="booked", provider="2100000001^Watson^Eli",
                         appointment_start="2027-02-04T10:00:00-05:00", appointment_end="2027-02-04T11:00:00-05:00"),
                     lambda a: a.handle_appointment_event(referral_id=REFERRAL, event="cancelled"),
                     lambda a: a.handle_task_event(task("completed"), result_resources=[])):
            a = before_each(a)
            sent.append(step(a)["packaged"]["hl7v2"])
        return a, sent

    def same(message):                         # each message has its own number and time
        rows = [r.split("|") for r in re.split(r"[\r\n]+", message) if r]
        for r in rows:
            if r[0] == "MSH":
                r[6] = r[9] = ""
        return [[re.sub(r"[0-9a-f]{32}|\d{14}(\+0000)?", "#", f) for f in r] for r in rows]

    _, expected = play(bridge(CorrelationStore()), lambda a: a)
    a, got = play(bridge(SqliteStore(path)), lambda a: restarted(a, path))
    assert [same(m) for m in got] == [same(m) for m in expected]
    ep = restarted(a, path).store.get(REFERRAL)
    assert (ep.status, ep.business_status, ep.accepted) == ("completed", "outcome-final", True) and ep.closed


def test_the_same_request_after_a_restart_is_known(path):
    need_messages()
    a = bridge(SqliteStore(path))
    first = a.handle_inbound(envelope("01-request-coded"))
    again = restarted(a, path).handle_inbound(envelope("01-request-coded"))
    assert again["action"] == "already_received" and again["task_id"] == first["task_id"]
    assert first["loss_notes"] and str(len(first["loss_notes"])) in again["loss_notes"][0]


def test_a_record_comes_back_as_it_was_saved(path):
    ep = episode(appointment={"id": "1", "start": "x", "provider": Provider("2", "Watson")}, manifest_ids=["m"])
    ep.note("something")
    store = SqliteStore(path)
    store.save(ep)
    store.close()
    assert SqliteStore(path).get("R-1") == ep


def words(resource, found: set) -> set:
    """Every text of a FHIR resource that a clinician wrote or would read."""
    if isinstance(resource, dict):
        for k, v in resource.items():
            if k in ("text", "display", "div", "data", "code", "description", "title") and isinstance(v, str):
                found.add(v)
            else:
                words(v, found)
    elif isinstance(resource, list):
        for v in resource:
            words(v, found)
    return found


def test_no_clinical_content_is_kept(path):
    need_messages()
    a = bridge(SqliteStore(path))
    out = a.handle_inbound(envelope("01-request-coded"))
    a.handle_task_event(task("accepted") | {"note": [{"text": "A note about the visit"}]})
    a.handle_task_event(task("completed"), result_resources=[
        {"resourceType": "Observation", "status": "final", "valueString": "Pocket of 7 mm", "code": {"text": "Periodontal finding"}}])
    a.store.close()
    kept = path.read_bytes().decode("utf-8", "ignore")
    clinical = {"Condition", "MedicationRequest", "MedicationStatement", "AllergyIntolerance", "DocumentReference",
                "Observation", "ServiceRequest"}
    said = set()
    for e in out["bundle"]["entry"]:
        if e["resource"]["resourceType"] in clinical:
            words({k: v for k, v in e["resource"].items() if k not in ("requester", "performer", "author", "recorder")}, said)
    said = {s for s in said if len(s) > 5} | {"A note about the visit", "Pocket of 7 mm", "Periodontal finding"}
    assert len(said) > 10
    assert not [s for s in said if s in kept or json.dumps(s, ensure_ascii=False)[1:-1] in kept]
    assert not [n for n in out["loss_notes"] if n in kept]
    assert "OBR|" not in kept and "MSH|" not in kept and "<ClinicalDocument" not in kept


def test_a_closed_referral_is_deleted_after_the_set_time(path):
    now = datetime.now(timezone.utc)
    for store in both(path):
        for name, status in (("OPEN", "accepted"), ("NEW", "completed"), ("OLD", "completed")):
            store.save(episode(name, status=status))
        ep = store.get("OLD")
        ep.closed = (now - timedelta(days=91)).isoformat()
        store.save(ep)
        assert [e["referral_id"] for e in store.all()] == ["OPEN", "NEW"] and store.get("OLD") is None
    store.close()
    assert b"OLD" not in path.read_bytes() and b"OPEN" in path.read_bytes()


@pytest.mark.parametrize("status", ["completed", "rejected", "cancelled", "failed"])
def test_every_way_to_close(status):
    store, ep = CorrelationStore(), episode(status=status)
    store.save(ep)
    first = ep.closed
    store.save(ep)
    assert first and ep.closed == first            # another message does not start the time again
    ep.status = "in-progress"
    assert store.save(ep).closed is None


def test_two_practices_with_the_same_number(path):
    for store in both(path):
        store.save(episode(authority="1.1", status="accepted"))
        store.save(episode(authority="2.2"))
        assert store.get("R-1", "1.1").status == "accepted" and store.get("R-1", "3.3") is None
        with pytest.raises(ValueError, match="more than one practice"):
            store.get("R-1")


def test_a_change_that_failed_is_not_kept(path):
    need_messages()
    a = bridge(SqliteStore(path))
    a.handle_inbound(envelope("01-request-coded"))

    def refused(_):
        raise OSError("not sent")
    a.outbound.send = refused
    with pytest.raises(OSError):
        a.handle_task_event(task("accepted"))
    assert not a.store.get(REFERRAL).accepted and a.store.get(REFERRAL).status == "requested"


def test_two_events_at_once_do_not_undo_each_other(path):
    """The first one waits at the FHIR server while the second one comes in."""
    need_messages()
    a = bridge(SqliteStore(path))
    a.handle_inbound(envelope("01-request-coded"))
    sending, go, send = threading.Event(), threading.Event(), a.outbound.send

    def slow(package):
        if not sending.is_set():
            sending.set()
            go.wait(5)
        return send(package)
    a.outbound.send = slow
    one = threading.Thread(target=a.handle_task_event, args=(task("accepted"),))
    two = threading.Thread(target=a.handle_inbound, args=(envelope("01-request-coded"),))
    one.start()
    assert sending.wait(5)
    two.start()
    two.join(0.3)
    assert two.is_alive()
    go.set()
    one.join(5)
    two.join(5)
    ep = a.store.get(REFERRAL)
    assert ep.accepted and len(ep.history) == 3


def test_one_file_is_for_one_bridge(path):
    first = SqliteStore(path)
    with pytest.raises(RuntimeError, match="in use by another bridge"):
        SqliteStore(path)
    first.save(episode())


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_only_the_bridge_can_read_the_file(path):
    SqliteStore(path).save(episode())
    assert {stat.S_IMODE(p.stat().st_mode) for p in path.parent.iterdir()} == {0o600}
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_the_settings_choose_the_store(path, monkeypatch):
    import ode_adapter.engine as engine
    monkeypatch.setattr(engine, "_global_settings", config.Settings(store_file=str(path), store_keep_days=7))
    store = Adapter.from_config().store
    assert isinstance(store, SqliteStore) and store.path == path and store.keep_days == 7
    monkeypatch.setattr(engine, "_global_settings", config.Settings(store_file=""))
    assert type(Adapter.from_config().store) is CorrelationStore
    with pytest.raises(ValueError):
        CorrelationStore(-1)


def test_the_inbox_is_read_from_the_file(tmp_path, monkeypatch):
    need_messages()
    from starlette.testclient import TestClient
    import ode_adapter.app as app_module
    fhir = registry.create("fhir", "file", output_dir=str(tmp_path / "out"))
    a = bridge(CorrelationStore(), fhir)
    monkeypatch.setattr(app_module, "adapter", a)
    monkeypatch.setattr(app_module.settings, "inbound_token", "")
    client = TestClient(app_module.app)
    assert client.get(f"/episodes/{REFERRAL}/inbox").json()["resources"] == []      # no folder yet
    out = a.handle_inbound(package("01-request-coded"))
    fhir.submit_referral_bundle({"entry": [{"resource": task("requested")}]})
    fhir.submit_referral_bundle({"entry": [{"resource": task("requested") | {
        "identifier": [{"system": config.SYS_REFERRAL_ID, "value": f"{REFERRAL}.update-7"}]}}]})
    inbox = client.get(f"/episodes/{REFERRAL}/inbox").json()
    assert inbox["source"] == "file" and len(inbox["resources"]) == len(out["bundle"]["entry"]) + 1
    a.store.save(episode(REFERRAL, "9.9.9"))
    assert client.get(f"/episodes/{REFERRAL}/inbox").status_code == 409
