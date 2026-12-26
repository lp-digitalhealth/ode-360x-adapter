"""The real 360X package (XDM ZIP): read the reference ones, write our own, and the file it becomes."""
from __future__ import annotations

import io
import json
import re
import zipfile

import pytest

from kidney import MESSAGES, REFERRAL, REQUESTS, adapter, envelope, need_messages, package, raw
from ode_adapter import app as app_module, registry
from ode_adapter.config import SYS_REFERRAL_ID
from ode_adapter.engine import Adapter
from ode_adapter.plugins.fhir.file_out import FileBackend

PACKED = [f for f in REQUESTS if not f.startswith("03c")]


@pytest.fixture(scope="module", autouse=True)
def _messages_are_there():
    need_messages()


def codec():
    return registry.create("codec", "xdm-zip")


def comparable(bundle: dict) -> str:
    """The Bundle with its random ids numbered in order, and without the time it was made."""
    seen: dict[str, str] = {}
    text = re.sub(r"urn:uuid:[0-9a-f-]{36}", lambda m: seen.setdefault(m[0], f"id-{len(seen)}"), json.dumps(bundle))
    return re.sub(r'"recorded": "[^"]+"', "", text)


@pytest.mark.parametrize("folder", sorted(p.parent.name for p in MESSAGES.glob("*/package.zip")))
def test_reads_every_package(folder):
    env = codec().unpack(package(folder))
    assert env.hl7v2 == raw(folder)
    doc = MESSAGES / folder / "document.xml"
    assert [d.data for d in env.documents] == ([doc.read_bytes()] if doc.exists() else [])
    assert env.submission_set_id.startswith("2.25.")
    assert {env.sender_direct_address, env.recipient_direct_address} == {
        "referrals@direct.khc.example.org", "referrals@direct.northside-health.example.org"}


@pytest.mark.parametrize("folder", PACKED)
def test_the_package_and_the_json_envelope_give_the_same_bundle(folder):
    zipped = adapter().handle_inbound(package(folder))["bundle"]
    assert comparable(zipped) == comparable(adapter().handle_inbound(envelope(folder))["bundle"])


def changed(folder: str, change) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(package(folder))) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            data = change(name, old.read(name))
            if data is not None:
                new.writestr(name, data)
    return out.getvalue()


@pytest.mark.parametrize("change, words", [
    (lambda n, d: d.replace(b"Clopidogrel", b"Clopidogrex"), "size or hash"),
    (lambda n, d: None if n.endswith("DOC00002.XML") else d, "not in the package"),
    (lambda n, d: None if n.endswith("METADATA.XML") else d, "one METADATA.XML"),
    (lambda n, d: d.replace(b">DOC00002.XML<", b">../../../etc/passwd<"), "not in the package"),
    (lambda n, d: b"<!DOCTYPE x>" + d if n.endswith("METADATA.XML") else d, "DTD"),
])
def test_a_damaged_package_is_refused(change, words):
    with pytest.raises(ValueError, match=words):
        codec().unpack(changed("01-request-coded", change))


def test_not_a_package_and_too_large(monkeypatch):
    with pytest.raises(ValueError, match="cannot be opened"):
        codec().unpack(b"PK but no")
    monkeypatch.setattr(app_module.settings, "inbound_max_bytes", 1000)
    with pytest.raises(ValueError, match="too large"):
        codec().unpack(package("01-request-coded"))


# ------------------------------------------------------------------------- writing
@pytest.mark.parametrize("status, before, folder", [("accepted", [], "04-accept"), ("completed", ["accepted"], "07-outcome")])
def test_writes_a_package_that_it_can_read(status, before, folder):
    sent = []
    a = Adapter(fhir=registry.create("fhir", "generic-r4", dry_run=True), codec=codec(),
                outbound=type("Out", (), {"send": lambda self, p: sent.append(p)})())
    a.handle_inbound(package("01-request-coded"))
    for s in (*before, status):
        a.handle_task_event({"resourceType": "Task", "status": s, "identifier": [{"system": "urn:ohia:referral-id", "value": REFERRAL}]},
                            result_resources=[{"resourceType": "ClinicalImpression", "summary": "Oral evaluation."}])
    env = codec().unpack(sent[-1])
    assert env.sender_direct_address == "referrals@direct.northside-health.example.org"
    assert env.recipient_direct_address == "referrals@direct.khc.example.org"
    assert len(env.documents) == (1 if folder == "07-outcome" else 0)

    def shape(data: bytes) -> dict:
        """What the metadata says, without ids, times, sizes and the dentist's own patient number."""
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            meta = z.read("IHE_XDM/SUBSET01/METADATA.XML").decode()
            names = sorted(z.namelist())
        return {"files": names, "codes": re.findall(r'nodeRepresentation="([^"]*)"', meta), "slots": re.findall(r'Slot name="([^"]+)"', meta),
                "ids": re.findall(r'identificationScheme="([^"]+)"', meta), "schemes": re.findall(r'classificationScheme="([^"]+)"', meta),
                "patient": re.findall(r'value="(KHC[^"]+)"', meta), "referral": re.findall(r"<rim:Value>(REF-[^<]+)<", meta),
                "mime": re.findall(r'mimeType="([^"]+)"', meta)}
    got, want = shape(sent[-1]), shape(package(folder))
    # 360X does not name the clinician in a status, so the bridge cannot name an author there.
    want["slots"] = [s for s in want["slots"] if s != "authorPerson"]
    assert got == want


