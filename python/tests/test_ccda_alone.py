"""A referral that is a C-CDA alone, with no HL7 v2 message: the published documents, as they are."""
from __future__ import annotations

import base64
import io
import re
import zipfile

import pytest

from kidney import MESSAGES, REFERRAL, adapter, envelope, need_messages, package
from ode_adapter import app as app_module, registry
from ode_adapter.config import SYS_REFERRAL_ID

ORDER_OID = "2.999.360.8.1.2"


@pytest.fixture(scope="module", autouse=True)
def _messages_are_there():
    need_messages()


def document(folder: str) -> bytes:
    return (MESSAGES / folder / "document.xml").read_bytes()


def of(bundle: dict, kind: str) -> list[dict]:
    return [e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == kind]


def without_the_message(folder: str) -> bytes:
    """The published package as a sender of documents only would make it: no v2 file, and no entry for it."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(package(folder))) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            data = old.read(name)
            if name.endswith(".HL7"):
                continue
            if name.endswith("METADATA.XML"):
                data = re.sub(rb"<rim:ExtrinsicObject (?:(?!</rim:ExtrinsicObject>).)*hl7-v2.*?</rim:ExtrinsicObject>", b"", data, count=1, flags=re.S)
                assert b"hl7-v2+er7" not in data
            new.writestr(name, data)
    return out.getvalue()


@pytest.mark.parametrize("folder", ["01-request-coded", "02-request-semi-structured"])
def test_the_document_alone_becomes_the_same_facts_as_with_its_order(folder):
    alone, ordered = adapter().handle_inbound(document(folder)), adapter().handle_inbound(envelope(folder))
    assert (alone["referral_id"], alone["event"], alone["transaction"]) == (REFERRAL, "request", "PCC-55")
    a, b = alone["bundle"], ordered["bundle"]
    names = lambda bundle, kind: sorted(str(r.get("code") or r.get("medicationCodeableConcept")) for r in of(bundle, kind))
    for kind in ("Condition", "MedicationRequest", "AllergyIntolerance"):
        assert names(a, kind) == names(b, kind) and names(a, kind)
    (sr,), (task,), (patient,) = of(a, "ServiceRequest"), of(a, "Task"), of(a, "Patient")
    assert sr["reasonCode"] == of(b, "ServiceRequest")[0]["reasonCode"]              # the doctor's own words
    assert patient["name"][0]["family"] == "Brooks" and patient["identifier"] == of(b, "Patient")[0]["identifier"]
    for r in (sr, task):
        assert {(i["system"], i["value"]) for i in r["identifier"]} == {(SYS_REFERRAL_ID, REFERRAL), (f"urn:oid:{ORDER_OID}", REFERRAL)}
    assert base64.b64decode(of(a, "DocumentReference")[0]["content"][0]["attachment"]["data"]) == document(folder)


def test_no_date_is_made_up_and_the_reader_is_told():
    done = adapter().handle_inbound(document("01-request-coded"))
    (sr,), (task,) = of(done["bundle"], "ServiceRequest"), of(done["bundle"], "Task")
    assert "occurrencePeriod" not in sr and "restriction" not in task and "priority" not in sr
    told = " ".join(done["loss_notes"])
    assert "without an HL7 v2 order" in told and "Without an order there is no date to be seen by" in told
    assert "no insurance that a system can read" in told and any("Member ID: H12345678" in n["text"] for n in sr["note"])
    assert "The order gives no date" not in told and "MSH-" not in told and "ORC-" not in told
    assert "without an HL7 v2 order" in task["note"][0]["text"]


def test_a_package_that_holds_only_the_document():
    zipped, plain = (adapter().handle_inbound(x) for x in (without_the_message("01-request-coded"), document("01-request-coded")))
    kinds = lambda done: sorted(e["resource"]["resourceType"] for e in done["bundle"]["entry"])
    assert kinds(zipped) == kinds(plain) and zipped["referral_id"] == REFERRAL


@pytest.mark.parametrize("folder", ["03a-request-text-in-ccda", "03b-request-pdf-in-ccda"])
def test_without_a_referral_number_the_documents_own_is_used(folder):
    a = adapter()
    first = a.handle_inbound(document(folder))
    own = re.search(rb'<id root="([^"]+)"/>', document(folder))[1].decode()
    assert first["referral_id"] == own
    assert any("gives no referral number" in x and own in x for x in first["loss_notes"])
    assert a.handle_inbound(document(folder))["action"] == "already_received"


def test_the_version_set_names_a_document_through_its_corrections():
    a, text = adapter(), document("03a-request-text-in-ccda")
    in_set = text.replace(b"<recordTarget>", b'<setId root="2.999.77" extension="S-1"/><versionNumber value="1"/><recordTarget>', 1)
    corrected = re.sub(rb'<id root="[^"]+"/>', b'<id root="11111111-2222-4333-8444-555555555555"/>', in_set, count=1)
    assert a.handle_inbound(in_set)["referral_id"] == "S-1"
    again = a.handle_inbound(corrected)
    assert again["referral_id"] == "S-1" and any("takes the place" in x for x in again["loss_notes"])


def test_the_same_document_again_writes_nothing():
    a = adapter()
    a.handle_inbound(document("01-request-coded"))
    assert a.handle_inbound(document("01-request-coded"))["action"] == "already_received"
    assert a.handle_inbound(without_the_message("01-request-coded"))["action"] == "already_received"


@pytest.mark.parametrize("folder", ["06-interim-result", "07-outcome"])
def test_a_consultation_note_alone_is_refused(folder):
    a = adapter()
    with pytest.raises(ValueError, match="does not ask for a referral"):
        a.handle_inbound(document(folder))
    assert a.store.all() == []


def test_what_can_not_be_told_apart_is_refused():
    text = document("01-request-coded")
    act = re.search(rb'<entry><act classCode="PCPR".*?</act></entry>', text, re.S)[0]
    two = text.replace(act, act + act.replace(REFERRAL.encode(), b"REF-OTHER"))
    nobody = re.sub(rb'<id root="2.999.360.8.1.1" extension="KHC-0061142"/>', b"", text)
    for changed, why in ((two, "more than one referral"), (nobody, "who the patient is"), (b"<html/>", "not a C-CDA"), (b"<a", "not readable XML")):
        with pytest.raises(ValueError, match=why):
            adapter().handle_inbound(changed)


def test_a_file_that_only_a_person_can_read_needs_a_message():
    with pytest.raises(ValueError, match="no HL7 v2 message and no C-CDA"):
        adapter().handle_inbound(envelope("03c-request-plain-letter") | {"hl7v2": ""})


def test_another_patient_under_the_same_number_is_refused():
    a = adapter("01-request-coded")
    other = document("01-request-coded").replace(b"KHC-0061142", b"KHC-0000001").replace(b"<family>Brooks", b"<family>Other").replace(b'"19680912"', b'"19700101"')
    with pytest.raises(ValueError, match="different patients"):
        a.handle_inbound(other)


def test_after_an_accept_the_document_does_not_start_again():
    a = adapter()
    done = a.handle_inbound(document("01-request-coded"))
    task = of(done["bundle"], "Task")[0]
    answer = a.handle_task_event({**{k: v for k, v in task.items() if not k.startswith("_")}, "status": "accepted"})
    assert "ORC|" in str(answer) and REFERRAL in str(answer)
    changed = document("01-request-coded").replace(b"in more than three years", b"in more than four years")
    with pytest.raises(ValueError, match="already under way"):
        a.handle_inbound(changed)


def test_the_answer_is_a_real_package_to_the_practice_that_asked():
    a = adapter()
    a.codec = registry.create("codec", "xdm-zip")
    done = a.handle_inbound(document("01-request-coded"))
    assert any("Answers name this bridge's own" in x for x in done["loss_notes"])
    task = {k: v for k, v in of(done["bundle"], "Task")[0].items() if not k.startswith("_")}
    a.handle_task_event(task | {"status": "accepted"})
    read = registry.create("codec", "xdm-zip").unpack(a.outbound.sent[-1])
    msh, pid, orc = (next(x for x in re.split(r"[\r\n]+", read.hl7v2) if x.startswith(n)).split("|") for n in ("MSH", "PID", "ORC"))
    assert msh[5] == "The Kidney and Hypertension Center^2.999.360.8.1^ISO"
    assert pid[3].startswith("KHC-0061142^^^&2.999.360.8.1.1&ISO") and pid[5].startswith("Brooks^Angela") and pid[7] == "19680912"
    assert orc[2] == f"{REFERRAL}^^{ORDER_OID}^ISO"


def test_over_http(monkeypatch):
    from starlette.testclient import TestClient
    monkeypatch.setattr(app_module, "adapter", adapter())
    monkeypatch.setattr(app_module.settings, "inbound_token", "t")
    client, sign = TestClient(app_module.app), {"Authorization": "Bearer t"}
    send = lambda data, **kw: client.post("/360x/inbound", content=data, headers=kw.pop("headers", sign) | {"Content-Type": "application/xml"})
    assert send(document("01-request-coded"), headers={}).status_code == 401
    ok = send(b"\xef\xbb\xbf" + document("01-request-coded"))
    assert ok.status_code == 200 and ok.json()["referral_id"] == REFERRAL
    refused = send(document("07-outcome"))
    assert refused.status_code == 422 and "does not ask for a referral" in refused.json()["detail"]
