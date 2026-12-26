"""The record of each referral: it outlives a restart, it holds no clinical content, and it is
deleted some time after the referral closes."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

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


def episode(rid="R-1", authority="1.2.3", submission_set="s", context_less=False, **kw) -> Episode:
    return Episode(rid, "<m@x>", submission_set, "a@x", "b@y", context=None if context_less else ReferralContext(
        rid, authority, f"{rid}^^{authority}^ISO", "PID|1", Provider("1", "Voss"), Party("A", "1"), Party("B", "2")), **kw)


def ours(a: Adapter, number=REFERRAL) -> None:
    """The dental side places a referral."""
    a.handle_referral_initiation(referral_id=number, reason_text="Evaluation", patient={
        "identifier": [{"system": "urn:oid:2.999.1.1", "value": "7"}], "name": [{"family": "Test"}]},
        service_request={"requester": {"display": "Dr. Test"}})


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
    ep.status = "in-progress"                      # a late message does not keep the record for good
    assert store.save(ep).closed == first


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
    code = f"from ode_adapter.stores import SqliteStore; SqliteStore({str(path)!r})"     # another process
    other = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(__file__).parents[1])
    assert other.returncode and "in use by another bridge" in other.stderr


@pytest.mark.parametrize("task_id", [{"id": None}, {"identifier": [{"system": config.SYS_REFERRAL_ID, "value": None}]}])
def test_an_empty_number_is_no_referral(path, task_id):
    need_messages()
    for store in both(path):
        a = bridge(store)
        a.handle_inbound(envelope("01-request-coded"))
        assert store.get(None) is None and store.get("") is None
        with pytest.raises(ValueError, match="no request on record"):
            a.handle_task_event({"resourceType": "Task", "status": "rejected"} | task_id)
        assert not a.outbound.sent


def test_an_answer_before_its_request_does_not_block_it(path):
    need_messages()
    a = bridge(SqliteStore(path))
    a.handle_inbound(envelope("04-accept"))
    assert a.store.get(REFERRAL, "9.9.9") is None              # another practice's number
    a.store.save(episode(REFERRAL, context_less=True))         # an answer that did not say whose number
    a.handle_inbound(envelope("01-request-coded"))
    assert a.handle_task_event(task("accepted"))["event"] == "accept"


def test_a_stray_answer_does_not_block_our_own_referral(path):
    need_messages()
    a = bridge(SqliteStore(path))
    a.handle_inbound(envelope("04-accept"))
    ours(a)
    assert a.store.get(REFERRAL).initiated_by == "dental" and not a.store.get(REFERRAL).closed
    assert a.handle_task_event(task("cancelled"))["event"] == "cancel-request"


def test_a_number_that_can_not_be_used_is_refused_before_anything_is_sent(path):
    need_messages()
    a = bridge(SqliteStore(path))
    a.handle_inbound(envelope("01-request-coded"))
    with pytest.raises(ValueError, match="another practice's referral"):
        ours(a)
    with pytest.raises(ValueError, match="needs a number"):
        ours(a, " ")
    assert not a.outbound.sent and a.store.get(REFERRAL).initiated_by == "medical"


def test_an_answer_to_an_unknown_referral_is_not_kept_for_good(path):
    need_messages()
    a = bridge(SqliteStore(path))
    a.handle_inbound(envelope("04-accept"))
    ep = a.store.get(REFERRAL)
    assert ep.closed and ep.authority
    a.handle_inbound(envelope("04-accept"))                    # the next answer finds it
    assert len(a.store.all()) == 1 and len(a.store.get(REFERRAL).history) == 3


@pytest.mark.parametrize("answer, status", [("accepted", "cancelled"), ("rejected", "completed")])
def test_a_cancellation_with_a_restart_before_every_step(path, answer, status):
    need_messages()
    from kidney import MESSAGES
    ask = next(p.name for p in sorted(MESSAGES.iterdir()) if "cancel-request" in p.name)
    a = bridge(SqliteStore(path))
    a.handle_inbound(envelope("01-request-coded") | {"transaction": "PCC-56"})
    a = restarted(a, path)
    assert "the envelope said PCC-56" in a.store.get(REFERRAL).history[-1]
    abort = a.handle_inbound(envelope(ask))["resources"][0]
    a = restarted(a, path)
    assert a.handle_inbound(envelope(ask))["action"] == "cancellation_already_requested"
    a.handle_task_event(task(answer) | {"code": abort["code"]})
    a = restarted(a, path)
    if answer == "rejected":
        with pytest.raises(ValueError, match="no cancellation is waiting"):
            a.handle_task_event(task(answer) | {"code": abort["code"]})
        a.handle_task_event(task("completed"), result_resources=[])
    assert a.store.get(REFERRAL).status == status


def test_our_own_request_to_cancel_after_a_restart(path):
    a = bridge(SqliteStore(path))
    ours(a)
    a.handle_task_event(task("cancelled"))
    assert restarted(a, path).store.get(REFERRAL).cancellation == "requested"


def test_a_record_that_could_not_be_saved_is_reported(path, monkeypatch):
    from starlette.testclient import TestClient
    import ode_adapter.app as app_module
    need_messages()
    a = bridge(SqliteStore(path))
    a.handle_inbound(envelope("01-request-coded"))

    def full(_):
        raise OSError("disk full")
    a.store._put = full
    monkeypatch.setattr(app_module, "adapter", a)
    monkeypatch.setattr(app_module.settings, "inbound_token", "")
    r = TestClient(app_module.app).post("/ode/task-event", json={"task": task("accepted")})
    assert r.status_code == 500 and "this was done" in r.json()["detail"] and len(a.outbound.sent) == 1


def test_odd_text_and_a_record_of_a_newer_version(path):
    store = SqliteStore(path)
    ep = episode(submission_set="\ud800")
    store.save(ep)
    record = json.loads(store._db.execute("SELECT record FROM referral").fetchone()[0])
    record["new"] = record["context"]["new"] = record["context"]["orderer"]["new"] = 1
    store._db.execute("UPDATE referral SET record = ?", (json.dumps(record),))
    assert store.get("R-1") == ep
    CorrelationStore(1e9).save(episode())                       # "for good"


def test_the_demo_runs_twice(tmp_path):
    root = Path(__file__).parents[1]
    for name in ("ode_adapter", "samples", "tools"):
        shutil.copytree(root / name, tmp_path / name)
    for _ in range(2):
        subprocess.run([sys.executable, "samples/demo.py"], cwd=tmp_path, check=True, capture_output=True,
                       env={k: v for k, v in os.environ.items() if k not in ("ODE_ADAPTER_STORE_FILE", "PYTHONPATH")})
    assert not (tmp_path / "ode-data").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_only_the_bridge_can_read_the_file(path):
    path.parent.mkdir(mode=0o700)
    path.touch(0o644)                              # one that was open to others
    path.chmod(0o644)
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
    for days in (-1, float("nan")):
        with pytest.raises(ValueError):
            CorrelationStore(days)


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
    fhir.submit_referral_bundle({"entry": [{"resource": task("requested") | {"identifier": task("")["identifier"] + [
        {"system": f"urn:oid:{a.store.get(REFERRAL).authority}", "value": REFERRAL}]}}]})
    fhir.submit_referral_bundle({"entry": [{"resource": task("requested") | {
        "identifier": [{"system": config.SYS_REFERRAL_ID, "value": f"{REFERRAL}.update-7"}]}}]})
    inbox = client.get(f"/episodes/{REFERRAL}/inbox").json()
    assert inbox["source"] == "file" and len(inbox["resources"]) == len(out["bundle"]["entry"]) + 1
    a.store.save(episode(REFERRAL, "9.9.9"))
    assert client.get(f"/episodes/{REFERRAL}/inbox").status_code == 409
    a.store = CorrelationStore()                   # the records are deleted, and the files are not
    fhir.submit_referral_bundle({"entry": [{"resource": {"resourceType": "ServiceRequest", "identifier": [
        {"system": config.SYS_REFERRAL_ID, "value": REFERRAL}, {"system": "urn:oid:9.9.9", "value": REFERRAL}]}}]})
    assert client.get(f"/episodes/{REFERRAL}/inbox").status_code == 409


@pytest.mark.parametrize("folder, other", [("07-outcome", "1.2.3"), ("01-request-coded", "CLINIC"), ("04-accept", None)])
def test_the_inbox_never_shows_two_patients(tmp_path, monkeypatch, folder, other):
    """Another practice sends a message with the same number, and the bridge has lost its records."""
    need_messages()
    from starlette.testclient import TestClient
    import ode_adapter.app as app_module
    a = bridge(CorrelationStore(), registry.create("fhir", "file", output_dir=str(tmp_path)))
    monkeypatch.setattr(app_module, "adapter", a)
    monkeypatch.setattr(app_module.settings, "inbound_token", "")
    a.handle_inbound(envelope("01-request-coded"))
    authority = a.store.get(REFERRAL).authority
    show = TestClient(app_module.app).get
    a.handle_inbound(envelope("07-outcome"))                      # the same practice: one inbox
    assert show(f"/episodes/{REFERRAL}/inbox").status_code == 200
    if other:
        a.store = CorrelationStore()
        env = envelope(folder)
        new = env["hl7v2"].replace(f"^{authority}^ISO", f"^{other}^ISO" if other[0].isdigit() else "")
        env["hl7v2"] = new.replace(f"{REFERRAL}^", f"{REFERRAL}^{other}") if not other[0].isdigit() else new
        assert env["hl7v2"] != envelope(folder)["hl7v2"]
        a.handle_inbound(env)
        assert a.store.get(REFERRAL).authority == other
        assert show(f"/episodes/{REFERRAL}/inbox").status_code == 409


def test_two_practices_known_by_name_only(tmp_path):
    """Neither gives an OID. The second one does not overwrite the file of the first."""
    need_messages()
    from ode_adapter.app import _practices
    a = bridge(CorrelationStore(), registry.create("fhir", "file", output_dir=str(tmp_path)))
    files = set()
    for name in ("CLINIC A", "CLINIC B"):
        env = envelope("01-request-coded")
        env["hl7v2"] = re.sub(rf"{REFERRAL}\^\^[\d.]+\^ISO", f"{REFERRAL}^{name}", env["hl7v2"])
        files.add(a.handle_inbound(env)["file"])
    assert len(files) == 2 == len(list(tmp_path.glob("*.json")))
    assert _practices(a.fhir.find_by_referral(REFERRAL), REFERRAL) == {"CLINIC A", "CLINIC B"}


def without_authority(folder: str) -> dict:
    env = envelope(folder)
    env["hl7v2"] = re.sub(rf"{REFERRAL}\^\^[\d.]+\^ISO", REFERRAL, env["hl7v2"])
    assert env != envelope(folder)
    return env


def test_an_answer_that_does_not_say_whose_number_it_is(tmp_path, monkeypatch):
    """It is about the referral that the bridge knows, and the inbox stays open."""
    need_messages()
    from starlette.testclient import TestClient
    import ode_adapter.app as app_module
    from kidney import MESSAGES
    a = bridge(CorrelationStore(), registry.create("fhir", "file", output_dir=str(tmp_path)))
    monkeypatch.setattr(app_module, "adapter", a)
    monkeypatch.setattr(app_module.settings, "inbound_token", "")
    a.handle_inbound(envelope("01-request-coded"))
    show = TestClient(app_module.app).get
    for part in ("booked", "outcome", "cancel-request"):
        a.handle_inbound(without_authority(next(p.name for p in sorted(MESSAGES.iterdir()) if part in p.name)))
        assert show(f"/episodes/{REFERRAL}/inbox").status_code == 200, part
    a.fhir.submit_referral_bundle({"entry": [{"resource": task("requested")}]})      # nobody's
    r = show(f"/episodes/{REFERRAL}/inbox")
    assert r.status_code == 409 and "does not say which practice" in r.json()["detail"]


def test_an_appointment_is_found_by_its_own_id():
    """Never by the number of the referral: the next appointment would replace it."""
    need_messages()
    from kidney import MESSAGES
    folder = next(p.name for p in sorted(MESSAGES.iterdir()) if "booked" in p.name)
    a, sent = bridge(CorrelationStore()), []
    a.handle_inbound(envelope("01-request-coded"))
    submit = a.fhir.submit_referral_bundle
    a.fhir.submit_referral_bundle = lambda b: sent.append(b) or submit(b)
    a.handle_inbound(envelope(folder))
    env = envelope(folder)
    rows = [r.split("|") for r in re.split(r"[\r\n]+", env["hl7v2"]) if r]
    next(r for r in rows if r[0] == "SCH")[2] = ""
    a.handle_inbound(env | {"hl7v2": "\r".join("|".join(r) for r in rows)})
    known, unknown = (b["entry"][0] for b in sent)
    assert known["request"]["method"] == "PUT" and REFERRAL not in known["request"]["url"]
    assert unknown["request"] == {"method": "POST", "url": "Appointment"}
    assert all(any(i["system"].startswith("urn:oid:") and i["value"] == REFERRAL for i in e["resource"]["identifier"])
               for e in (known, unknown))


@pytest.mark.parametrize("said, days", [(None, 90), ("", 90), ("30", 30), (" 0 ", 0), ("0.5", 0.5)])
def test_the_days_to_keep_a_referral_are_set_during_setup(monkeypatch, said, days):
    from ode_adapter import config
    monkeypatch.delenv("ODE_ADAPTER_STORE_KEEP_DAYS", raising=False)
    if said is not None:
        monkeypatch.setenv("ODE_ADAPTER_STORE_KEEP_DAYS", said)
    assert config.Settings().store_keep_days == days


@pytest.mark.parametrize("said", ["ninety", "-1", "nan", "90 days"])
def test_a_wrong_number_of_days_names_the_setting(monkeypatch, said):
    from ode_adapter import config
    monkeypatch.setenv("ODE_ADAPTER_STORE_KEEP_DAYS", said)
    with pytest.raises(ValueError, match="ODE_ADAPTER_STORE_KEEP_DAYS must be a number of days"):
        config.Settings()


def test_the_docker_setup_offers_the_days_to_keep():
    setup = (Path(__file__).parents[2] / "docker" / "docker-compose.yml").read_text()
    assert "ODE_ADAPTER_STORE_KEEP_DAYS: ${ODE_ADAPTER_STORE_KEEP_DAYS:-90}" in setup
