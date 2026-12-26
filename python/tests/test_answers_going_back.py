"""What the doctor reads in the answer: nothing undone reads as done, and nothing is left out in silence."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import pytest

from test_adapter import _adapter, _pcc55, _task

CDT = {"coding": [{"system": "http://www.ada.org/cdt", "code": "D7140"}], "text": "Extraction"}
PERIO = {"resourceType": "Observation", "status": "final", "_dental_perio": True, "code": {"text": "Suppuration"}}


def answer(*results: dict, status: str = "completed", patient: dict | None = None, more: dict | None = None, interim: bool = False) -> tuple[str, str, str]:
    """(the text that the doctor reads, the loss notes, the HL7 v2 message)"""
    a = _adapter()
    a.handle_inbound(_pcc55("REF-1001"))
    out = a.handle_task_event(_task(status) | (more or {}), result_resources=list(results), patient=patient, interim=interim)
    documents = out["packaged"]["documents"]
    text = " ".join(ET.fromstring(documents[0]["content"]).itertext()) if documents else ""
    return re.sub(r"\s+", " ", text), " ".join(out["loss_notes"]), out["packaged"]["hl7v2"]


def concept(text: str) -> dict:
    return {"text": text}


def state(code: str) -> dict:
    return {"coding": [{"code": code}]}


@pytest.mark.parametrize("status, said", [
    ("not-done", "NOT DONE: Extraction"), ("preparation", "PLANNED, NOT DONE YET: Extraction"), ("in-progress", "STARTED, NOT FINISHED: Extraction"),
    ("stopped", "STOPPED BEFORE THE END: Extraction"), ("on-hold", "ON HOLD: Extraction"), ("unknown", "UNKNOWN: Extraction")])
def test_what_was_not_done_never_reads_as_done(status, said):
    text, _, _ = answer({"resourceType": "Procedure", "status": status, "code": CDT, "statusReason": concept("Patient refused")})
    assert said in text and "reason: Patient refused" in text


def test_a_procedure_without_a_status_is_told():
    assert "does not say whether it was done" in answer({"resourceType": "Procedure", "code": CDT})[1]


@pytest.mark.parametrize("wrong", [
    {"resourceType": "Procedure", "status": "entered-in-error", "code": CDT},
    {"resourceType": "ClinicalImpression", "status": "entered-in-error", "summary": "No active infection"},
    {"resourceType": "Condition", "verificationStatus": state("entered-in-error"), "code": concept("Abscess")}])
def test_what_was_entered_in_error_is_not_sent(wrong):
    text, loss, _ = answer(wrong)
    assert not re.search("Extraction|infection|Abscess", text) and "entered in error: not sent" in loss


@pytest.mark.parametrize("resource, said", [
    ({"resourceType": "Condition", "clinicalStatus": state("active"), "code": concept("Abscess")}, "Problem: Abscess"),
    ({"resourceType": "Condition", "clinicalStatus": state("resolved"), "code": concept("Abscess")}, "Problem: RESOLVED: Abscess"),
    ({"resourceType": "Condition", "verificationStatus": state("refuted"), "code": concept("Abscess")}, "Problem: RULED OUT: Abscess"),
    ({"resourceType": "MedicationRequest", "status": "active", "medicationCodeableConcept": concept("Amoxicillin"), "dosageInstruction": [{"text": "500 mg, 3 times a day"}]},
     "Medication: Amoxicillin | dose: 500 mg, 3 times a day"),
    ({"resourceType": "MedicationRequest", "status": "stopped", "medicationCodeableConcept": concept("Clopidogrel")}, "Medication: STOPPED: Clopidogrel"),
    ({"resourceType": "MedicationRequest", "status": "active", "doNotPerform": True, "medicationCodeableConcept": concept("Ibuprofen")}, "DO NOT GIVE OR DO: Ibuprofen"),
    ({"resourceType": "AllergyIntolerance", "code": concept("Penicillin"), "reaction": [{"manifestation": [concept("Hives")], "severity": "severe"}]},
     "Allergy or intolerance: Penicillin | reaction: manifestation: Hives, severity: severe"),
    ({"resourceType": "DiagnosticReport", "status": "final", "code": concept("Oral evaluation"), "conclusion": "No infection found"}, "conclusion: No infection found"),
    ({"resourceType": "ServiceRequest", "status": "active", "code": concept("Biopsy")}, "Ordered or advised: Biopsy"),
    ({"resourceType": "Observation", "status": "final", "code": concept("Blood pressure"), "valueQuantity": {"value": 150, "unit": "mmHg"}}, "Finding: Blood pressure = 150 mmHg"),
    ({"resourceType": "CarePlan", "status": "revoked", "title": "Extract 14"}, "PLAN WITHDRAWN: Extract 14"),
    ({"resourceType": "Immunization", "status": "completed", "vaccineCode": concept("Tetanus")}, "Immunization: Tetanus")])
def test_every_kind_of_result_reaches_the_doctor(resource, said):
    text, loss, _ = answer(resource)
    assert said in text and "Referral completed." not in text, text


@pytest.mark.parametrize("value, said", [
    ({"valueBoolean": False}, "Suppuration = no"), ({"valueCodeableConcept": concept("Absent")}, "Suppuration = Absent"), ({"valueInteger": 0}, "Suppuration = 0"),
    ({"valueQuantity": {"value": 0, "unit": "mm"}}, "Suppuration = 0 mm"),
    ({"component": [{"code": concept("Mesial"), "valueQuantity": {"value": 5, "unit": "mm"}}, {"code": concept("Distal"), "valueBoolean": False}]}, "Mesial = 5 mm; Distal = no"),
    ({"dataAbsentReason": concept("Patient left")}, "Suppuration = not known (Patient left)"), ({}, "Suppuration = no value given")])
def test_a_finding_keeps_its_value(value, said):
    assert said in answer(PERIO | value)[0]


def test_the_details_of_a_procedure():
    text, loss, _ = answer({"resourceType": "Procedure", "status": "completed", "code": CDT, "performedDateTime": "2027-02-16", "outcome": concept("Healed"),
                            "note": [{"text": "Keep taking clopidogrel"}], "bodySite": [concept("14"), {"coding": [{"system": "urn:x", "code": "15"}]}],
                            "performer": [{"actor": {"reference": "Practitioner/1"}}]})
    assert all(x in text for x in ("tooth 14, code 15", "date: 2027-02-16", "outcome: Healed", "note: Keep taking clopidogrel")) and "not carried: performer" in loss


def test_what_cannot_be_carried_is_told():
    odd = PERIO | {"valueInteger": 1, "extension": [{"url": "http://example.org/tooth-surface", "valueCode": "M"}]}
    assert "tooth-surface" in answer(odd)[1]
    text, loss, _ = answer(PERIO | {"modifierExtension": [{"url": "http://example.org/not", "valueBoolean": True}]})
    assert "Suppuration" not in text and "changes its meaning" in loss
    _, loss, _ = answer({"resourceType": "DocumentReference", "status": "current", "description": "X-ray"}, {"resourceType": "Practitioner"})
    assert "has no file" in loss and "Practitioner" in loss
    text, loss, _ = answer({"resourceType": "Procedure", "status": "completed", "code": {"coding": CDT["coding"]}})
    assert "code D7140" in text


def test_an_answer_without_a_result_says_so():
    text, loss, _ = answer()
    assert "Referral completed." in text and "holds no result" in loss
    text, loss, _ = answer(status="in-progress", interim=True)
    assert "completed" not in text and "still open" in text and "holds no result" in loss


def test_the_answer_is_about_the_patient_of_the_referral():
    text, _, _ = answer(PERIO | {"valueBoolean": True})
    on_record = re.search(r"PID\|.*", answer()[2]).group(0).split("|")
    assert on_record[5].split("^")[0] in text                       # the bridge knows the name, also if it is not given again
    for wrong in ({"name": [{"family": "Smith", "given": ["Al"]}]}, {"identifier": [{"system": "urn:oid:2.16.840.1.113883.19.5", "value": "OTHER"}]}):
        with pytest.raises(ValueError, match="different patients"):
            answer(patient=wrong)
    with pytest.raises(ValueError, match="more than one patient"):
        answer(PERIO | {"subject": {"reference": "Patient/1"}}, PERIO | {"subject": {"reference": "https://x.example.org/Patient/2"}})


def test_why_a_referral_is_declined():
    def reason(said: dict | None) -> tuple[str, str]:
        _, loss, v2 = answer(status="rejected", more={"statusReason": said} if said else {})
        return v2, loss
    assert "without a reason" in reason(None)[1]
    assert "code no-chair" in reason({"coding": [{"code": "no-chair"}]})[0]
    assert "Other: Needs hospital dentistry" in reason({"coding": [{"display": "Other"}], "text": "Needs hospital dentistry"})[0]
    assert "Reason: Seen after the infusion" in answer(status="accepted", more={"statusReason": concept("Seen after the infusion")})[2]


def test_a_note_is_sent_once():
    assert answer(status="accepted", more={"note": [{"text": "Call us"}, {"text": "Call us"}]})[2].count("Call us") == 1


def test_a_character_that_xml_does_not_allow():
    assert "Healed well" in answer({"resourceType": "ClinicalImpression", "summary": "Healed\x0bwell"})[0]


def test_appointments():
    a = _adapter()
    a.handle_inbound(_pcc55("REF-1001"))
    book = lambda **kw: a.handle_appointment_event(**{"referral_id": "REF-1001", "event": "booked", "appointment_start": "2027-02-16T09:00:00-05:00"} | kw)
    with pytest.raises(ValueError, match="before it starts"):
        book(appointment_end="2027-02-16T08:00:00-05:00")
    v2 = book(provider="Dr. Samuel Okafor, DDS")["packaged"]["hl7v2"]
    assert "|^Dr. Samuel Okafor, DDS" in v2
    a.handle_task_event(_task("rejected"))
    for event in ("booked", "moved", "no-show"):
        with pytest.raises(ValueError, match="is closed"):
            book(event=event)
