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
    ({"resourceType": "MedicationStatement", "status": "active", "medicationCodeableConcept": concept("Clopidogrel")}, "Medication: Clopidogrel"),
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


def test_a_drug_that_stands_in_another_resource():
    drug = {"resourceType": "Medication", "id": "m3", "code": concept("Clopidogrel")}
    asked = {"resourceType": "MedicationRequest", "status": "stopped", "medicationReference": {"reference": "Medication/m3"}}
    for results in ((asked, drug), (asked | {"contained": [drug], "medicationReference": {"reference": "#m3"}},),
                    ({"resourceType": "Bundle", "entry": [{"resource": asked | {"medicationReference": {"reference": "urn:uuid:1"}}}, {"fullUrl": "urn:uuid:1", "resource": drug}]},)):
        text, loss, _ = answer(*results)
        assert "Medication: STOPPED: Clopidogrel" in text and text.count("Clopidogrel") == 1 and "no words" not in loss
    text, loss, _ = answer(drug)
    assert "Clopidogrel" not in text and "Not carried in the answer: Medication" in loss


def test_what_stands_inside_another_resource():
    inside = lambda n: {"resourceType": "Observation", "id": "1", "status": "final", "code": concept(f"Bleeding {n}"), "valueBoolean": True}
    text, _, _ = answer(*({"resourceType": "Procedure", "status": "completed", "code": CDT, "contained": [inside(n)], "reasonReference": [{"reference": "#1"}]} for n in (1, 2)))
    assert "Finding: Bleeding 1 = yes" in text and "Finding: Bleeding 2 = yes" in text and "reason: Bleeding 1" in text
    ruled_out = {"resourceType": "Condition", "id": "c", "verificationStatus": state("refuted"), "code": concept("Cancer")}
    assert "RULED OUT: Cancer" in answer({"resourceType": "Procedure", "status": "completed", "code": CDT, "reasonReference": [{"reference": "Condition/c"}]}, ruled_out)[0].split("|")[-1]


@pytest.mark.parametrize("element, value, said", [
    ("verificationStatus", {"coding": [{"system": "urn:local", "code": "L"}, {"code": "refuted"}]}, "RULED OUT: Cancer"),
    ("verificationStatus", {"text": "Refuted"}, "RULED OUT: Cancer"), ("verificationStatus", {"coding": [{"code": "x9", "display": "Doubtful"}]}, "STATUS DOUBTFUL: Cancer"),
    ("clinicalStatus", {"coding": [{"code": "L"}, {"code": "resolved"}]}, "RESOLVED: Cancer"), ("clinicalStatus", {"text": "resolved in 2020"}, "RESOLVED IN 2020: Cancer"),
    ("verificationStatus", {"coding": [{"code": "L"}, {"code": "entered-in-error"}]}, None), ("verificationStatus", {"text": "Entered in Error"}, None)])
def test_a_status_counts_wherever_it_stands(element, value, said):
    text, loss, _ = answer({"resourceType": "Condition", "code": concept("Cancer"), element: value})
    assert said in text if said else "Cancer" not in text and "entered in error" in loss


def test_a_result_about_somebody_else_is_refused():
    me = {"id": "p1", "name": [{"family": "Stonewright", "given": ["Wilma"]}]}
    about = lambda subject, **more: {"resourceType": "Condition", "code": concept("Abscess"), "subject": subject} | more
    for wrong in (about({"reference": "Patient/p2"}), about({"display": "Al Smith"}), about({"identifier": {"system": "urn:oid:2.16.840.1.113883.19.5", "value": "OTHER"}}),
                  about({"reference": "#x"}, contained=[{"resourceType": "Patient", "id": "x", "name": [{"family": "Smith"}]}])):
        with pytest.raises(ValueError, match="different patients"):
            answer(wrong, patient=me)
    for right in ("Patient/p1", "https://x.example.org/fhir/Patient/p1/_history/2"):
        assert "can not check" not in answer(about({"reference": right}), about({"reference": "Patient/p1"}), patient=me)[1]
    assert "can not check" in answer(about({"reference": "urn:uuid:7"}), about({"reference": "Patient/p1"}), patient=me)[1]


def test_a_range_with_one_end_and_a_period():
    assert "Suppuration = up to 7 mm" in answer(PERIO | {"valueRange": {"high": {"value": 7, "unit": "mm"}}})[0]
    assert "Suppuration = 5 mm or more" in answer(PERIO | {"valueRange": {"low": {"value": 5, "unit": "mm"}}})[0]
    assert "date: until 2027-01-01" in answer(PERIO | {"valueInteger": 1, "effectivePeriod": {"end": "2027-01-01"}})[0]


def test_a_report_as_a_file_is_attached_and_not_printed():
    pdf = "JVBERi0xLjQK" * 60
    report = {"resourceType": "DiagnosticReport", "status": "final", "code": concept("Oral evaluation"), "presentedForm": [{"contentType": "application/pdf", "data": pdf}]}
    text, _, _ = answer(report)
    assert "Report: Oral evaluation" in text and text.count(pdf) == 1 and "data:" not in text


def test_an_image_inside_another_resource_is_attached():
    image = {"resourceType": "DocumentReference", "id": "d", "content": [{"attachment": {"contentType": "image/png", "data": "iVBORw0KGgo=", "title": "Bitewing"}}]}
    assert "Bitewing" in answer({"resourceType": "Procedure", "status": "completed", "code": CDT, "contained": [image]})[0]


