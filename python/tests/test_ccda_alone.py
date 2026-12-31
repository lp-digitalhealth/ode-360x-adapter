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
from ode_adapter.document_request import DocumentRequest
from ode_adapter.xdm import InboundEnvelope, XdmDocument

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
    assert again["referral_id"] == "S-1" and any("takes the place of a document" in x for x in again["loss_notes"])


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
        DocumentRequest([XdmDocument("letter.txt", "text/plain", b"Dear Dr. Okafor")])


def test_another_patient_under_the_same_number_is_refused():
    a = adapter()
    a.handle_inbound(document("01-request-coded"))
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


# ---- what must not be taken for a new referral ------------------------------------------------------------

ACT = re.compile(rb'<entry><act classCode="PCPR".*?</act></entry>', re.S)


def act() -> bytes:
    return ACT.search(document("01-request-coded"))[0]


def documents(*files: bytes) -> InboundEnvelope:
    return InboundEnvelope("", "", "", "", "", "", [XdmDocument(f"{n}.xml", "text/xml", f) for n, f in enumerate(files)], documents_alone=True)


def request_of(*files: bytes) -> DocumentRequest:
    return DocumentRequest(documents(*files).documents)


def test_an_answer_that_repeats_the_referral_is_not_a_new_one():
    note = document("07-outcome")
    with_act = note.replace(b"</text></section>", b"</text>" + act() + b"</section>", 1)
    assert with_act != note
    a = adapter("01-request-coded")
    before = a.store.all()
    with pytest.raises(ValueError, match="does not ask for a referral"):
        a.handle_inbound(with_act)
    assert a.store.all() == before


def test_a_document_can_not_take_over_the_dentists_own_referral():
    a = adapter()
    a.handle_inbound(document("01-request-coded"))
    ep = a.store.get(REFERRAL, ORDER_OID)
    ep.initiated_by = "dental"
    a.store.save(ep)
    with pytest.raises(ValueError, match="was placed by this practice"):
        a.handle_inbound(document("01-request-coded"))


def test_after_its_order_the_document_changes_nothing():
    a = adapter("01-request-coded")
    before = a.store.get(REFERRAL, ORDER_OID)
    assert a.handle_inbound(document("01-request-coded"))["action"] == "already_received"
    with pytest.raises(ValueError, match="came with an HL7 v2 order before"):
        a.handle_inbound(document("01-request-coded").replace(b"in more than three years", b"in more than four years"))
    after = a.store.get(REFERRAL, ORDER_OID)
    assert (after.context, after.task_id, after.sender_direct_address) == (before.context, before.task_id, "kidney@x")


def test_the_order_after_the_document_adds_the_date():
    a = adapter()
    a.handle_inbound(document("01-request-coded"))
    done = a.handle_inbound(envelope("01-request-coded"))
    assert of(done["bundle"], "ServiceRequest")[0]["occurrencePeriod"] == {"end": "2027-02-16"}


@pytest.mark.parametrize("mime", [b"text/plain", b"application/edi-hl7", b"application/octet-stream"])
def test_a_message_under_another_name_is_not_a_missing_one(mime):
    renamed = repack("01-request-coded", lambda name, data: data.replace(b"x-application/hl7-v2+er7", mime) if name.endswith("METADATA.XML") else data)
    with pytest.raises(ValueError, match="does not call"):
        adapter().handle_inbound(renamed)


def test_the_type_of_the_message_in_capitals_is_the_same_type():
    capitals = repack("01-request-coded", lambda name, data: data.replace(b"hl7-v2+er7", b"HL7-V2+ER7") if name.endswith("METADATA.XML") else data)
    assert not any("without an HL7 v2 order" in x for x in adapter().handle_inbound(capitals)["loss_notes"])


def test_an_envelope_that_lost_its_message_is_refused():
    for lost in ("", None):
        with pytest.raises((ValueError, TypeError, AttributeError)):
            adapter().handle_inbound(envelope("01-request-coded") | {"hl7v2": lost})


