"""The audit log: what happened, never what a message says about the patient."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

import ode_adapter.app as app_module
from kidney import REFERRAL, envelope, need_messages, package
from ode_adapter import config, registry
from ode_adapter.audit import AuditLog, NotAudited, fingerprint
from ode_adapter.engine import Adapter
from ode_adapter.stores import CorrelationStore
from test_referral_record import task, words


class Bridge:
    def __init__(self, tmp_path, monkeypatch, codec="xdm-zip", fhir="file"):
        self.log, self.out = tmp_path / "kept" / "audit.jsonl", tmp_path / "out"
        kw = {"output_dir": str(self.out)} if fhir == "file" else {"dry_run": True}
        self.adapter = Adapter(fhir=registry.create("fhir", fhir, **kw), codec=registry.create("codec", codec),
                               outbound=registry.create("transport", "capture"), store=CorrelationStore(),
                               audit=AuditLog(self.log, "test-bridge"))
        monkeypatch.setattr(app_module, "adapter", self.adapter)
        monkeypatch.setattr(app_module.settings, "inbound_token", "s3cret")
        self.http = TestClient(app_module.app, headers={"Authorization": "Bearer s3cret"})

    def entries(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text("ascii").splitlines()]

    def push(self, body):
        return self.http.post("/360x/inbound", content=body, headers={"Content-Type": "application/zip"})


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    need_messages()
    return Bridge(tmp_path, monkeypatch)


def test_a_message_in_and_its_answer(bridge):
    sent = package("01-request-coded")
    answer = bridge.push(sent).json()
    got = bridge.entries()
    assert [e["action"] for e in got] == ["360x-received", "fhir-handed-on", "finished"]
    assert len({e["work"] for e in got}) == 1 and {e["bridge"] for e in got} == {"test-bridge"} and all(e["at"] for e in got)
    assert got[0]["sha256"] == hashlib.sha256(sent).hexdigest()
    # the FHIR in the answer, and the file, have the logged fingerprint
    written = json.loads((bridge.out / answer["file"]).read_text("utf-8"))
    assert got[1]["sha256"] == fingerprint(written) == fingerprint(answer["bundle"]) and got[1]["to"] == "file"
    end = got[2]
    assert (end["result"], end["referral_id"], end["event"], end["transaction"]) == ("ok", REFERRAL, "request", "PCC-55")
    assert end["loss_notes"] == len(answer["loss_notes"]) > 0
    assert end["message_id"] and end["authority"] and end["sender"] and end["recipient"]

    out = bridge.http.post("/ode/task-event", json={"task": task("accepted")}).json()
    got = bridge.entries()[3:]
    assert [e["action"] for e in got] == ["task-changed", "360x-sent", "finished"]
    assert got[0]["status"] == "accepted" and got[0]["referral_id"] == REFERRAL
    assert got[1]["sha256"] == hashlib.sha256(base64.b64decode(out["packaged"]["content"])).hexdigest()
    assert (got[1]["transaction"], got[1]["event"], got[1]["to"]) == ("PCC-55", "accept", "capture")
    assert got[1]["sender"] == end["recipient"] and got[1]["message_id"] != end["message_id"]


def test_no_clinical_content_is_logged(tmp_path, monkeypatch):
    need_messages()
    b = Bridge(tmp_path, monkeypatch, codec="json-envelope", fhir="generic-r4")
    out = b.adapter.handle_inbound(envelope("01-request-coded"))
    b.adapter.handle_task_event(task("completed") | {"note": [{"text": "A note about the visit"}]}, result_resources=[
        {"resourceType": "Observation", "status": "final", "valueString": "Pocket of 7 mm", "code": {"text": "Periodontal finding"}}])
    with pytest.raises(ValueError, match="Penicillin rash"):         # an error that quotes its input
        b.adapter.handle_appointment_event(referral_id=REFERRAL, appointment_start="Penicillin rash")
    kept = b.log.read_text("ascii")
    said = {"A note about the visit", "Pocket of 7 mm", "Periodontal finding", "Penicillin rash"}
    for e in out["bundle"]["entry"]:
        if e["resource"]["resourceType"] not in ("Organization", "Provenance"):       # people and problems
            words(e["resource"], said)
            for name in e["resource"].get("name", []) if e["resource"]["resourceType"] == "Patient" else []:
                said.add(name["family"])
    said = {s for s in said | set(out["loss_notes"]) if len(s) > 4}
    assert len(said) > 20
    assert not [s for s in said if s in kept or json.dumps(s)[1:-1] in kept]
    last = b.entries()[-1]
    assert (last["result"], last["error"]) == ("refused", "V2Error") and last["error_at"].startswith("hl7v2.py:")
    assert b.entries()[1]["to"] == "generic-r4 (dry run)"


def test_a_refused_message_is_logged(bridge):
    assert bridge.push(b"PK\x03\x04broken").status_code == 422
    start, end = bridge.entries()
    assert start["sha256"] == hashlib.sha256(b"PK\x03\x04broken").hexdigest() and end["result"] == "refused"


def test_a_failure_is_logged(bridge):
    bridge.push(package("01-request-coded"))

    def down(_):
        raise ConnectionError("no route to 10.0.0.1")
    bridge.adapter.outbound.send = down
    with pytest.raises(ConnectionError):
        bridge.adapter.handle_task_event(task("accepted"))
    assert [e["action"] for e in bridge.entries()[3:]] == ["task-changed", "360x-sent", "finished"]
    assert bridge.entries()[-2]["result"] == "unknown"
    assert bridge.entries()[-1]["result"] == "failed" and "10.0.0.1" not in bridge.log.read_text()


def test_who_looks_at_the_records_is_logged(bridge):
    bridge.http.get("/episodes")
    bridge.http.get(f"/episodes/{REFERRAL}/inbox")
    assert [(e["action"], e.get("referral_id")) for e in bridge.entries()] == [
        ("records-viewed", None), ("inbox-viewed", REFERRAL)]


def test_refused_sign_ins_do_not_fill_the_disk(bridge):
    bridge.adapter.audit.refused_every = 0.4
    for _ in range(5):
        assert bridge.http.get("/episodes/Jane Doe/inbox", headers={"Authorization": "Bearer no"}).status_code == 401
    assert [e["count"] for e in bridge.entries()] == [1]
    time.sleep(0.7)
    assert [(e["action"], e.get("where"), e["count"]) for e in bridge.entries()] == [
        ("sign-in-refused", "/episodes", 1), ("sign-in-refused", None, 4)]


def test_refused_sign_ins_that_could_not_be_logged_are_counted_later(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.path.unlink()
    log.path.mkdir()
    with pytest.raises(NotAudited):
        log.refused("/x")
    log.refused("/x")
    log.path.rmdir()
    log._write_refused()
    assert json.loads(log.path.read_text())["count"] == 2


def test_the_last_refused_sign_ins_are_written_when_the_bridge_stops(tmp_path):
    path = tmp_path / "audit.jsonl"
    code = f"from ode_adapter.audit import AuditLog; log = AuditLog({str(path)!r}); [log.refused('/x') for _ in range(9)]"
    subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], check=True)
    assert [json.loads(line)["count"] for line in path.read_text().splitlines()] == [1, 8]


def test_what_can_not_be_logged_is_not_done(bridge):
    bridge.log.unlink()
    bridge.log.mkdir()                                # a file can not be opened here
    r = bridge.push(package("01-request-coded"))
    assert r.status_code == 503 and "nothing was done" in r.json()["detail"]
    assert not bridge.out.exists() and not bridge.adapter.store.all()
    assert bridge.http.get("/episodes").status_code == 503
    with pytest.raises(RuntimeError):                 # nor does a bridge start
        AuditLog(bridge.log)


def test_when_the_log_fails_after_the_work_is_done(bridge):
    """The message is sent. The record is saved, and the caller is told not to send it again."""
    bridge.push(package("01-request-coded"))
    send = bridge.adapter.outbound.send

    def then_full(p):
        send(p)
        bridge.log.unlink()
        bridge.log.mkdir()
    bridge.adapter.outbound.send = then_full
    r = bridge.http.post("/ode/task-event", json={"task": task("accepted")})
    assert r.status_code == 500 and "this was done" in r.json()["detail"]
    assert bridge.adapter.store.get(REFERRAL).accepted


@pytest.mark.parametrize("error, status", [(ConnectionError, None), (ValueError, 422)])
def test_work_that_may_have_arrived_is_never_called_refused(bridge, error, status):
    """The FHIR server has the Bundle, and its answer can not be read."""
    def odd(_):
        raise error("Jane Doe")
    bridge.adapter.fhir.submit_referral_bundle = odd
    if status:
        assert bridge.push(package("01-request-coded")).status_code == status
    else:
        with pytest.raises(error):
            bridge.push(package("01-request-coded"))
    got = bridge.entries()
    assert [(e["action"], e.get("result")) for e in got] == [
        ("360x-received", None), ("fhir-handed-on", "unknown"), ("finished", "failed")]
    assert got[1]["sha256"] and "Jane" not in bridge.log.read_text()


def test_a_company_can_use_its_own_codec(tmp_path, monkeypatch):
    """What it packs can be any object: no fingerprint, and the work goes on. Documents can be bytes."""
    need_messages()
    b = Bridge(tmp_path, monkeypatch, codec="json-envelope")
    env = envelope("01-request-coded")
    for d in env["documents"]:
        d["content"] = base64.b64decode(d["content"])
        del d["encoding"]
    b.adapter.handle_inbound(env)
    b.adapter.codec.pack = lambda _: object()
    b.adapter.handle_task_event(task("accepted"))
    assert b.adapter.store.get(REFERRAL).accepted
    sent = next(e for e in b.entries() if e["action"] == "360x-sent")
    assert "sha256" not in sent and b.entries()[0]["sha256"]


def test_what_a_caller_writes_is_not_logged(bridge):
    bridge.push(package("01-request-coded"))
    for body in ({"task": {"status": "accepted", "id": {"text": "Jane Doe"}}}, {"task": task({"text": "Jane Doe"})}, {"task": task("Jane Doe")}):
        try:
            bridge.http.post("/ode/task-event", json=body)
        except TypeError:
            pass
    bridge.http.post("/ode/appointment-event", json={"referral_id": REFERRAL, "event": "Jane Doe did not come"})
    assert "Jane" not in bridge.log.read_text() and bridge.log.read_text().count("(not known)") == 3


def test_half_an_entry_does_not_spoil_the_next_one(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.write("one")
    with path.open("a") as f:
        f.write('{"at": "20')                          # the disk was full
    log.write("two")
    lines = path.read_text().splitlines()
    assert [json.loads(lines[n])["action"] for n in (0, 2)] == ["one", "two"] and len(lines) == 3


def test_a_status_that_is_not_written_is_not_logged(bridge):
    bridge.push(package("01-request-coded"))
    from kidney import MESSAGES
    ask = next(p.name for p in sorted(MESSAGES.iterdir()) if "cancel-request" in p.name)
    abort = bridge.push(package(ask)).json()["resources"][0]
    bridge.adapter.handle_task_event(task("accepted") | {"code": abort["code"]})
    calls = [e["call"] for e in bridge.entries() if e["action"] == "fhir-handed-on"]
    assert calls == ["submit_referral_bundle"] * 2 == ["submit_referral_bundle"] * len(list(bridge.out.iterdir()))


def test_work_inside_other_work(bridge):
    """A transport that hands a message to the same bridge, in the same thread."""
    bridge.push(package("01-request-coded"))
    send, before = bridge.adapter.outbound.send, len(bridge.entries())

    def loop(p):
        bridge.adapter.outbound.send = send
        bridge.adapter.handle_inbound(package("01-request-coded"))
        send(p)
    bridge.adapter.outbound.send = loop
    bridge.adapter.handle_task_event(task("accepted"))
    outer, received, inner_end, sent, end = bridge.entries()[before:]
    assert outer["work"] == sent["work"] == end["work"] != received["work"] == inner_end["work"]
    assert end["event"] == "accept" and "message_id" not in end


def test_an_image_that_could_not_be_fetched(tmp_path):
    from ode_adapter.capability_links import CapabilityLinks
    from ode_adapter.ports import ContentEntry
    links = CapabilityLinks("secret", "https://bridge.example.org", 7)

    class Fetcher:
        def pull(self, *_):
            raise ConnectionError("Jane Doe")
    a = Adapter(fhir=registry.create("fhir", "generic-r4", dry_run=True), codec=None, outbound=None, links=links,
                fetcher=Fetcher(), audit=AuditLog(tmp_path / "audit.jsonl"))
    entry = ContentEntry(id="E-1", url="https://x.example.org/1", content_type="image/png", size=1, sha256="0", name="x")
    url = links.mint("MAN-1", "https://x.example.org", entry).url
    assert a.retrieve_attachment(url.rsplit("/", 1)[1]).status == 502
    got = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert [(e["action"], e.get("outcome")) for e in got] == [
        ("image-link-opened", None), ("image-link-used", "failed:ConnectionError")]


def test_the_log_is_only_added_to(bridge):
    bridge.push(package("01-request-coded"))
    first = bridge.log.read_bytes()
    again = AuditLog(bridge.log)                      # a restart
    again.write("x")
    assert bridge.log.read_bytes().startswith(first) and len(bridge.entries()) == 4
    bridge.log.rename(bridge.log.with_suffix(".1"))   # rotated while the bridge runs
    bridge.http.get("/episodes")
    assert [e["action"] for e in bridge.entries()] == ["records-viewed"]
    if os.name == "posix":
        assert stat.S_IMODE(bridge.log.stat().st_mode) == 0o600


def test_images_are_logged(tmp_path):
    from ode_adapter.arex_server import ArexPublisher
    from ode_adapter.capability_links import CapabilityLinks
    links = CapabilityLinks("secret", "https://bridge.example.org", 7)
    publisher = ArexPublisher(data_dir=str(tmp_path / "arex"), public_base_url="https://bridge.example.org")
    log = AuditLog(tmp_path / "audit.jsonl")
    a = Adapter(fhir=registry.create("fhir", "generic-r4", dry_run=True), codec=None, outbound=None,
                links=links, publisher=publisher, audit=log)
    links.record("t", "MAN-1", "E-1", "served", "192.0.2.1")
    publisher.audit("object", "client", "MAN-1", 200, "B-1")
    publisher.audit("token", "?", "?", 401)
    a.retrieve_attachment("not-a-token")
    got = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert [(e["action"], e.get("entry") or e.get("object") or e.get("where")) for e in got] == [
        ("image-link-used", "E-1"), ("image-served", "B-1"), ("sign-in-refused", "/arex")]


def test_the_fingerprint_of_a_kept_copy(tmp_path):
    kept = tmp_path / "bundle.json"
    kept.write_text('{ "b": "é",\n "a": 1 }', "utf-8")
    out = subprocess.run([sys.executable, "-m", "ode_adapter.audit", str(kept)], capture_output=True, text=True,
                         cwd=Path(__file__).parents[1], check=True).stdout
    assert fingerprint({"a": 1, "b": "é"}) in out and hashlib.sha256(kept.read_bytes()).hexdigest() in out


def test_the_settings_choose_the_log(tmp_path, monkeypatch):
    import ode_adapter.engine as engine
    path = tmp_path / "audit.jsonl"
    monkeypatch.setattr(engine, "_global_settings", config.Settings(store_file="", audit_file=str(path)))
    assert Adapter.from_config().audit.path == path and path.exists()
    monkeypatch.setattr(engine, "_global_settings", config.Settings(store_file="", audit_file=""))
    assert Adapter.from_config().audit.path is None