# ------------------------------------------------------------------------- the file
def test_later_files_say_whose_they_are(tmp_path):
    """Two practices, one number. What is said later about each goes beside its own file."""
    backend = FileBackend(output_dir=str(tmp_path))

    def about(kind, practice, number=REFERRAL):
        return {"entry": [{"resource": {"resourceType": kind, "identifier": [
            {"system": SYS_REFERRAL_ID, "value": number}, {"system": f"urn:oid:{practice}", "value": number}]}}]}
    names = [backend.submit_referral_bundle(about(kind, practice))["_file"] for kind, practice in (
        ("ServiceRequest", "2.999.1"), ("ServiceRequest", "2.999.2"), ("Task", "2.999.2"), ("Task", "2.999.1"), ("Task", "2.999.2"))]
    assert names == [f"{REFERRAL}.json", f"{REFERRAL}@2.999.2.json", f"{REFERRAL}@2.999.2.update-1.json",
                     f"{REFERRAL}.update-1.json", f"{REFERRAL}@2.999.2.update-2.json"]
    assert len(backend.find_by_referral(REFERRAL)) == 5
    # without a request here: a referral that the dental side placed
    names = [backend.submit_referral_bundle(about("Task", p, "D-1"))["_file"] for p in ("2.999.3", "2.999.4")]
    assert names == ["D-1.update-1.json", "D-1@2.999.4.update-1.json"]


def test_an_appointment_goes_beside_its_referral(tmp_path):
    """Its own number comes from the dental side: that is no second practice."""
    a = adapter(fhir=FileBackend(output_dir=str(tmp_path)))
    a.handle_inbound(package("01-request-coded"))
    a.handle_inbound(envelope(next(p.name for p in sorted(MESSAGES.iterdir()) if "booked" in p.name)))
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{REFERRAL}.json", f"{REFERRAL}.update-1.json"]


def _about(kind, number, practice=None):
    ids = [{"system": SYS_REFERRAL_ID, "value": number}] + ([{"system": f"urn:oid:{practice}", "value": number}] if practice else [])
    return {"entry": [{"resource": {"resourceType": kind, "identifier": ids}}]}


def test_a_number_that_looks_like_a_later_file(tmp_path):
    backend = FileBackend(output_dir=str(tmp_path))
    for kind, number in (("ServiceRequest", "R"), ("Task", "R"), ("ServiceRequest", "R.update-1")):
        backend.submit_referral_bundle(_about(kind, number, "2.999.1"))
    assert len(backend.find_by_referral("R")) == 2 and len(backend.find_by_referral("R.update-1")) == 1


def test_a_request_that_does_not_say_whose_it_is(tmp_path):
    """Two referrals, whichever comes first."""
    for first, second in ((None, "2.999.1"), ("2.999.1", None)):
        folder = tmp_path / str(first)
        backend = FileBackend(output_dir=str(folder))
        for _ in range(2):                             # the second time, each replaces its own
            for practice in (first, second):
                backend.submit_referral_bundle(_about("ServiceRequest", "R", practice))
            assert len(list(folder.iterdir())) == 2 == len(backend.find_by_referral("R"))