def repack(folder: str, change) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(package(folder))) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            new.writestr(name, change(name, old.read(name)))
    return out.getvalue()


@pytest.mark.parametrize("old, new", [(b'moodCode="INT"', b'moodCode="EVN"'), (b'<statusCode code="active"/>', b'<statusCode code="completed"/>'),
                                      (b'<act classCode="PCPR"', b'<act negationInd="true" classCode="PCPR"'),
                                      (b'<act classCode="PCPR"', b'<act negationInd="1" classCode="PCPR"')])
def test_a_referral_that_is_only_mentioned_gives_no_number(old, new):
    mentioned = act().replace(old, new, 1).replace(REFERRAL.encode(), b"CARDIO-9")
    assert mentioned != act().replace(REFERRAL.encode(), b"CARDIO-9")
    text = document("01-request-coded")
    assert request_of(text.replace(act(), act() + mentioned)).referral_id == REFERRAL
    only = request_of(text.replace(act(), mentioned))
    assert only.referral_id != "CARDIO-9" and any("gives no referral number" in x for x in only.told)
    summary = text.replace(b'code="57133-1"', b'code="34133-9"', 1).replace(b"22.1.14", b"22.1.2").replace(act(), mentioned)
    with pytest.raises(ValueError, match="does not ask for a referral"):
        request_of(summary)


def test_a_number_that_says_it_is_unknown_is_none():
    text = document("01-request-coded")
    unknown = text.replace(b'<id root="2.999.360.8.1.2" extension="REF-2027-008"/>', b'<id root="2.16.840.1.113883.4.6" extension="N/A" nullFlavor="UNK"/>')
    assert any("gives no referral number" in x for x in request_of(unknown).told)
    patient = b'<id root="2.999.360.8.1.1" extension="KHC-0061142"/>'
    also = text.replace(patient, b'<id root="2.999.5" extension="UNKNOWN" nullFlavor="UNK"/><id root="2.16.840.1.113883.4.1" extension="999-88-7777"/>' + patient)
    pid = request_of(also).patient
    assert "UNKNOWN" not in pid and "7777" not in pid and "KHC-0061142" in pid
    practice = text.replace(b'<representedOrganization><id root="2.999.360.8.1"/>', b'<representedOrganization><id root="2.16.840.1.113883.4.6" nullFlavor="UNK"/>', 1)
    assert practice != text and request_of(practice).sender.oid == ""


def test_a_device_or_a_copy_is_not_who_asks_or_who_is_asked():
    text = document("01-request-coded")
    device = (b'<author><time value="20270202"/><assignedAuthor><id root="1.2.3"/><assignedAuthoringDevice><softwareName>Records</softwareName></assignedAuthoringDevice>'
              b'<representedOrganization><id root="1.2.3"/><name>A Vendor</name></representedOrganization></assignedAuthor></author>')
    copy = (b'<informationRecipient typeCode="TRC"><intendedRecipient><receivedOrganization><id root="2.999.70"/><name>Family Doctors</name></receivedOrganization>'
            b'</intendedRecipient></informationRecipient>')
    changed = text.replace(b"<author>", device + b"<author>", 1).replace(b"<informationRecipient>", copy + b"<informationRecipient>", 1)
    got = request_of(changed)
    assert (got.sender.name, got.orderer.family, got.receiver.name) == ("The Kidney and Hypertension Center", "Voss", "Northside Health Center")
    bundle = adapter().handle_inbound(changed)["bundle"]
    names = {o["name"] for o in of(bundle, "Organization")}
    assert names == {"The Kidney and Hypertension Center", "Northside Health Center"} and "requester" in of(bundle, "ServiceRequest")[0]