def test_the_small_print():
    text, loss, _ = answer({"resourceType": "MedicationRequest", "status": "active", "medicationCodeableConcept": concept("Ibuprofen"),
                            "dosageInstruction": [{"text": "1 daily", "modifierExtension": [{"url": "http://x.example.org/not", "valueBoolean": True}]}]})
    assert "Ibuprofen" not in text and "changes its meaning" in loss
    assert "ABNORMAL" in answer(PERIO | {"component": [{"code": concept("Mesial"), "valueInteger": 5, "interpretation": [concept("ABNORMAL")]}]})[0]
    assert "not carried: activity" in answer({"resourceType": "CarePlan", "status": "active", "description": "Recall", "activity": [{"reference": {"reference": "ServiceRequest/9"}}]})[1]
    assert "Not carried in the answer: List, Provenance" in answer({"resourceType": "List"}, {"resourceType": "Provenance"})[1]


def test_an_appointment_is_cancelled_with_a_new_time():
    a = _adapter()
    a.handle_inbound(_pcc55("REF-1001"))
    event = lambda **kw: a.handle_appointment_event(referral_id="REF-1001", **kw)
    event(event="booked", appointment_start="2027-02-16T09:00:00-05:00", appointment_end="2027-02-16T10:00:00-05:00")
    assert event(event="cancelled", appointment_start="2027-02-17T09:00:00-05:00")["event"] == "appointment-cancelled"


@pytest.mark.parametrize("wrong", [{"status": "entered-in-error"}, {"status": "final", "modifierExtension": [{"url": "http://x.example.org/not"}]},
                                   {"status": "current", "docStatus": "entered-in-error"}])
def test_a_file_is_held_back_like_its_text(wrong):
    file = {"contentType": "application/pdf", "data": "JVBERi0xLjQK", "title": "Wrong scan"}
    for resource in ({"resourceType": "DiagnosticReport", "code": concept("Wrong scan"), "presentedForm": [file]}, {"resourceType": "DocumentReference", "content": [{"attachment": file}]}):
        if "docStatus" in wrong and resource["resourceType"] == "DiagnosticReport":
            continue
        text, loss, _ = answer(resource | wrong)
        assert "JVBER" not in text and "Wrong scan" not in text and "not sent" in loss


def test_a_replaced_document_is_marked():
    text, loss, _ = answer({"resourceType": "DocumentReference", "status": "superseded", "content": [{"attachment": {"contentType": "image/png", "data": "iVBORw0KGgo=", "title": "Bitewing"}}]})
    assert "REPLACED BY A NEWER ONE: Bitewing" in text and "newer one" in loss


def test_another_display_name_does_not_stop_a_result_that_fits():
    me = {"id": "p1", "name": [{"family": "Stonewright", "given": ["Wilma"]}]}
    finding = lambda subject: PERIO | {"valueInteger": 1, "subject": subject}
    for name in ("Wilma Miller", "Wilma S.", "Al Smith"):
        assert "gives another name" in answer(finding({"reference": "Patient/p1", "display": name}), patient=me)[1]
    assert "another name" not in answer(finding({"reference": "Patient/p1", "display": "Dental patient"}), patient=me)[1]
    for nobody in ("Patient of record", "Patient (self)", "Unknown patient"):
        assert "another name" not in answer(finding({"display": nobody}))[1]
    with pytest.raises(ValueError, match="different patients"):
        answer(finding({"display": "Patient John Miller"}))
    for somebody in ("Miller,John", "John Miller DOB 1950-01-02", "MILLER^JOHN"):
        with pytest.raises(ValueError, match="different patients"):
            answer(finding({"display": somebody}))
    assert "gives another name" in answer(finding({"display": "Miller"}))[1]
    for number in ("MRN 12345", "Chart no. 55", "12345", "NHC-A12B7", "Chart NHC-A12B7", "KHC-0061142 / NHC-22", "Female, 58 years old"):
        assert "another name" not in answer(finding({"display": number}))[1]
    assert "about a Device" in answer(finding({"reference": "Device/1", "display": "Autoclave Two"}), patient=me)[1]
    with pytest.raises(ValueError, match="another name"):
        answer(finding({"display": "Al Smith"}), patient=me)


def test_the_doctor_reads_what_a_result_is_about():
    assert "NOT ABOUT THE PATIENT, BUT A RELATED PERSON: Suppuration" in answer(PERIO | {"valueInteger": 1, "subject": {"reference": "RelatedPerson/7"}})[0]
    with pytest.raises(ValueError, match="another name"):
        answer(PERIO | {"valueInteger": 1, "subject": {"display": "Patient Al Smith"}})


def test_a_second_file_of_a_document_is_told():
    file = {"attachment": {"contentType": "image/png", "data": "iVBORw0KGgo=", "title": "Bitewing"}}
    assert "has 2 files. Only the first is sent" in answer({"resourceType": "DocumentReference", "status": "current", "content": [file, file]})[1]


@pytest.mark.parametrize("display", ["Jose Munoz", "MUÑOZ, JOSÉ", "Jose Munoz 1970"])
def test_a_name_without_its_accents_is_the_same_name(display):
    from ode_adapter.engine import _about_the_same_patient
    on_record = {"name": [{"family": "Muñoz", "given": ["José"]}]}
    assert "another name" not in " ".join(_about_the_same_patient(None, on_record, [PERIO | {"valueInteger": 1, "subject": {"display": display}}]))