def test_files_of_an_earlier_version_and_of_others(tmp_path, caplog):
    backend = FileBackend(output_dir=str(tmp_path))
    old = _about("Task", "R")["entry"] + _about("ServiceRequest", "R", "2.999.1")["entry"]      # the Task does not say whose
    (tmp_path / "R.json").write_text(json.dumps({"entry": old}))
    assert backend.submit_referral_bundle(_about("ServiceRequest", "R", "2.999.1"))["_file"] == "R.json"
    for text in ("{}", "[]", "not json"):
        (tmp_path / "Q.json").write_text(text)
        assert backend.submit_referral_bundle(_about("Task", "Q", "2.999.1"))["_file"].startswith("Q.update-")
    assert backend.submit_referral_bundle(_about("ServiceRequest", "Q", "2.999.1"))["_file"] == "Q@2.999.1.json"
    assert (tmp_path / "Q.json").read_text() == "not json" and len(backend.find_by_referral("Q")) == 4
    assert "Q.json can not be read" in caplog.text


def test_one_file_for_each_referral(tmp_path):
    a = adapter(fhir=FileBackend(output_dir=str(tmp_path)))
    out = a.handle_inbound(package("01-request-coded"))
    assert out["task_id"] and [p.name for p in tmp_path.iterdir()] == [f"{REFERRAL}.json"]
    path = tmp_path / f"{REFERRAL}.json"
    assert json.loads(path.read_text("utf-8")) == out["bundle"]
    a.handle_inbound(package("02-request-semi-structured"))            # sent again: replaced
    a.handle_inbound(envelope("08f-cancel-request"))                   # about it: beside it
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{REFERRAL}.json", f"{REFERRAL}.update-1.json"]
    other = package_from_another_practice()
    a.handle_inbound(other)                                            # same number, other practice
    assert len(list(tmp_path.iterdir())) == 3


def package_from_another_practice() -> dict:
    env = envelope("01-request-coded")
    return env | {"hl7v2": env["hl7v2"].replace("2.999.360.8.1.2", "2.999.77.2")}


@pytest.mark.parametrize("number", ["../../etc/x", "A/1", ".hidden", "x" * 300])
def test_a_referral_number_is_never_a_path(tmp_path, number):
    folder = tmp_path / "out"
    env = envelope("01-request-coded")
    env["hl7v2"] = env["hl7v2"].replace(REFERRAL, number)
    adapter(fhir=FileBackend(output_dir=str(folder))).handle_inbound(env)
    assert [p.name for p in tmp_path.iterdir()] == ["out"]
    assert len([p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")]) == 1


def test_two_numbers_never_share_a_file(tmp_path):
    a = adapter(fhir=FileBackend(output_dir=str(tmp_path)))
    for number in ("A/1", "A_1"):
        env = envelope("01-request-coded")
        a.handle_inbound(env | {"hl7v2": env["hl7v2"].replace(REFERRAL, number)})
    assert len(list(tmp_path.iterdir())) == 2


# ------------------------------------------------------------------------- over HTTP
def test_pushed_over_http(monkeypatch, tmp_path):
    from starlette.testclient import TestClient
    monkeypatch.setattr(app_module, "adapter", adapter(fhir=FileBackend(output_dir=str(tmp_path))))
    monkeypatch.setattr(app_module.settings, "inbound_token", "a-test-token")
    client = TestClient(app_module.app, headers={"Authorization": "Bearer a-test-token"})
    zipped = client.post("/360x/inbound", content=package("01-request-coded"), headers={"Content-Type": "application/zip"})
    assert zipped.status_code == 200 and zipped.json()["referral_id"] == REFERRAL
    assert zipped.json()["file"] == f"{REFERRAL}.json"
    assert client.post("/360x/inbound", json=envelope("03c-request-plain-letter")).status_code == 200
    for bad in (b"PK nonsense", b"{", b"[]", b""):
        assert client.post("/360x/inbound", content=bad).status_code == 422
    monkeypatch.setattr(app_module.settings, "inbound_max_bytes", 100)
    assert client.post("/360x/inbound", content=package("01-request-coded")).status_code == 413


@pytest.mark.parametrize("expected, sent", [("a-test-token", None), ("a-test-token", "Bearer wrong"), ("a-test-token", "Bearer "),
                                            ("a-test-token", "Basic a-test-token"), ("", None), ("", "Bearer ")])
def test_a_push_that_is_not_signed_in_is_refused(monkeypatch, tmp_path, expected, sent):
    from starlette.testclient import TestClient
    monkeypatch.setattr(app_module, "adapter", adapter(fhir=FileBackend(output_dir=str(tmp_path / "out"))))
    monkeypatch.setattr(app_module.settings, "inbound_token", expected)
    r = TestClient(app_module.app).post("/360x/inbound", content=package("01-request-coded"),
                                        headers={"Authorization": sent} if sent else {})
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())