def test_several_documents_are_asked_together():
    note, summary = document("03b-request-pdf-in-ccda"), document("01-request-coded").replace(b'code="57133-1"', b'code="34133-9"', 1).replace(act(), b"")
    a = adapter()
    a.codec.unpack = lambda raw: documents(note, summary)
    done = a.handle_inbound({})
    assert done["event"] == "request" and len(of(done["bundle"], "Condition")) == 5 and len(of(done["bundle"], "DocumentReference")) >= 2
    one = document("01-request-coded")
    assert request_of(one.replace(act(), b""), one).referral_id == REFERRAL
    with pytest.raises(ValueError, match="more than one referral"):
        request_of(one, one.replace(REFERRAL.encode(), b"REF-2"))


def test_two_patients_are_refused():
    text = document("01-request-coded")
    target = re.search(rb"<recordTarget>.*?</recordTarget>", text, re.S)[0]
    with pytest.raises(ValueError, match="more than one patient"):
        request_of(text.replace(target, target + target.replace(b"KHC-0061142", b"KHC-222")))


def test_a_document_in_utf_16():
    text = document("01-request-coded").decode("utf-8").replace('encoding="UTF-8"', 'encoding="UTF-16"')
    assert adapter().handle_inbound(text.encode("utf-16"))["referral_id"] == REFERRAL


def plan() -> bytes:
    """A summary whose plan has an open referral to somebody else."""
    text = document("01-request-coded").replace(act(), b"").replace(b'code="57133-1"', b'code="34133-9"', 1).replace(b"22.1.14", b"22.1.2")
    return text.replace(b"</structuredBody>", b'<component><section><code code="18776-5" codeSystem="2.16.840.1.113883.6.1"/><title>Plan</title><text>Cardiology</text>'
                        + act().replace(REFERRAL.encode(), b"CARDIO-9") + b"</section></component></structuredBody>")


def test_a_referral_to_somebody_else_in_a_plan_is_not_the_dentists():
    assert b"CARDIO-9" in plan()
    with pytest.raises(ValueError, match="does not ask for a referral"):
        request_of(plan())
    assert request_of(document("01-request-coded"), plan()).referral_id == REFERRAL
    beside = request_of(document("03b-request-pdf-in-ccda"), plan())
    assert beside.main == 0 and "CARDIO" not in beside.referral_id and any("gives no referral number" in x for x in beside.told)


def test_an_author_that_is_only_a_device_still_names_the_practice():
    text = document("01-request-coded")
    person = re.search(rb"<assignedPerson>.*?</assignedPerson>", text[text.index(b"<author>"):], re.S)[0]
    changed = text.replace(person, b"<assignedAuthoringDevice><softwareName>Records</softwareName></assignedAuthoringDevice>", 1)
    assert changed != text
    a = adapter()
    bundle = a.handle_inbound(changed)["bundle"]
    assert "The Kidney and Hypertension Center" in {o["name"] for o in of(bundle, "Organization")}
    assert a.store.get(REFERRAL, ORDER_OID).context.initiator.oid == "2.999.360.8.1"


def test_the_code_of_a_specialty_is_still_a_referral_or_a_consultation():
    dental = document("01-request-coded").replace(b'code="57133-1"', b'code="57134-9"', 1).replace(act(), b"")
    assert request_of(dental).patient
    answer = document("07-outcome").replace(b'code="11488-4"', b'code="34099-2"', 1)
    reason = document("01-request-coded")
    section = next(s for s in re.findall(rb"<component>\s*<section.*?</section>\s*</component>", reason, re.S) if b"42349-1" in s and act() in s)
    with pytest.raises(ValueError, match="does not ask for a referral"):
        request_of(answer.replace(b"</structuredBody>", section + b"</structuredBody>"))


def test_a_corrected_file_keeps_the_addresses():
    a = adapter()
    a.handle_inbound(document("01-request-coded"))
    ep = a.store.get(REFERRAL, ORDER_OID)
    ep.sender_direct_address, ep.recipient_direct_address = "kidney@x", "dental@y"
    a.store.save(ep)
    a.handle_inbound(document("01-request-coded").replace(b"in more than three years", b"in more than four years"))
    ep = a.store.get(REFERRAL, ORDER_OID)
    assert (ep.sender_direct_address, ep.recipient_direct_address) == ("kidney@x", "dental@y")
