"""Requests that are valid and unlike the reference ones: what the audit of sprint 4 found.

A wrong answer here is a clinical one: a stopped drug shown as current, a reaction that vanishes,
two patients in one file. The reference messages (test_request_to_fhir.py) have none of these.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re

import pytest
from fastapi.testclient import TestClient

from kidney import REFERRAL, adapter, envelope, need_messages, raw
from ode_adapter import app as app_module, registry
from ode_adapter.hl7v2 import Provider, is_npi
from ode_adapter.request_to_fhir import transform_request
from ode_adapter.xdm import XdmDocument
from test_request_to_fhir import CDA, codes, every, note, one, words

SNOMED = "2.16.840.1.113883.6.96"
ASTHMA = f'code="195967001" codeSystem="{SNOMED}"'


def status(resource: dict, element: str = "clinicalStatus") -> str:
    return resource[element]["coding"][0]["code"]


def problem(when: str = "", *, attributes: str = "", inner: str = "", code: str = "55607006", text: str = "Asthma") -> tuple[dict, list[str]]:
    return note("11450-4", f'<list><item ID="p1">{text}</item></list>',
                f'<entry><act><entryRelationship><observation {attributes}><code code="{code}"/><text><reference value="#p1"/></text>'
                f'<effectiveTime>{when}</effectiveTime><value xsi:type="CD" {ASTHMA}/>{inner}</observation></entryRelationship></act></entry>')


def drug(more: str = "", *, attributes: str = "", text: str = '<list><item ID="m1">Warfarin</item></list>',
         product: str = '<code code="11289" codeSystem="2.16.840.1.113883.6.88"/>') -> tuple[dict, list[str]]:
    return note("10160-0", text, f'<entry><substanceAdministration {attributes}><text><reference value="#m1"/></text>'
                f'<statusCode code="active"/>{more}<consumable><manufacturedProduct><manufacturedMaterial>{product}'
                '</manufacturedMaterial></manufacturedProduct></consumable></substanceAdministration></entry>')


def allergy(when: str = "", *, attributes: str = "", text: str = '<list><item ID="a1">Penicillin</item></list>',
            entity: str = f'<code code="764146007" codeSystem="{SNOMED}"/>', more: str = "") -> tuple[dict, list[str]]:
    return note("48765-2", text, f'<entry><act><entryRelationship><observation {attributes}><text><reference value="#a1"/></text>'
                f'<effectiveTime>{when}</effectiveTime><value xsi:type="CD" code="416098002" codeSystem="{SNOMED}"/>'
                f'<participant><participantRole><playingEntity>{entity}</playingEntity></participantRole></participant>{more}'
                '</observation></entryRelationship></act></entry>')


# --------------------------------------- what HL7's C-CDA on FHIR guide has a place for
def inner(kind: str, code: str, value: str = "", *, link: str = "SUBJ", text: str = "", more: str = "", attributes: str = "") -> str:
    return (f'<entryRelationship typeCode="{link}"><{kind} {attributes}><code code="{code}"/>' + (f"<text>{text}</text>" if text else "")
            + (f'<value xsi:type="CD" {value}/>' if value else "") + more + f"</{kind}></entryRelationship>")


def snomed(code: str, name: str = "") -> str:
    return f'code="{code}" codeSystem="{SNOMED}" displayName="{name}"'


def author(npi: str = "", name: str = "", time: str = "20240105", number: str = "") -> str:
    who = (f'<id root="2.16.840.1.113883.4.6" extension="{npi}"/>' if npi else "") + (f'<id root="2.999.7" extension="{number}"/>' if number else "") + (
        f"<assignedPerson><name><given>A</given><family>{name}</family></name></assignedPerson>" if name else "")
    return f'<author><time value="{time}"/><assignedAuthor>{who}</assignedAuthor></author>'


def hives(severity: str = "", attributes: str = "") -> str:
    return inner("observation", "ASSERTION", snomed("247472004", "Hives"), link="MFST", attributes=attributes, more=severity)


def person(bundle: dict, reference: dict) -> dict:
    found = next(e["resource"] for e in bundle["entry"] if e["fullUrl"] == reference["reference"])
    return found if found["resourceType"] == "Practitioner" else person(bundle, found["practitioner"])


@pytest.mark.parametrize("code, expected", [("73425007", "inactive"), ("413322009", "resolved"), ("55561003", "active")])
def test_the_status_of_an_allergy_is_read(code, expected):
    b, loss = allergy(more=inner("observation", "33999-4", snomed(code)))
    assert status(one(b, "AllergyIntolerance")) == expected
    assert "does not read" not in " ".join(loss)


def test_an_allergy_status_that_is_not_known_is_reported():
    b, loss = allergy(more=inner("observation", "33999-4", snomed("1234", "Dormant")))
    assert status(one(b, "AllergyIntolerance")) == "active" and "Dormant" in " ".join(loss)


@pytest.mark.parametrize("make, kind", [(allergy, "AllergyIntolerance"), (problem, "Condition")])
def test_a_concern_that_is_closed_is_not_shown_as_active(make, kind, monkeypatch):
    import test_request_to_fhir as t
    real = t.transform_request
    monkeypatch.setattr(t, "transform_request", lambda docs, **k: real(
        [XdmDocument(d.id, d.mime_type, d.content.replace("<act>", '<act><statusCode code="completed"/>')) for d in docs], **k))
    b, loss = make()
    assert status(one(b, kind)) == "inactive" and "Check with the sender" in " ".join(loss)


@pytest.mark.parametrize("on_reaction, on_allergy, expected", [("24484000", "", "severe"), ("", "6736007", "moderate"), ("255604002", "24484000", "mild")])
def test_severity(on_reaction, on_allergy, expected):
    sev = lambda c: inner("observation", "SEV", snomed(c)) if c else ""
    b, loss = allergy(more=hives(sev(on_reaction)) + sev(on_allergy))
    assert one(b, "AllergyIntolerance")["reaction"][0]["severity"] == expected
    assert "does not read" not in " ".join(loss)


def test_a_severity_without_a_fhir_code_or_without_a_reaction_is_kept_in_words():
    fatal = inner("observation", "SEV", snomed("399166001", "Fatal"))
    a = one(allergy(more=hives(fatal))[0], "AllergyIntolerance")
    assert "severity" not in a["reaction"][0] and "Fatal" in json.dumps(a["note"])
    assert "Severe" in json.dumps(one(allergy(more=inner("observation", "SEV", snomed("24484000", "Severe")))[0], "AllergyIntolerance")["note"])


def test_each_reaction_keeps_its_own_severity_and_one_that_did_not_happen_is_left_out():
    rash = inner("observation", "ASSERTION", snomed("271807003", "Rash"), link="MFST", more=inner("observation", "SEV", snomed("255604002")))
    b, loss = allergy(more=hives(inner("observation", "SEV", snomed("24484000"))) + rash)
    assert [(r["manifestation"][0]["text"], r["severity"]) for r in one(b, "AllergyIntolerance")["reaction"]] == [("Hives", "severe"), ("Rash", "mild")]
    b, loss = allergy(more=hives(attributes='negationInd="true"'))
    assert "reaction" not in one(b, "AllergyIntolerance") and "Hives" in " ".join(loss)


@pytest.mark.parametrize("code, expected", [("CRITH", "high"), ("CRITL", "low"), ("CRITU", "unable-to-assess")])
def test_criticality_type_and_category(code, expected):
    a = one(allergy(more=inner("observation", "82606-5", f'code="{code}"'))[0], "AllergyIntolerance")
    assert (a["criticality"], a["type"], a["category"]) == (expected, "allergy", ["medication"])


def test_what_a_drug_is_for_and_how_to_take_it():
    b, loss = drug(inner("observation", "ASSERTION", snomed("49436004", "Atrial fibrillation"), link="RSON")
                   + inner("substanceAdministration", "76662-6", text="One tablet with food")
                   + inner("act", "171044003", text="Stop before surgery", attributes='classCode="ACT"')
                   + '<precondition><criterion><value xsi:type="CD" ' + snomed("25064002", "Headache") + "/></criterion></precondition>"
                   + '<doseQuantity value="5" unit="mg"/>')
    m = one(b, "MedicationRequest")
    how = m["dosageInstruction"][0]
    assert m["reasonCode"][0]["text"] == "Atrial fibrillation"
    assert (how["text"], how["patientInstruction"]) == ("One tablet with food", "Stop before surgery")
    assert how["asNeededCodeableConcept"]["text"] == "Headache" and how["doseAndRate"][0]["doseQuantity"]["value"] == 5
    assert "does not read" not in " ".join(loss)


def test_who_recorded_an_entry_and_its_number():
    more = '<id root="2.999.5" extension="77"/>' + author("2199999907", "First", "20230101") + author("2199999915", "Last", "20240105")
    for b, kind in ((problem(inner=more)[0], "Condition"), (allergy(more=more)[0], "AllergyIntolerance")):
        r = one(b, kind)
        assert r["identifier"] == [{"system": "urn:oid:2.999.5", "value": "77"}]
        assert r["recordedDate"] == "2023-01-01"                       # HL7: the first time, the last author
        assert person(b, r["recorder"])["name"][0]["family"] == "Last"


def test_who_wrote_a_list_is_not_called_the_prescriber():
    m = one(drug(author("2199999915", "Lister"))[0], "MedicationRequest")
    assert "requester" not in m and "authoredOn" not in m and "2024-01-05" in json.dumps(m["note"]) and m["recorder"]
    m = one(drug(author("2199999915", "Prescriber"), attributes='moodCode="INT"')[0], "MedicationRequest")
    assert m["requester"] and m["authoredOn"] == "2024-01-05" and "recorder" not in m


def supply(*authors: str, more: str = "", state: str = "completed", mood: str = "INT") -> str:
    return (f'<entryRelationship typeCode="REFR"><supply classCode="SPLY" moodCode="{mood}"><id root="2.999.6"/><statusCode code="{state}"/>'
            f'{more}{"".join(authors)}</supply></entryRelationship>')


def test_the_prescriber_of_a_drug_on_a_list_is_carried():
    lister, wrote = author("2199999915", "Lister"), author("2199999907", "Prescriber", "20230101")
    b, loss = drug(lister + supply(wrote))
    m = one(b, "MedicationRequest")
    assert person(b, m["requester"])["name"][0]["family"] == "Prescriber" and m["authoredOn"] == "2023-01-01"
    assert person(b, m["recorder"])["name"][0]["family"] == "Lister" and "does not read" not in " ".join(loss)
    # The rest of the order is still told.
    b, loss = drug(lister + supply(wrote, more='<repeatNumber value="2"/>'))
    assert one(b, "MedicationRequest")["requester"] and "times 2" in " ".join(loss)


@pytest.mark.parametrize("orders", [
    supply(author("2199999907", "One", "20230101")) + supply(author("2199999915", "Two", "20240101")),
    supply(author("2199999907", "One"), state="nullified"), supply(author("2199999907", "One"), state="aborted"),
    supply(author("2199999907", "One"), mood="EVN"), supply(author(name="No Number", number="9")),
    supply(author("2199999907", "One"), author("2199999915", "Two"))])
def test_a_prescriber_in_doubt_is_told_and_not_carried(orders):
    b, loss = drug(orders)
    assert "requester" not in one(b, "MedicationRequest") and "authoredOn" not in one(b, "MedicationRequest")
    assert "does not read (supply" in " ".join(loss)


@pytest.mark.parametrize("npi, carried", [("2900000219", True), ("2900000218", False)])
def test_the_own_npi_of_the_practice(npi, carried):
    """Beside its other number, on the author of a referral."""
    need_messages()
    env = envelope("01-request-coded")
    cda = base64.b64decode(env["documents"][0]["content"]).decode()
    cda, n = re.subn(r"(<representedOrganization><id root=[^>]*/>)(<id [^>]*/>)?", rf'\1<id root="2.16.840.1.113883.4.6" extension="{npi}"/>', cda)
    assert n
    env["documents"][0]["content"] = base64.b64encode(cda.encode()).decode()
    result = adapter().handle_inbound(env)
    found = [i["value"] for o in every(result["bundle"], "Organization") for i in o.get("identifier", []) if i["system"].endswith("us-npi")]
    assert set(found) == ({npi} if carried else set())
    assert (f"{npi} is not a valid NPI" in " ".join(result["loss_notes"])) != carried


def test_a_dose_has_the_senders_whole_line_beside_it():
    b, _ = drug('<doseQuantity value="5" unit="mg"/>', text='<list><item ID="m1"><content ID="n1">Warfarin</content> (dose 5 mg)</item></list>',
                product='<code code="11289" codeSystem="2.16.840.1.113883.6.88"><originalText><reference value="#n1"/></originalText></code>')
    m = one(b, "MedicationRequest")
    assert m["medicationCodeableConcept"]["text"] == "Warfarin" and m["dosageInstruction"][0]["text"] == "Warfarin (dose 5 mg)"


def test_an_author_given_only_by_number_is_found_by_it():
    b, loss = problem(inner=author(number="9", time="20230101") + inner("act", "1", more=author(name="Elsewhere", number="9")))
    assert person(b, one(b, "Condition")["recorder"])["name"][0]["family"] == "Elsewhere"
    b, loss = problem(inner=author(number="9"))
    assert "recorder" not in one(b, "Condition") and "who recorded this" in " ".join(loss)


def test_a_comment_is_kept_and_anything_else_is_named():
    said = inner("act", "48767-8", text="Ask about the inhaler") + inner("observation", "445518008", snomed("1", "Age at onset"))
    b, loss = problem(inner=said)
    assert "Ask about the inhaler" in json.dumps(one(b, "Condition")["note"])
    assert "Asthma: the entry says more that the bridge does not read" in " ".join(loss)
    _, loss = drug('<maxDoseQuantity><numerator value="4"/></maxDoseQuantity>')
    assert "highest dose" in " ".join(loss)


# ------------------------------------------------- what an independent review found in that
def dated(make, day: str, monkeypatch, **k):
    """The same note, written at this time."""
    import test_request_to_fhir as t
    monkeypatch.setattr(t, "CDA", t.CDA.replace("<recordTarget>", f'<effectiveTime value="{day}"/><recordTarget>'))
    return make(**k)


@pytest.mark.parametrize("day", ["20240105", "202401051200", "20240105120000-0500"])
def test_an_end_date_that_has_not_come_is_not_over_whatever_the_form_of_the_time(day, monkeypatch):
    for make, kind in ((allergy, "AllergyIntolerance"), (problem, "Condition")):
        for high, expected in (("20991231", "active"), ("20231231", "resolved")):
            assert status(one(dated(make, day, monkeypatch, when=f'<high value="{high}"/>')[0], kind)) == expected
        monkeypatch.undo()
    b, _ = dated(drug, day, monkeypatch, more='<effectiveTime><high value="20991231"/></effectiveTime>')
    assert one(b, "MedicationRequest")["status"] == "active"


def test_a_completed_prescription_is_not_always_a_finished_drug():
    def completed(more=""):
        return note("10160-0", '<list><item ID="m1">Warfarin</item></list>', '<entry><substanceAdministration><text><reference value="#m1"/></text>'
                    f'<statusCode code="completed"/>{more}<consumable><manufacturedProduct><manufacturedMaterial><code code="11289" '
                    'codeSystem="2.16.840.1.113883.6.88"/></manufacturedMaterial></manufacturedProduct></consumable></substanceAdministration></entry>')
    b, loss = completed('<effectiveTime><high value="20991231"/></effectiveTime>')
    assert one(b, "MedicationRequest")["status"] == "active" and "Check with the sender" in " ".join(loss)
    b, loss = completed()
    assert one(b, "MedicationRequest")["status"] == "completed" and "Check with the sender" in " ".join(loss)
    b, loss = completed('<effectiveTime><high value="20200101"/></effectiveTime>')
    assert one(b, "MedicationRequest")["status"] == "completed" and "Check with" not in " ".join(loss)


@pytest.mark.parametrize("loinc, tag", [("11450-4", "observation"), ("48765-2", "observation"), ("10160-0", "substanceAdministration")])
def test_a_record_that_was_a_mistake_is_not_carried(loinc, tag):
    inside = (f'<value xsi:type="CD" {ASTHMA}/>' if tag == "observation" else
              f"<consumable><manufacturedProduct><manufacturedMaterial><code {ASTHMA}/></manufacturedMaterial></manufacturedProduct></consumable>")
    b, loss = note(loinc, '<list><item ID="x">Wrong one</item></list>', f'<entry><act><statusCode code="nullified"/><entryRelationship><{tag}>'
                   f'<text><reference value="#x"/></text>{inside}</{tag}></entryRelationship></act></entry>')
    assert not every(b, "Condition") + every(b, "AllergyIntolerance") + every(b, "MedicationRequest")
    assert "Wrong one: the sender marked this record as a mistake" in " ".join(loss)


def test_a_severe_allergy_stays_severe_when_the_reaction_says_nothing_or_less():
    severe = inner("observation", "SEV", snomed("24484000", "Severe"))
    a = one(allergy(more=hives(inner("observation", "SEV", 'nullFlavor="UNK"')) + severe)[0], "AllergyIntolerance")
    assert a["reaction"][0]["severity"] == "severe" and "SEV" not in json.dumps(a.get("note", []))
    a = one(allergy(more=hives(inner("observation", "SEV", snomed("255604002"))) + severe)[0], "AllergyIntolerance")
    assert a["reaction"][0]["severity"] == "mild" and "Severe" in json.dumps(a["note"])


@pytest.mark.parametrize("number", ["9999999999", "2199999907"])
def test_two_people_with_one_number_stay_two(number, monkeypatch):
    import test_request_to_fhir as t
    monkeypatch.setattr(t, "CDA", t.CDA.replace("<component><structuredBody>", author(number, "Writer") + "<component><structuredBody>", 1))
    b, _ = problem(inner=author(number, "Other"))
    assert person(b, one(b, "Condition")["recorder"])["name"][0]["family"] == "Other"
    b, _ = problem(inner=author(number, "Writer"))
    assert len(every(b, "Practitioner")) == 1


@pytest.mark.parametrize("loinc, kind", [("11450-4", "Condition"), ("48765-2", "AllergyIntolerance")])
def test_a_priority_is_not_a_diagnosis(loinc, kind):
    b, loss = note(loinc, '<list><item ID="p1">Asthma</item></list>', f'<entry><act><entryRelationship typeCode="SUBJ"><observation>'
                   f'<text><reference value="#p1"/></text><value xsi:type="CD" {ASTHMA}/></observation></entryRelationship>'
                   + inner("observation", "225773000", snomed("394849002", "High priority"), link="REFR") + "</act></entry>")
    assert one(b, kind)["code"]["text"] == "Asthma" and "High priority" in " ".join(loss)


def test_dose_and_timing():
    how = lambda more: one(drug(more)[0], "MedicationRequest")["dosageInstruction"][0]
    assert how('<doseQuantity><low value="1"/><high value="2"/></doseQuantity>')["doseAndRate"] == [{"doseRange": {"low": {"value": 1}, "high": {"value": 2}}}]
    r = how('<effectiveTime><period><low value="4" unit="h"/><high value="6" unit="h"/></period></effectiveTime>')["timing"]["repeat"]
    assert (r["period"], r["periodMax"], r["periodUnit"]) == (4, 6, "h")
    assert how('<effectiveTime><event code="HS"/></effectiveTime>')["timing"]["repeat"]["when"] == ["HS"]
    assert how('<effectiveTime value="20240105"/>')["timing"]["event"] == ["2024-01-05"]


def test_directions_reasons_and_denied_statements():
    sig = lambda t, a="": inner("substanceAdministration", "76662-6", text=t, attributes=a)
    m = one(drug(sig("5 mg Monday") + sig("2.5 mg other days"))[0], "MedicationRequest")
    assert m["dosageInstruction"][0]["text"] == "5 mg Monday\n2.5 mg other days"
    need = lambda name: f'<precondition><criterion><code code="ASSERTION" displayName="Assertion"/><value xsi:type="CD" {name}/></criterion></precondition>'
    how = one(drug(need(snomed("1", "Headache")) + need(snomed("2", "Fever")))[0], "MedicationRequest")["dosageInstruction"][0]
    assert how["asNeededCodeableConcept"] == {"text": "Headache; Fever"}
    assert one(drug(need('nullFlavor="UNK"'))[0], "MedicationRequest")["dosageInstruction"][0] == {"asNeededBoolean": True}
    b, loss = drug(sig("Take with food", 'negationInd="true"'))
    assert "dosageInstruction" not in one(b, "MedicationRequest") and "denied: " in " ".join(loss)
    b, loss = allergy(more=inner("observation", "33999-4", snomed("73425007", "Inactive"), attributes='negationInd="true"')
                      + hives(attributes='negationInd="true"'))
    assert status(one(b, "AllergyIntolerance")) == "active" and "denied: Hives" in " ".join(loss)


# ------------------------------------------------- the second look
@pytest.mark.parametrize("loinc, kind", [("11450-4", "Condition"), ("48765-2", "AllergyIntolerance")])
@pytest.mark.parametrize("attributes, when", [('negationInd="true"', ""), ("", '<high value="20100101"/>')])
def test_an_unusual_link_does_not_bring_a_fact_back(loinc, kind, attributes, when):
    b, _ = note(loinc, '<list><item ID="p1">Penicillin</item></list>', f'<entry><act><entryRelationship typeCode="REFR"><observation {attributes}>'
                f'<text><reference value="#p1"/></text><effectiveTime>{when}</effectiveTime><value xsi:type="CD" {ASTHMA}/></observation></entryRelationship></act></entry>')
    r = one(b, kind)
    if when:
        assert status(r) == "resolved"
    else:
        assert "refuted" in json.dumps(r) or r["code"] == {"text": "No allergy to Penicillin"}


def test_a_section_with_only_remarks_makes_no_diagnosis_of_its_text():
    b, loss = note("11450-4", '<list><item ID="p1">High priority</item></list>',
                   "<entry><act>" + inner("observation", "225773000", snomed("394849002", "High priority")) + "</act></entry>")
    assert not every(b, "Condition") and "High priority" in words(b)


@pytest.mark.parametrize("main, other, people", [
    ("<given>Ann</given><family>Smith</family>", "<given>Ann</given><given>Q</given><family>Smith</family>", 1),
    ("Dr. Ann Smith", "<given>Ann</given><family>Smith</family>", 1), ("Dr. Jane Roe", "Dr. Bob Wrong", 2),
    ("<given>Ann</given><family>Smith</family>", "<given>Bob</given><family>Smith</family>", 2)])
@pytest.mark.parametrize("number", ["2199999907", ""])
def test_who_is_who(main, other, people, number, monkeypatch):
    import test_request_to_fhir as t
    who = lambda name, own: (f'<author><time value="20240105"/><assignedAuthor><id root="2.999.7" extension="{own}"/>'
                             + (f'<id root="2.16.840.1.113883.4.6" extension="{number}"/>' if number else "") + f"<assignedPerson><name>{name}</name></assignedPerson></assignedAuthor></author>")
    monkeypatch.setattr(t, "CDA", t.CDA.replace("<component><structuredBody>", who(main, 1) + "<component><structuredBody>", 1))
    b, loss = problem(inner=who(other, 2))
    found = json.dumps(person(b, one(b, "Condition")["recorder"])["name"])
    if people == 2:
        assert ("Bob" in found) and "Jane" not in found
    elif number:
        assert len(every(b, "Practitioner")) == 1 and "two people" not in " ".join(loss)


@pytest.mark.parametrize("state, expected, asks", [("held", "on-hold", False), ("obsolete", "unknown", True), ("active", "active", False), ("aborted", "stopped", False)])
def test_every_status_of_a_drug(state, expected, asks):
    b, loss = note("10160-0", '<list><item ID="m1">Warfarin</item></list>', '<entry><substanceAdministration><text><reference value="#m1"/></text>'
                   f'<statusCode code="{state}"/><consumable><manufacturedProduct><manufacturedMaterial><code code="11289" codeSystem="2.16.840.1.113883.6.88"/>'
                   '</manufacturedMaterial></manufacturedProduct></consumable></substanceAdministration></entry>')
    assert one(b, "MedicationRequest")["status"] == expected and ("Check with the sender" in " ".join(loss)) == asks


@pytest.mark.parametrize("code", ['nullFlavor="UNK"', 'code="11289" codeSystem="2.16.840.1.113883.6.88"'])
def test_a_product_name_comes_before_the_directions(code):
    b, _ = drug(text='<list><item ID="m1">Take 1 tablet daily</item></list>', product=f"<code {code}/><name>Warfarin 5 mg</name>")
    assert one(b, "MedicationRequest")["medicationCodeableConcept"]["text"] == "Warfarin 5 mg" and "Take 1 tablet daily" in words(b)
    b, _ = drug(text='<list><item ID="m1">Take 1 tablet daily</item></list>', product='<code code="11289" codeSystem="2.16.840.1.113883.6.88" displayName="Warfarin">'
                '<translation code="855332" codeSystem="2.16.840.1.113883.6.88" displayName="warfarin sodium 5 MG Oral Tablet"/></code>')
    assert "5 MG Oral Tablet" in words(b)


def test_small_doses_timing_in_parts_and_reasons_in_words():
    how = lambda more: one(drug(more)[0], "MedicationRequest")["dosageInstruction"][0]
    assert how('<doseQuantity><low value=".5" unit="mg"/><high value="1" unit="mg"/></doseQuantity>')["doseAndRate"][0]["doseRange"]["low"]["value"] == 0.5
    _, loss = drug('<doseQuantity><low value="half"/><high value="1"/></doseQuantity>')
    assert '"half" is not a number' in " ".join(loss)
    r = how('<effectiveTime><comp><low value="20240101"/></comp><comp><period value="8" unit="h"/></comp></effectiveTime>')["timing"]["repeat"]
    assert r["period"] == 8 and r["boundsPeriod"] == {"start": "2024-01-01"}
    assert how('<precondition><criterion><value xsi:type="ST">chest pain</value></criterion></precondition>')["asNeededCodeableConcept"] == {"text": "chest pain"}


@pytest.mark.parametrize("second, expected, period", [
    ('<low value="20240111"/><high value="20240220"/>', "active", {"start": "2024-01-01", "end": "2024-02-20"}),
    ('<low value="20240111"/>', "active", {"start": "2024-01-01"}),
    ('<low value="20240111"/><high value="20240112"/>', "completed", {"start": "2024-01-01", "end": "2024-01-12"})])
@pytest.mark.parametrize("wrap", ["<effectiveTime><comp>{}</comp><comp>{}</comp></effectiveTime>", "<effectiveTime>{}</effectiveTime><effectiveTime>{}</effectiveTime>"])
def test_a_drug_given_in_steps_ends_with_its_last_step(second, expected, period, wrap, monkeypatch):
    b, loss = dated(drug, "20240115", monkeypatch, more=wrap.format('<low value="20240101"/><high value="20240110"/>', second))
    m = one(b, "MedicationRequest")
    assert (m["status"], m["dosageInstruction"][0]["timing"]["repeat"]["boundsPeriod"]) == (expected, period)
    assert "several stretches of time" in " ".join(loss)
    assert len(one(b, "List")["entry"]) == 1 if expected == "active" else not every(b, "List")


def test_what_is_said_about_a_denied_reaction_is_not_said_about_the_allergy():
    denied = ('<entryRelationship typeCode="MFST"><observation negationInd="true"><value xsi:type="CD" ' + snomed("271807003", "Rash") + ">"
              f'<qualifier><name {snomed("1", "Severity")}/><value {snomed("2", "Wsevere")}/></qualifier></value>'
              + inner("act", "48767-8", text="Wanaphylaxis") + "</observation></entryRelationship>")
    b, loss = allergy(more=denied)
    assert "Wsevere" not in words({"entry": every(b, "AllergyIntolerance")}) and "Wanaphylaxis" not in words({"entry": every(b, "AllergyIntolerance")})
    said = " ".join(loss)
    assert "denied: Rash" in said and "Wsevere" in said and "Wanaphylaxis" in said


def test_two_severities_without_a_code_are_both_kept():
    sev = lambda c, n: inner("observation", "SEV", snomed(c, n))
    a = one(allergy(more=hives(sev("399166001", "Fatal")) + sev("24484000", "Severe"))[0], "AllergyIntolerance")
    assert "Fatal" in json.dumps(a["note"]) and "Severe" in json.dumps(a["note"])


def test_the_side_of_the_body():
    b, _ = problem(inner=f'<targetSiteCode {snomed("368208006", "Left arm")}><qualifier><name {snomed("272741003", "Laterality")}/>'
                         f'<value {snomed("7771000", "Left")}/></qualifier></targetSiteCode>')
    c = one(b, "Condition")
    assert c["bodySite"][0]["text"] == "Left arm" and "Laterality: Left" in json.dumps(c["note"])


def test_the_name_of_a_drug_is_not_its_directions():
    b, _ = drug(text='<list><item ID="m1">Take 1 tablet daily</item></list>', product='<code code="11289" codeSystem="2.16.840.1.113883.6.88" '
                'displayName="Warfarin"/><name>Jantoven 5 mg</name>')
    m = one(b, "MedicationRequest")
    assert m["medicationCodeableConcept"]["text"] == "Warfarin"
    assert "Take 1 tablet daily" in json.dumps(m["note"]) and "Jantoven 5 mg" in json.dumps(m["note"])


def test_nothing_in_an_entry_disappears_without_a_word():
    """Everything a person could read in a crowded entry is in the resources or in the loss notes."""
    odd = lambda w, link="COMP", more="", a="": inner("observation", "x", snomed("1", w), link=link, more=more, attributes=a)
    comment = lambda w: inner("act", "48767-8", text=w)
    b1, l1 = allergy(more=hives(comment("Wneeded epinephrine") + odd("Wtreatment")) + odd("Wother", more=odd("Wdeeper")) + odd("Wdenied", a='negationInd="true"')
                     + inner("observation", "ASSERTION", 'nullFlavor="UNK"', link="MFST", more=inner("observation", "SEV", snomed("24484000", "Wsevere"))))
    b2, l2 = problem(inner=comment("Wcomment") + odd("Wassessment", "SPRT") + inner("observation", "445518008", more='<value xsi:type="PQ" value="6" unit="Wmo"/>'))
    b3, l3 = drug('<repeatNumber value="7"/><administrationUnitCode ' + snomed("1", "Wtablet") + '/><maxDoseQuantity><numerator value="4"/></maxDoseQuantity>'
                  '<approachSiteCode ' + snomed("1", "Wthigh") + '/><participant typeCode="CSM"><participantRole classCode="MANU"><playingEntity><code '
                  + snomed("1", "Wsaline") + '/></playingEntity></participantRole></participant><effectiveTime><event code="ICM"/></effectiveTime>'
                  '<effectiveTime><period value="8" unit="h"/></effectiveTime><effectiveTime><period value="3" unit="d"/></effectiveTime>'
                  + odd("Wreason", "RSON", more=comment("Wwhy")) + inner("supply", "x", more='<repeatNumber value="2"/><quantity value="30"/>', link="REFR")
                  + inner("substanceAdministration", "x", text="Wtaper", link="COMP"))
    b4, l4 = drug(odd("Wfor", "RSON") + comment("Wbled badly"), attributes='negationInd="true"')
    for bundle, loss, said in (
            (b1, l1, ["Wneeded epinephrine", "Wtreatment", "Wother", "Wdeeper", "denied: x: Wdenied", "Wsevere"]),
            (b2, l2, ["Wcomment", "Wassessment", "6 Wmo"]),
            (b3, l3, ["number of times: 7", "Wtablet", "highest dose", "Wthigh", "Wsaline", "ICM", "3 d", "Wreason", "Wwhy", "quantity 30", "times 2", "Wtaper"]),
            (b4, l4, ["Wfor", "Wbled badly"])):
        everything = words(bundle) + " ".join(loss)
        assert [w for w in said if w not in everything] == []


# ------------------------------------------------------------- over, or never there
@pytest.mark.parametrize("high, expected, end", [
    ('<high value="20200110"/>', "resolved", "2020-01-10"),
    ('<high nullFlavor="UNK"/>', "resolved", None),          # C-CDA: over, date not known
    ('<high nullFlavor="NI"/>', "active", None),             # says nothing
    ("", "active", None)])
def test_a_problem_that_is_over(high, expected, end):
    c = one(problem(high)[0], "Condition")
    assert (status(c), c.get("abatementDateTime")) == (expected, end)


@pytest.mark.parametrize("code, expected", [("413322009", "resolved"), ("73425007", "inactive"), ("277022003", "remission"), ("55561003", "active")])
def test_a_problem_status_entry_is_read(code, expected):
    b, _ = problem(inner=f'<entryRelationship><observation><code code="33999-4"/><value xsi:type="CD" code="{code}"/></observation></entryRelationship>')
    assert status(one(b, "Condition")) == expected


@pytest.mark.parametrize("negation", ["true", "1"])
def test_every_form_of_negation_is_read(negation):
    attributes = f'negationInd="{negation}"'
    b, _ = problem(attributes=attributes)
    assert status(one(b, "Condition"), "verificationStatus") == "refuted"
    assert "reasonReference" not in one(b, "ServiceRequest")          # no reason for the referral
    b, loss = drug(attributes=attributes)
    assert every(b, "MedicationRequest") == [] and "not taken: Warfarin" in " ".join(loss)
    b, _ = allergy(attributes=attributes)
    a = one(b, "AllergyIntolerance")
    assert a["code"] == {"text": "No allergy to Penicillin"}


@pytest.mark.parametrize("words, kind, code", [
    ("Latex", "419199007", None), ("No allergy to latex", "419199007", None), ("No known allergy to penicillin", "416098002", None),
    ("No known allergies.", "419199007", "716186003"), ("NKDA", "416098002", "409137002"), ("No known drug allergies", "416098002", "409137002")])
def test_no_allergy_to_one_substance_is_never_coded_as_no_allergy_at_all(words, kind, code):
    entity = "<name>Latex</name>" if words == "Latex" else '<code nullFlavor="NA"/>'
    b, _ = note("48765-2", f'<paragraph ID="x1">{words}</paragraph>',
                '<entry><act><entryRelationship><observation negationInd="true"><text><reference value="#x1"/></text>'
                f'<value xsi:type="CD" code="{kind}" codeSystem="{SNOMED}"/><participant><participantRole><playingEntity>{entity}'
                '</playingEntity></participantRole></participant></observation></entryRelationship></act></entry>')
    a = one(b, "AllergyIntolerance")
    assert [c["code"] for c in a["code"].get("coding", [])] == ([code] if code else [])
    assert words.rstrip(".").lower() in a["code"]["text"].lower()


@pytest.mark.parametrize("high, expected", [('<high value="20260110"/>', "completed"), ('<high value="20991231"/>', "active"), ("", "active")])
def test_a_drug_with_an_end_date(high, expected):
    b, _ = drug(f'<effectiveTime xsi:type="IVL_TS"><low value="20250101"/>{high}</effectiveTime>')
    written = CDA.replace("<recordTarget>", '<effectiveTime value="20270202110000-0500"/><recordTarget>')
    m = one(b, "MedicationRequest") if "2099" not in high else one(_with(written, b, high), "MedicationRequest")
    assert m["status"] == expected
    assert m["dosageInstruction"][0]["timing"]["repeat"]["boundsPeriod"]["start"] == "2025-01-01"
    if "2026" in high:
        assert m["dosageInstruction"][0]["timing"]["repeat"]["boundsPeriod"]["end"] == "2026-01-10"
        assert every(b, "List") == []                                # not a current medication
        assert len(one(b, "ServiceRequest")["supportingInfo"]) == 2  # still there: the document and the drug


def _with(template: str, _, high: str) -> dict:
    entry = ('<entry><substanceAdministration><statusCode code="active"/><effectiveTime xsi:type="IVL_TS"><low value="20250101"/>'
             f'{high}</effectiveTime><consumable><manufacturedProduct><manufacturedMaterial><code code="1" codeSystem="2.16.840.1.113883.6.88" '
             'displayName="Drug"/></manufacturedMaterial></manufacturedProduct></consumable></substanceAdministration></entry>')
    return transform_request([XdmDocument("n", "text/xml", template.format(loinc="10160-0", text="Drug", entry=entry))], referral_id="R")


@pytest.mark.parametrize("code, expected", [("completed", "completed"), ("aborted", "stopped"), ("suspended", "on-hold")])
def test_the_status_of_a_drug(code, expected):
    b, _ = drug()
    b2, _ = note("10160-0", "x", '<entry><substanceAdministration><statusCode code="%s"/><consumable><manufacturedProduct>'
                 '<manufacturedMaterial><code code="1" codeSystem="2.16.840.1.113883.6.88" displayName="D"/></manufacturedMaterial>'
                 '</manufacturedProduct></consumable></substanceAdministration></entry>' % code)
    assert (one(b, "MedicationRequest")["status"], one(b2, "MedicationRequest")["status"]) == ("active", expected)


def test_dose_route_and_interval_are_carried():
    b, _ = drug('<effectiveTime xsi:type="PIVL_TS"><period value="12" unit="h"/></effectiveTime>'
                '<routeCode code="C38288" codeSystem="2.16.840.1.113883.3.26.1.1" displayName="Oral"/><doseQuantity value="5" unit="mg"/>')
    how = one(b, "MedicationRequest")["dosageInstruction"][0]
    assert how["doseAndRate"][0]["doseQuantity"] == {"value": 5.0, "unit": "mg"}
    assert how["route"]["text"] == "Oral" and how["timing"]["repeat"] == {"frequency": 1, "period": 12.0, "periodUnit": "h"}


def test_an_allergy_that_ended():
    a = one(allergy('<low value="1990"/><high value="20100101"/>')[0], "AllergyIntolerance")
    assert (status(a), a["onsetDateTime"]) == ("resolved", "1990") and "2010-01-01" in json.dumps(a["note"])
    a = one(allergy()[0], "AllergyIntolerance")
    assert status(a) == "active" and a["code"]["text"] == "Penicillin"      # the words, not the bare code


def test_a_coded_reaction_is_carried():
    a = one(allergy(more='<entryRelationship typeCode="MFST"><observation><value xsi:type="CD" code="39579001" '
                         f'codeSystem="{SNOMED}" displayName="Anaphylaxis"/></observation></entryRelationship>')[0], "AllergyIntolerance")
    assert a["reaction"][0]["manifestation"][0]["text"] == "Anaphylaxis"


def test_a_substance_with_only_a_name():
    a = one(allergy(entity="<name>Latex gloves</name>", text="")[0], "AllergyIntolerance")
    assert a["code"] == {"text": "Latex gloves"}


def test_a_health_status_is_not_a_problem():
    b, loss = problem(code="11323-3", text="Alive and well")
    assert not any(c["code"].get("coding") for c in every(b, "Condition"))
    assert "not problems" in " ".join(loss)


# --------------------------------------------------------------------- the text
def test_the_rest_of_a_table_row_stays_with_its_fact():
    table = ('<table><thead><tr><th>Drug</th><th>Dose</th><th>Status</th></tr></thead><tbody><tr><td ID="m1">Warfarin</td>'
             "<td>5 mg daily</td><td>STOPPED 2026-01-10</td></tr></tbody></table>")
    b, loss = drug(text=table)
    m = one(b, "MedicationRequest")
    assert "Drug | Dose | Status\nWarfarin | 5 mg daily | STOPPED 2026-01-10" in json.dumps(m["note"], ensure_ascii=False).replace("\\n", "\n")
    assert "entry says active, the text says" in " ".join(loss)
    a = one(allergy(text='<table><tbody><tr><td ID="a1">Penicillin</td><td>Anaphylaxis</td></tr></tbody></table>')[0], "AllergyIntolerance")
    assert "Anaphylaxis" in json.dumps(a["note"])


def test_a_line_break_separates_words():
    b, _ = note("11450-4", "<table><tbody><tr><td>Warfarin 5<br/>10 mg prednisone</td></tr></tbody></table>")
    assert one(b, "Condition")["code"]["text"] == "Warfarin 5 10 mg prednisone"


@pytest.mark.parametrize("line", ["Hepatitis C | Resolved 2015", "Patient denies diabetes", "Diabetes: ruled out", "Family history of stroke"])
def test_a_line_that_is_not_a_present_fact_is_only_text(line):
    b, loss = note("11450-4", f"<list><item>{line}</item><item>Asthma</item></list>")
    assert [c["code"]["text"] for c in every(b, "Condition")] == ["Asthma"]
    assert line in one(b, "ServiceRequest")["note"][0]["text"] and line in " ".join(loss)


def test_a_table_header_is_not_a_problem():
    b, _ = note("11450-4", "<table><thead><tr><th>Problem</th><th>Since</th></tr></thead><tbody><tr><td>Asthma</td><td>2019</td></tr></tbody></table>")
    assert [c["code"]["text"] for c in every(b, "Condition")] == ["Asthma | 2019"]


def test_nested_sections_are_read():
    inner = ('<component><section><code code="11450-4" codeSystem="2.16.840.1.113883.6.1"/><title>Inside</title>'
             "<text>Asthma</text></section></component>")
    b, _ = note("51848-0", "Outside", inner)
    assert one(b, "Condition")["code"]["text"] == "Asthma"


@pytest.mark.parametrize("line, said", [
    ("Priority: urgent", "urgent"), ("Priority: urgent - uncontrolled bleeding since Monday", "urgent - uncontrolled bleeding since Monday"),
    ("Priority: High, within 48 hours", "High, within 48 hours")])
def test_a_priority_line_is_kept_as_text_and_is_no_priority(line, said):
    b, loss = note("42349-1", f"<paragraph>Please see.</paragraph><paragraph>{line}</paragraph>")
    sr = one(b, "ServiceRequest")
    assert line in sr["reasonCode"][0]["text"] and "priority" not in sr and "priority" not in one(b, "Task")
    assert f'how soon in words: "{said}"' in " ".join(loss)


# ---------------------------------------------------------------- who, and for whom
@pytest.fixture
def sent():
    need_messages()
    return envelope("01-request-coded")


def change(env: dict, old: str, new: str, *, document: bool = False) -> dict:
    import base64
    if not document:
        assert old in env["hl7v2"]
        return env | {"hl7v2": env["hl7v2"].replace(old, new)}
    text = base64.b64decode(env["documents"][0]["content"]).decode()
    assert old in text
    return env | {"documents": [env["documents"][0] | {"content": base64.b64encode(text.replace(old, new).encode()).decode()}]}


def test_two_patients_in_one_message_are_refused(sent):
    pid = next(x for x in re.split(r"[\r\n]+", sent["hl7v2"]) if x.startswith("PID"))
    with pytest.raises(ValueError, match="more than one patient"):
        adapter().handle_inbound(change(sent, pid, pid + "\r" + pid.replace("KHC-0061142", "OTHER")))


def test_a_second_document_about_somebody_else_is_refused(sent):
    other = change(sent, "19680912", "19700101", document=True)["documents"][0] | {"id": "2"}
    with pytest.raises(ValueError, match="different patients"):
        adapter().handle_inbound(sent | {"documents": sent["documents"] + [other]})
    same = sent["documents"][0] | {"id": "2"}
    assert "The package has 2 notes. All are read." in " ".join(adapter().handle_inbound(sent | {"documents": sent["documents"] + [same]})["loss_notes"])


def test_another_name_needs_the_same_patient_number(sent):
    renamed = change(sent, "Brooks^Angela", "Smith^Angela")
    assert "different family name" in " ".join(adapter().handle_inbound(renamed)["loss_notes"])
    with pytest.raises(ValueError, match="family name"):
        adapter().handle_inbound(change(renamed, "2.999.360.8.1.1&ISO^MR", "2.999.5&ISO^MR"))


def test_an_answer_about_another_patient_is_refused():
    need_messages()
    a = adapter("01-request-coded")
    with pytest.raises(ValueError, match="different patient"):
        a.handle_inbound(change(envelope("04-accept"), "KHC-0061142", "KHC-9"))


def test_an_npi_is_never_lent_to_somebody_else(sent):
    # The author is Jones, without a number; the order is by Voss.
    import base64
    text = base64.b64decode(sent["documents"][0]["content"]).decode()
    head, author, rest = re.split(r"(<author>.*?</author>)", text, maxsplit=1, flags=re.S)
    author = re.sub(r'<id root="2\.16\.840\.1\.113883\.4\.6"[^>]*/>', "", author).replace("Voss", "Jones")
    b = adapter().handle_inbound(sent | {"documents": [sent["documents"][0] | {
        "content": base64.b64encode((head + author + rest).encode()).decode()}]})["bundle"]
    numbers = {p["name"][0]["family"]: [i["value"] for i in p.get("identifier", [])] for p in every(b, "Practitioner")}
    assert numbers["Jones"] == [] and len(numbers["Voss"]) == 1


def test_only_an_npi_is_written_as_one(sent):
    xcn = next(f for f in sent["hl7v2"].split("|") if "^Voss^" in f)
    local = Provider.read(xcn.replace(xcn.split("^")[0], "D4471", 1).replace("2.16.840.1.113883.4.6", "2.999.7").replace("^NPI", "^EI"))
    assert (local.npi, local.other_id) == ("", "D4471") and local.xcn().startswith("D4471^")
    assert is_npi("2100000019") and not is_npi("2100000018") and not is_npi("D4471")


def test_a_number_with_a_wrong_check_digit_is_not_an_npi(sent):
    npi = next(f for f in sent["hl7v2"].split("|") if "^Voss^" in f).split("^")[0]
    wrong = npi[:-1] + str((int(npi[-1]) + 1) % 10)
    result = adapter().handle_inbound(change(change(sent, npi, wrong), npi, wrong, document=True))
    assert wrong not in json.dumps([p.get("identifier") for p in every(result["bundle"], "Practitioner")])
    assert f"{wrong} is not a valid NPI" in " ".join(result["loss_notes"])


# --------------------------------------------------------------------- the order
def test_a_planned_procedure_is_not_the_service(sent):
    plan = ('<component><section><code code="18776-5" codeSystem="2.16.840.1.113883.6.1"/><title>Plan</title><text>Colonoscopy</text>'
            f'<entry><procedure><code code="73761001" codeSystem="{SNOMED}" displayName="Colonoscopy"/></procedure></entry></section></component></structuredBody>')
    result = adapter().handle_inbound(change(sent, "</structuredBody>", plan, document=True))
    code = one(result["bundle"], "ServiceRequest")["code"]
    assert code["text"].startswith("Oral evaluation before kidney transplant") and "coding" not in code
    assert "not taken as the requested service: Colonoscopy" in " ".join(result["loss_notes"])


def test_what_else_the_order_says_is_kept(sent):
    extra = "\rNTE|1||Call the daughter first\rDG1|1||N18.6^End-stage renal disease^I10\rAL1|1|DA|^Latex|SV|Anaphylaxis\rZZZ|1\r"
    result = adapter().handle_inbound(sent | {"hl7v2": sent["hl7v2"].rstrip("\r\n") + extra})
    said = words(result["bundle"])
    assert all(x in said for x in ("Call the daughter first", "End-stage renal disease", "Allergy: Latex (Anaphylaxis)"))
    assert "does not read: ZZZ" in " ".join(result["loss_notes"])


@pytest.mark.parametrize("value", ["soon", "20270231"])
def test_a_date_that_is_none_is_not_written_as_one(sent, value):
    result = adapter().handle_inbound(change(sent, "TQ1||||||||20270216", f"TQ1||||||||{value}"))
    assert "occurrencePeriod" not in one(result["bundle"], "ServiceRequest") and "not a date" in " ".join(result["loss_notes"])


# ------------------------------------------------------- the referral over time
def test_the_same_request_again_changes_nothing(sent, tmp_path):
    a = adapter(fhir=registry.create("fhir", "file", output_dir=str(tmp_path)))
    first = a.handle_inbound(sent)
    before = (tmp_path / first["file"]).read_bytes()
    again = a.handle_inbound(sent)
    assert (again["action"], again["file"]) == ("already_received", first["file"])
    assert [p.name for p in tmp_path.iterdir()] == [first["file"]] and (tmp_path / first["file"]).read_bytes() == before


def test_a_new_request_does_not_undo_an_accepted_referral():
    need_messages()
    a = adapter("01-request-coded", "04-accept")
    with pytest.raises(ValueError, match="already under way"):
        a.handle_inbound(envelope("02-request-semi-structured"))
    assert a.store.get(REFERRAL).accepted


def test_a_cancellation_of_an_unknown_referral_is_written(tmp_path):
    need_messages()
    from kidney import MESSAGES
    folder = next(p.name for p in sorted(MESSAGES.iterdir()) if "cancel-request" in p.name)
    result = adapter(fhir=registry.create("fhir", "file", output_dir=str(tmp_path))).handle_inbound(envelope(folder))
    task = json.loads(next(tmp_path.iterdir()).read_text("utf-8"))["entry"][0]["resource"]
    assert result["action"] == "cancellation_no_episode" and "does not know" in result["loss_notes"][0]
    assert task["focus"]["identifier"] in task["identifier"] and "reference" not in task["focus"] and len(task["identifier"]) == 2


# ----------------------------------------------------------------- the interface
@pytest.mark.parametrize("path, method", [("/episodes", "get"), ("/episodes/x/inbox", "get"), ("/ode/task-event", "post")])
def test_patient_data_needs_the_token(monkeypatch, path, method):
    monkeypatch.setattr(app_module.settings, "inbound_token", "s3cret")
    client = TestClient(app_module.app)
    assert getattr(client, method)(path).status_code == 401
    assert getattr(client, method)(path, headers={"Authorization": "Bearer s3cret"}).status_code != 401
    assert client.get("/healthz").status_code == 200


@pytest.mark.parametrize("body", [b"[" * 200_000, b"PK\x03\x04broken"])
def test_a_damaged_message_is_refused_not_a_crash(monkeypatch, body):
    monkeypatch.setattr(app_module.settings, "inbound_token", "s3cret")
    client = TestClient(app_module.app, raise_server_exceptions=False)
    assert client.post("/360x/inbound", content=body, headers={"Authorization": "Bearer s3cret"}).status_code == 422


@pytest.mark.parametrize("dtd", ["<!--" + "x" * 5000 + '--><!DOCTYPE x [<!ENTITY a "b">]><x/>',
                                 '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY a "b">]><x/>'.encode("utf-16")])
def test_a_dtd_is_found_wherever_it_is(dtd):
    with pytest.raises(ValueError, match="DTD"):
        transform_request([XdmDocument("n", "text/xml", dtd)], referral_id="R")


# ------------------------------------------------------------------- US Core 6.1.0
def test_the_name_of_the_patient():
    def patient(name: str) -> dict:
        cda = CDA.replace("<name><given>Test</given><family>Person</family></name>", name).format(loinc="1", text="x", entry="")
        return one(transform_request([XdmDocument("n", "text/xml", cda)], referral_id="R"), "Patient")
    p = patient("<name>Test Person</name>")
    assert p["name"] == [{"text": "Test Person"}] and "meta" not in p
    p = patient("<name><given>Test</given><family>Person</family><suffix>Jr</suffix></name>")
    assert p["name"] == [{"family": "Person", "given": ["Test"], "suffix": ["Jr"]}] and p["gender"] == "unknown"


def test_who_said_it_is_recorded(sent):
    b = adapter().handle_inbound(sent)["bundle"]
    urls = {e["fullUrl"]: e["resource"] for e in b["entry"]}
    p = one(b, "Provenance")
    assert [c for a in p["agent"] for _, c in codes(a["type"])] == ["assembler", "author", "transmitter"]
    assert all("onBehalfOf" in a for a in p["agent"][:2])
    assert {urls[t["reference"]]["resourceType"] for t in p["target"]} >= {"Condition", "MedicationRequest", "AllergyIntolerance", "DocumentReference"}
    assert all(c["recordedDate"] == "2027-02-02" for c in every(b, "Condition"))
    doc = one(b, "DocumentReference")
    assert doc["identifier"][1]["value"].startswith("urn:uuid:") and doc["content"][0]["format"]["code"].startswith("urn:hl7-org:sdwg")


@pytest.mark.parametrize("folder", ["01-request-coded", "03c-request-plain-letter"])
def test_the_author_in_the_record_of_origin_is_a_us_core_resource(folder):
    need_messages()
    b = adapter().handle_inbound(envelope(folder))["bundle"]
    urls = {e["fullUrl"]: e["resource"] for e in b["entry"]}
    author = next(a for a in one(b, "Provenance")["agent"] if ("author" in json.dumps(a["type"])))
    assert "us-core" in urls[author["who"]["reference"]]["meta"]["profile"][0]


def test_the_letter_form_says_what_kind_of_phone_it_is():
    need_messages()
    p = one(adapter().handle_inbound(envelope("03c-request-plain-letter"))["bundle"], "Patient")
    assert p["telecom"][0]["use"] == "home" and p["address"][0]["country"]


def test_the_fingerprint_is_of_the_message_as_received():
    need_messages()
    a = adapter("01-request-coded")
    assert a.store.get(REFERRAL).received_sha256 == hashlib.sha256(raw("01-request-coded").encode()).hexdigest()


# --------------------------------------------------------- the insured person
def insured(sent, relation: str, name: str = "Brooks^Dana^R^^Ms.", born: str = "19481103") -> dict:
    """The first insurance of the order, held by someone else."""
    rows = sent["hl7v2"].replace("\n", "\r").split("\r")
    at = next(i for i, r in enumerate(rows) if r.startswith("IN1|1|"))
    row = rows[at].split("|")
    row[16], row[17], row[18] = name, relation, born
    rows[at] = "|".join(row)
    result = adapter().handle_inbound(sent | {"hl7v2": "\r".join(rows)})
    by_url = {e["fullUrl"]: e["resource"] for e in result["bundle"]["entry"]}
    coverage = next(r for r in by_url.values() if r["resourceType"] == "Coverage")
    who = coverage.get("subscriber", {})
    return {"coverage": coverage, "relationship": coverage.get("relationship"), "display": who.get("display"),
            "person": by_url.get(who.get("reference")), "loss": " ".join(result["loss_notes"])}


@pytest.mark.parametrize("code, patient_is, insured_is", [
    ("SPO^Spouse^HL70063", "spouse", "SPS"), ("PAR^Parent^HL70063", "child", "PRN"), ("MTH", "child", "MTH"), ("FTH", "child", "FTH")])
def test_insurance_of_someone_else(sent, code, patient_is, insured_is):
    got = insured(sent, code)
    assert got["relationship"]["coding"][0]["code"] == patient_is
    person = got["person"]
    assert person["resourceType"] == "RelatedPerson" and person["birthDate"] == "1948-11-03"
    assert person["name"] == [{"text": "Dana R Brooks", "family": "Brooks", "given": ["Dana", "R"], "prefix": ["Ms."]}]
    assert person["relationship"][0]["coding"][0]["code"] == insured_is
    assert person["patient"] == got["coverage"]["beneficiary"]


def test_child_is_said_both_ways(sent):
    """By the standard the insured person is the patient's child. Many senders mean that the patient is the child."""
    got = insured(sent, "CHD^Child^HL70063")
    assert got["relationship"] == {"text": "Child"} == got["person"]["relationship"][0]
    assert "without saying who is whose" in got["loss"]


def test_an_insured_person_without_a_relationship(sent):
    got = insured(sent, "")
    assert got["display"] == "Dana R Brooks" and got["person"] is None and "relationship" not in got["coverage"]
    assert "Dana R Brooks" in got["loss"] and "original order only: date of birth." in got["loss"]


@pytest.mark.parametrize("code, name, born", [("SEL^Self^HL70063", "", ""), ("sel^Self", "Brooks^Angela", "19680912"),
                                              ("18", "BROOKS^ANGELA", ""), ("SEL", "Brooks^Angela Marie", "1968"), (" SEL ", '""', '""')])
def test_the_patients_own_insurance(sent, code, name, born):
    got = insured(sent, code, name=name, born=born)
    assert got["person"]["resourceType"] == "Patient" and got["relationship"]["coding"][0]["code"] == "self"
    assert "Insurance 1" not in got["loss"]


def test_a_patient_is_not_their_own_relative(sent):
    got = insured(sent, "OTH", name="Brooks^Angela", born="19680912")
    assert got["person"] is None and "names the patient as the insured person" in got["loss"]


def test_own_insurance_with_someone_elses_name(sent):
    got = insured(sent, "SEL^Self^HL70063")
    assert got["person"]["resourceType"] == "Patient"
    assert "Dana R Brooks 19481103. Check this with the sender" in got["loss"]


@pytest.mark.parametrize("name, want", [
    ("Smith\\T\\Jones^Dana", {"text": "Dana Smith&Jones", "family": "Smith&Jones", "given": ["Dana"]}),
    ("Brooks&van&Brooks^Dana~Other^One", {"text": "Dana Brooks", "family": "Brooks", "given": ["Dana"]}),
    ("Brooks^Dana^^Jr", {"text": "Dana Brooks Jr", "family": "Brooks", "given": ["Dana"], "suffix": ["Jr"]})])
def test_the_name_of_the_insured_person(sent, name, want):
    assert insured(sent, "PAR^Parent^HL70063", name=name)["person"]["name"] == [want]


def test_an_emptied_field_says_nothing(sent):
    got = insured(sent, '""', name='""', born='""')
    assert "subscriber" not in got["coverage"] and "relationship" not in got["coverage"] and '""' not in got["loss"]


@pytest.mark.parametrize("born", ["194813", "19481332", "194"])
def test_a_date_of_birth_that_can_not_be_read(sent, born):
    got = insured(sent, "PAR^Parent^HL70063", born=born)
    assert "birthDate" not in got["person"] and f'not a date: "{born}"' in got["loss"]


@pytest.mark.parametrize("born, want", [("1948", "1948"), ("1948-11-03", "1948-11-03"), ("194811", "1948-11"), ("19481103120000-0500", "1948-11-03")])
def test_a_date_of_birth_can_be_short_or_long(sent, born, want):
    assert insured(sent, "PAR^Parent^HL70063", born=born)["person"]["birthDate"] == want


def test_a_parent_with_the_patients_name(sent):
    """The patient has no date of birth here, so nothing shows that they are one person."""
    order = change(sent, "|19680912|F|", "||F|")
    order = change(order, 'birthTime value="19680912"', 'birthTime nullFlavor="UNK"', document=True) if order.get("documents") else order
    got = insured(order, "MTH^Mother^HL70063", name="Brooks^Angela", born="19400101")
    assert got["person"]["resourceType"] == "RelatedPerson" and got["person"]["birthDate"] == "1940-01-01"


def test_a_relationship_in_words_only(sent):
    got = insured(sent, "^Parent")
    assert got["person"]["relationship"] == [{"text": "Parent"}] and "does not say who that is" not in got["loss"]


def test_what_else_is_said_about_the_insured_person(sent):
    assert "in the original order only: date of birth." in insured(sent, "PAR^Parent^HL70063", name="")["loss"]
    row = next(r for r in sent["hl7v2"].replace("\n", "\r").split("\r") if r.startswith("IN1|1|"))
    cells = row.split("|") + [""] * 60
    cells[16:20], cells[43] = ["Brooks^Dana", "PAR", "19481103", "1 Example Street"], "F"
    second = [*cells]
    second[1] = "2"
    result = adapter().handle_inbound(change(sent, row, "|".join(cells) + "\r" + "|".join(second)))
    assert "original order only: address, sex." in " ".join(result["loss_notes"])
    assert [e["resource"]["resourceType"] for e in result["bundle"]["entry"]].count("RelatedPerson") == 1            # one person, two insurances


# ------------------------------------------------ what an order says about time and language
def order_only(sent, *changes, attached: str = "letter") -> tuple[dict, dict, str]:
    """The order with only a letter or a form: a person can read it, and the bridge can not."""
    import base64
    env = sent
    for old, new in changes:
        env = change(env, old, new)
    doc = {"letter": {"id": "letter.txt", "mime_type": "text/plain", "content": "Please see this patient."},
           "form": {"id": "form.pdf", "mime_type": "application/pdf", "encoding": "base64",
                    "content": base64.b64encode(b"%PDF-1.4 a form").decode()},
           "scan": {"id": "form.png", "mime_type": "image/png", "encoding": "base64",
                    "content": base64.b64encode(b"\x89PNG a form").decode()}}[attached]
    result = adapter().handle_inbound(env | {"documents": [doc]})
    return one(result["bundle"], "ServiceRequest"), one(result["bundle"], "Patient"), " ".join(result["loss_notes"])


SEEN_BY = "TQ1||||||||20270216"


@pytest.mark.parametrize("attached", ["letter", "form", "scan"])
@pytest.mark.parametrize("flag, words", [("U", "U"), ("Urgent", "Urgent"), ("S^STAT^HL70485", "S STAT"), ("R^Rush", "R Rush"), ("A~U", "A, U"),
                                         ("^^^^Urgent", "Urgent"), ("U^^HL70485^^^^^^Within 2 days", "U Within 2 days")])
def test_a_flag_is_passed_on_and_the_date_counts(sent, attached, flag, words):
    sr, _, loss = order_only(sent, (SEEN_BY, f"{SEEN_BY}|{flag}"), attached=attached)
    assert "priority" not in sr and sr["occurrencePeriod"] == {"end": "2027-02-16"}
    assert f'priority flag: "{words}"' in loss and words in " ".join(n["text"] for n in sr["note"])


def test_only_a_missing_date_is_reported(sent):
    assert "no date to be seen by" not in order_only(sent)[2]
    sr, _, loss = order_only(sent, (SEEN_BY + "\r", ""))
    assert "no special urgency" in loss and "occurrencePeriod" not in sr and "priority" not in sr
    result = adapter().handle_inbound(change(sent, SEEN_BY + "\r", ""))           # with the coded note
    said = " ".join(result["loss_notes"])
    assert ("no special urgency" in said) is not ("how soon in words" in said)


@pytest.mark.parametrize("timing, said", [
    ("TQ1||||||||ASAP", 'by "ASAP"'),
    ("TQ1||||||||2027-02-16T12:00", 'by "2027-02-16T12:00"'), ("TQ1||||||||2027-02-16Tmorning", 'by "2027-02-16Tmorning"'),
    ("TQ1||||||||ASAP~20270210", 'by "ASAP, 20270210"'), ("TQ1||||||||within 2 weeks", 'by "within 2 weeks"'), ("TQ1||||||||20270231", 'by "20270231"'), ("TQ1||||||||1850-01-01", 'by "1850-01-01"'), ("TQ1|||||||||S^STAT", '"S STAT"')])
def test_a_timing_that_can_not_be_read_is_not_called_no_urgency(sent, timing, said):
    sr, _, loss = order_only(sent, (SEEN_BY, timing))
    assert said in loss and "ask the sender how soon" in loss and "no special urgency" not in loss and "occurrencePeriod" not in sr
    assert "Only the first day" not in loss


@pytest.mark.parametrize("timing, date, said", [
    ("TQ1|||||||| 20270216", "2027-02-16", ""), ("TQ1||||||||2027-02-16", "2027-02-16", ""), ("TQ1||||||||~20270216", "2027-02-16", ""),
    ("TQ1||||||90^D||20270216", "2027-02-16", "90 D"), ("TQ1||||||||20270216||||||3", "2027-02-16", "a number of visits"), ("TQ1||||||||202702161200-0500", "2027-02-16", "202702161200-0500"),
    ("TQ1||||||||20270216~20270210", "2027-02-16", "20270216, 20270210"), ("TQ1||||||||20270216||before dialysis|call first", "2027-02-16", "call first")])
def test_the_rest_of_the_timing_is_not_lost(sent, timing, date, said):
    sr, _, loss = order_only(sent, (SEEN_BY, timing))
    assert sr["occurrencePeriod"] == {"end": date} and said in loss


@pytest.mark.parametrize("code, name, said", [("EL", "elective", "elective"), ("CR", "", "CR"), ("ur", "", "urgent"), ("UR", "Urgent", "Urgent")])
def test_a_priority_code_in_the_note_is_said_and_is_no_priority(code, name, said):
    b, loss = note("42349-1", "<paragraph>Please examine.</paragraph>",
                   f'<entry><act classCode="PCPR" moodCode="INT"><priorityCode code="{code}" codeSystem="2.16.840.1.113883.5.7" displayName="{name}"/></act></entry>')
    assert f'how soon in words: "{said}"' in " ".join(loss) and "priority" not in one(b, "ServiceRequest")


@pytest.mark.parametrize("value, zone, want, said", [
    ("20270201093000-0500", "+0000", "2027-02-01T09:30:00-05:00", ""), ("202702010930", "-0500", "2027-02-01T09:30:00-05:00", ""),
    ("20270201", "+0000", "2027-02-01", ""), ("202702010930", "", "2027-02-01", 'no time zone: "202702010930"'),
    ("20270201256000-0500", "+0000", "2027-02-01", "can not be read"), ("20270201240000+0000", "+0000", "2027-02-01", "can not be read"),
    ("20270201093000+1500", "+0000", "2027-02-01", "can not be read"), ("2027020109-0500", "+0000", "2027-02-01", "not precise enough"),
    ("2027020109", "+0000", "2027-02-01", 'precise enough: "2027020109"'),
    ("2027-02-01T09:30:00-05:00", "+0000", "2027-02-02T16:00:00Z", 'can not be read: "2027-02-01T09:30:00-05:00"'),
    ("yesterday", "+0000", "2027-02-02T16:00:00Z", "can not be read"), ("20270231", "+0000", "2027-02-02T16:00:00Z", "can not be read")])
def test_the_time_of_the_order(sent, value, zone, want, said):
    sr, _, loss = order_only(sent, ("20270202160000+0000", f"20270202160000{zone}"), ("^ISO||||||||||2100000241", f"^ISO|||||||{value}|||2100000241"))
    assert sr["authoredOn"] == want and said in loss


def test_the_time_of_the_order_comes_before_that_of_the_note(sent):
    result = adapter().handle_inbound(change(sent, "^ISO||||||||||2100000241", "^ISO|||||||20270201093000-0500|||2100000241"))
    assert one(result["bundle"], "ServiceRequest")["authoredOn"] == "2027-02-01T09:30:00-05:00"
    before = adapter().handle_inbound(sent)["bundle"]
    assert one(result["bundle"], "DocumentReference")["date"] == one(before, "DocumentReference")["date"]     # the note's own


PHONE = "^PRN^PH^^1^513^5550142"


@pytest.mark.parametrize("value, want, said", [
    ("en^English^ISO639", {"text": "English", "coding": [{"system": "urn:ietf:bcp:47", "code": "en"}]}, ""),
    ("SP^Spanish", {"text": "Spanish"}, "without a code"), ("SP^Spanish^ISO639", {"text": "Spanish"}, "without a code"),
    ("en^Spanish^ISO639", {"text": "Spanish"}, "without a code"), ("es^ASL^ISO639", {"text": "ASL"}, "without a code"),
    ("^^^es^Spanish^ISO639", {"text": "Spanish", "coding": [{"system": "urn:ietf:bcp:47", "code": "es"}]}, ""), ("CH", {"text": "CH"}, "without a code")])
def test_the_language_in_the_order(sent, value, want, said):
    _, patient, loss = order_only(sent, (PHONE, f"{PHONE}||{value}"))
    assert patient["communication"] == [{"language": want}] and said in loss
    note = one(adapter().handle_inbound(change(sent, PHONE, f"{PHONE}||{value}"))["bundle"], "Patient")
    assert note["communication"][0]["language"]["coding"][0]["code"] == "en"      # the note's own comes first


@pytest.mark.parametrize("value, differs", [("es^Spanish^ISO639", True), ("SP^Spanish", True), ("en^English^ISO639", False),
                                            ("EN", False), ("1^English", False), ("en^Spanish", True),
                                            ("en^American Sign Language", True), ("^^^es^Spanish^ISO639", True)])
def test_another_language_than_the_note(sent, value, differs):
    """It can decide whether an interpreter is booked."""
    result = adapter().handle_inbound(change(sent, PHONE, f"{PHONE}||{value}"))
    assert ("may give another language than the note" in " ".join(result["loss_notes"])) is differs


def test_a_second_language_or_timing_is_not_dropped_in_silence(sent):
    assert "more than one language" in order_only(sent, (PHONE, f"{PHONE}||en^English^ISO639~es^Spanish^ISO639"))[2]
    sr, _, loss = order_only(sent, (SEEN_BY, f"{SEEN_BY}|R\rTQ1||||||||20270210|S"))
    assert sr["occurrencePeriod"] == {"end": "2027-02-16"} and "more than one timing segment" in loss and "20270210; S" in loss


def test_a_priority_that_fhir_does_not_have_is_still_an_urgency(sent):
    """The order has no date, and the note says something: that is not "no special urgency"."""
    import base64
    doc = sent["documents"][0]
    text, n = re.subn(r'(moodCode="INT">.*?<effectiveTime value="20270202"/>)(<priorityCode[^>]*/>)?', r'\1<priorityCode code="CR" codeSystem="2.16.840.1.113883.5.7" displayName="next week"/>',
                      base64.b64decode(doc["content"]).decode(), count=1, flags=re.S)
    assert n == 1
    env = change(sent, SEEN_BY + "\r", "") | {"documents": [doc | {"content": base64.b64encode(text.encode()).decode()}]}
    loss = " ".join(adapter().handle_inbound(env)["loss_notes"])
    assert '"next week"' in loss and "ask the sender how soon" in loss and "no special urgency" not in loss


# ------------------------------------------------ dates as people in the US write them
US_DATES = [("12-25-2026", "2026-12-25"), ("1-5-2027", "2027-01-05"), ("12/25/2026", "2026-12-25"), ("1/5/2027", "2027-01-05"),
            ("01/05/2027", "2027-01-05"), ("12-25-26", "2026-12-25"), ("12/25/26", "2026-12-25"), ("1/5/27", "2027-01-05"),
            ("Friday, December 25, 2026", "2026-12-25"), ("Fri, Dec 25, 2026", "2026-12-25"), ("Dec, 26, 2026", "2026-12-26"),
            ("Dec. 26, 2026", "2026-12-26"), ("Dec 26 2026", "2026-12-26"), ("December 26, 2026", "2026-12-26"),
            ("DECEMBER 26TH, 2026", "2026-12-26"), ("Sept 1, 2027", "2027-09-01"), ("May 3, 2027", "2027-05-03"), ("2/29/2028", "2028-02-29"),
            ("Dec 25,2026", "2026-12-25"), ("Friday,December 25, 2026", "2026-12-25"), ("Dec.25, 2026", "2026-12-25")]


@pytest.mark.parametrize("said, day", US_DATES)
def test_a_us_date_is_read_with_the_month_first(sent, said, day):
    sr, _, loss = order_only(sent, (SEEN_BY, f"TQ1||||||||{said}"))
    assert sr["occurrencePeriod"] == {"end": day}
    assert f'"{said}"' in loss and f"read as {day}" in loss and "weekday" not in loss and "can be read" not in loss


@pytest.mark.parametrize("said", ["25/12/2026", "2/29/2027", "13-01-2027", "12/2026", "12/25", "Decem 25, 2026", "December 32, 2026",
                                  "12/25-2026", "before 12/25/2026", "12/25/0026", "12/25/2206", "12252026", "01052027", "2027", "12/25/202", "1/5/27 or 1/6/27"])
def test_what_is_no_us_date_is_quoted_and_never_guessed(sent, said):
    sr, _, loss = order_only(sent, (SEEN_BY, f"TQ1||||||||{said}"))
    assert "occurrencePeriod" not in sr and f'by "{said}"' in loss and "ask the sender how soon" in loss


def test_a_weekday_that_does_not_fit_the_date_is_reported(sent):
    """December 25, 2026 is a Friday."""
    sr, _, loss = order_only(sent, (SEEN_BY, "TQ1||||||||Thursday, December 25, 2026"))
    assert sr["occurrencePeriod"] == {"end": "2026-12-25"} and "weekday does not fit" in loss
    assert "Thursday, December 25, 2026" in " ".join(n["text"] for n in sr["note"])


@pytest.mark.parametrize("said, born", [("09/12/1968", "1968-09-12"), ("9-12-1968", "1968-09-12"), ("September 12, 1968", "1968-09-12"),
                                        ("9/12/68", None), ("12.9.1968", None),
                                        ("19680912T0800", "1968-09-12"), ("1968-09-12 08:00", "1968-09-12")])
def test_a_date_of_birth_as_written_in_the_us(sent, said, born):
    """Two digits do not tell the century of a birth."""
    _, patient, loss = order_only(sent, ("|19680912|", f"|{said}|"))
    assert patient.get("birthDate") == born and f'"{said}"' in loss
    assert ("can not be read" in loss) is (born is None)


def test_two_patients_are_told_apart_by_a_us_date_of_birth(sent):
    adapter().handle_inbound(change(sent, "|19680912|", "|09/12/1968|"))
    with pytest.raises(ValueError):
        adapter().handle_inbound(change(sent, "|19680912|", "|09/13/1968|"))


@pytest.mark.parametrize("said, start", [("01/01/2027", "2027-01-01"), ("January 1, 2027", "2027-01-01"), ("soon", None),
                                         ("2027", "2027"), ("202701", "2027-01"), ("2027-01-01", "2027-01-01"),
                                         ("20270101120000-0500", "2027-01-01"), ("20270101-20271231", None), ("20271332", None), ("99991231", "9999-12-31")])
def test_other_us_dates_in_the_order(sent, said, start):
    result = adapter().handle_inbound(change(change(sent, "|20270101|", f"|{said}|"), "^ISO||||||||||2100000241", "^ISO|||||||2/1/2027|||2100000241"))
    assert {c.get("period", {}).get("start") for c in every(result["bundle"], "Coverage")} == {start}
    assert one(result["bundle"], "ServiceRequest")["authoredOn"] == "2027-02-01"


@pytest.mark.parametrize("said, born", [("1968", "1968"), ("196809", "1968-09"), ("1968-09-12", "1968-09-12"), ("196809120830", "1968-09-12")])
def test_a_date_of_birth_in_hl7s_form_can_be_less_precise(sent, said, born):
    _, patient, loss = order_only(sent, ("|19680912|", f"|{said}|"))
    assert patient["birthDate"] == born and "date of birth" not in loss
    assert one(adapter().handle_inbound(change(sent, "|19680912|", f"|{said}|"))["bundle"], "Patient")["birthDate"] == "1968-09-12"


@pytest.mark.parametrize("said", ["1969", "196810", "1968-09-13", "9/13/1968", "19690912T0800", "19690912 08:00", "19690912garbage", "18990912",
                                  "19690912080000Z", "21010912"])
def test_another_date_of_birth_is_another_patient_however_it_is_written(sent, said):
    with pytest.raises(ValueError, match="different patients: birth date"):
        adapter().handle_inbound(change(sent, "|19680912|", f"|{said}|"))


@pytest.mark.parametrize("damaged", ["1", "19", "196", "1968091"])
def test_a_damaged_date_of_birth_in_the_note_fits_nobody(sent, damaged):
    env = change(sent, 'birthTime value="19680912"', f'birthTime value="{damaged}"', document=True)
    with pytest.raises(ValueError, match="different patients: birth date"):
        adapter().handle_inbound(env)
    result = adapter().handle_inbound(change(env, "|19680912|", "||"))
    assert "birthDate" not in one(result["bundle"], "Patient")
    assert "date of birth in the document can not be read" in " ".join(result["loss_notes"])


@pytest.mark.parametrize("shorter", ["1968", "196809"])
def test_the_more_exact_date_of_birth_is_carried(sent, shorter):
    env = change(sent, 'birthTime value="19680912"', f'birthTime value="{shorter}"', document=True)
    assert one(adapter().handle_inbound(env)["bundle"], "Patient")["birthDate"] == "1968-09-12"


def package(sent, *births: str, name: str = "") -> dict:
    """An order without a date of birth, and a note for each of `births`. The last note can be about another `name`."""
    notes = [change(sent, 'birthTime value="19680912"', f'birthTime value="{b}"', document=True) for b in births]
    if name:
        notes[-1] = change(notes[-1], "<family>Brooks</family>", f"<family>{name}</family>", document=True)
    return change(sent, "|19680912|", "||") | {"documents": [x["documents"][0] | {"id": str(n)} for n, x in enumerate(notes)]}


@pytest.mark.parametrize("births", [("1968091", "19690912"), ("19", "19690912"), ("1968", "19680912", "19681231"),
                                    ("196809", "19680912", "19680913"), ("", "19680912", "19690912")])
def test_notes_with_different_dates_of_birth_are_refused(sent, births):
    with pytest.raises(ValueError, match="two of the documents are about different patients: birth date"):
        adapter().handle_inbound(package(sent, *births))


def test_notes_whose_dates_of_birth_fit_are_accepted(sent):
    assert adapter().handle_inbound(package(sent, "1968", "196809", "19680912"))["bundle"]


def test_another_name_in_a_further_note_is_reported(sent):
    loss = " ".join(adapter().handle_inbound(package(sent, "19680912", "19680912", name="Miller"))["loss_notes"])
    assert "two of the documents have the same patient number, and a different family name" in loss


# ------------------------------------------------------------ more than one note in a package
def section(code: str, title: str, text: str, entries: str = "") -> str:
    return (f'<component><section><code code="{code}" codeSystem="2.16.840.1.113883.6.1"/><title>{title}</title>'
            f"<text>{text}</text>{entries}</section></component>")


def taken(name: str, code: str, status: str = "active") -> str:
    return section("10160-0", "Medications", f'<list><item ID="m1">{name}</item></list>',
                   f'<entry><substanceAdministration><text><reference value="#m1"/></text><statusCode code="{status}"/><consumable>'
                   f'<manufacturedProduct><manufacturedMaterial><code code="{code}" codeSystem="2.16.840.1.113883.6.88"/>'
                   "</manufacturedMaterial></manufacturedProduct></consumable></substanceAdministration></entry>")


def reacts_to(text: str) -> str:
    return section("48765-2", "Allergies", f"<list><item>{text}</item></list>")


def paper(title: str, day: str, family: str, *sections: str) -> dict:
    return {"id": f"{title}.xml", "mime_type": "text/xml", "content": (
        f'<ClinicalDocument xmlns="urn:hl7-org:v3" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><title>{title}</title>'
        f'<effectiveTime value="{day}"/><recordTarget><patientRole><patient><name><given>Angela</given><family>Brooks</family></name>'
        f'<birthTime value="19680912"/></patient></patientRole></recordTarget><author><time value="{day}"/><assignedAuthor>'
        f'<assignedPerson><name><given>A</given><family>{family}</family></name></assignedPerson></assignedAuthor></author>'
        f"<component><structuredBody>{''.join(sections)}</structuredBody></component></ClinicalDocument>")}


def read(sent, *documents: dict) -> tuple[dict, str]:
    result = adapter().handle_inbound(sent | {"documents": list(documents)})
    return result["bundle"], " ".join(result["loss_notes"])


def told(resource: dict) -> str:
    return " ".join(n["text"] for n in resource.get("note", []))


def test_every_note_in_a_package_is_read_and_each_fact_says_its_note(sent):
    b, loss = read(sent, paper("Referral note", "20270202", "Voss", section("42349-1", "Reason", "Oral evaluation"), taken("Warfarin", "11289")),
                   paper("Cardiology note", "20260110", "Heart", section("42349-1", "Reason", "Chest pain"), taken("Clopidogrel", "32968"),
                         section("11450-4", "Problems", "<list><item>Angina</item></list>"), section("8716-3", "Vital signs", "BP 150/90")))
    drugs = {m["medicationCodeableConcept"]["text"]: m for m in every(b, "MedicationRequest")}
    assert '"Referral note" of 2027-02-02 (note 1 of 2)' in told(drugs["Warfarin"])
    assert '"Cardiology note" of 2026-01-10 (note 2 of 2)' in told(drugs["Clopidogrel"]) and "Cardiology" in told(one(b, "Condition"))
    lists = every(b, "List")                    # each note keeps its own list, with its own date
    assert [(len(x["entry"]), x["date"][:10], x["note"][0]["text"].split('"')[1]) for x in lists] == [
        (1, "2027-02-02", "Referral note"), (1, "2026-01-10", "Cardiology note")]
    sr = one(b, "ServiceRequest")
    assert [r["text"] for r in sr["reasonCode"]] == ["Oral evaluation"]
    notes = [n["text"] for n in sr["note"]]
    assert any("Cardiology" in n and "Chest pain" in n for n in notes) and any("Cardiology" in n and "BP 150/90" in n for n in notes)
    assert "The package has 2 notes" in loss and "Only the first" not in loss


def test_who_wrote_each_note_is_told_apart(sent):
    b, _ = read(sent, paper("Referral note", "202702021100-0500", "Voss", taken("Warfarin", "11289")), paper("Cardiology note", "202601101100-0500", "Heart", taken("Clopidogrel", "32968")))
    urls = {e["fullUrl"]: e["resource"] for e in b["entry"]}
    wrote = lambda url: urls[urls[url].get("practitioner", {}).get("reference", url)]["name"][0]["family"]
    first, second = every(b, "DocumentReference")
    assert (wrote(first["author"][0]["reference"]), wrote(second["author"][0]["reference"])) == ("Voss", "Heart")
    assert (first["date"][:10], second["date"][:10]) == ("2027-02-02", "2026-01-10")
    drug = next(u for u, r in urls.items() if r["resourceType"] == "MedicationRequest" and "Clopidogrel" in str(r["medicationCodeableConcept"]))
    said = [p for p in every(b, "Provenance") if {"reference": drug} in p["target"]]
    assert len(said) == 1 and "Heart" in [wrote(a["who"]["reference"]) for a in said[0]["agent"]
                                          if a["type"]["coding"][0]["code"] == "author" and urls[a["who"]["reference"]]["resourceType"] != "Organization"]


def test_two_notes_that_disagree_about_one_drug(sent):
    b, loss = read(sent, paper("New", "20270202", "Voss", taken("Warfarin", "11289")), paper("Old", "20260110", "Heart", taken("Warfarin", "11289", "aborted")))
    assert len(every(b, "MedicationRequest")) == 2 and "Warfarin stands in more than one note, and the notes do not say exactly the same" in loss


def test_the_same_fact_in_two_notes_is_carried_once(sent):
    same = taken("Warfarin", "11289"), section("11450-4", "Problems", "<list><item>Angina</item></list>"), reacts_to("Latex")
    b, loss = read(sent, paper("New", "20270202", "Voss", *same), paper("Old", "20260110", "Heart", *same))
    for kind in ("MedicationRequest", "Condition", "AllergyIntolerance"):
        assert '"New"' in told(one(b, kind)) and 'The same in "Old"' in told(one(b, kind))
    first, second = every(b, "List")
    assert first["entry"] == second["entry"] and "stands in more than one note" not in loss
    urls = {e["fullUrl"] for e in b["entry"]}
    assert all(r in urls for r in re.findall(r'"reference": "(urn:uuid:[^"]+)"', json.dumps(b)))


@pytest.mark.parametrize("old", ["", supply(author("2199999915", "Other", "20250101")), supply(author("2199999907", "First", "20250101"))])
def test_two_prescribers_of_one_drug_both_stay(sent, old):
    drug_by = lambda order: taken("Warfarin", "11289").replace("</consumable>", "</consumable>" + order)
    first = supply(author("2199999907", "First", "20230101"))
    b, loss = read(sent, paper("New", "20270202", "Voss", drug_by(first)), paper("Old", "20260110", "Heart", drug_by(old)))
    assert len(every(b, "MedicationRequest")) == 2 and "Warfarin stands in more than one note" in loss
    b, _ = read(sent, paper("New", "20270202", "Voss", drug_by(first)), paper("Old", "20260110", "Heart", drug_by(first)))
    assert person(b, one(b, "MedicationRequest")["requester"])["name"][0]["family"] == "First"


def test_what_an_older_note_lists_is_not_shown_as_todays(sent):
    ended = taken("Warfarin", "11289").replace("<consumable>", '<effectiveTime xsi:type="IVL_TS"><low value="20200101"/><high value="20200630"/></effectiveTime><consumable>')
    b, loss = read(sent, paper("New", "20270202", "Voss", section("11450-4", "Problems", "<list><item>Gout</item></list>")),
                   paper("Old", "20200115", "Heart", ended, section("11450-4", "Problems", "<list><item>Angina</item></list>")))
    assert one(b, "MedicationRequest")["status"] != "active" and not every(b, "List")
    assert '"Old" of 2020-01-15 (note 2 of 2) is older than the newest note, which is of 2027-02-02. Only this note gives as current: Angina.' in loss
    urls = {e["fullUrl"]: e["resource"] for e in b["entry"]}
    assert [urls[x["reference"]]["code"]["text"] for x in one(b, "ServiceRequest")["reasonReference"]] == ["Gout"]


def test_two_doses_of_one_drug_are_not_called_the_same(sent):
    dose = lambda x: section("10160-0", "Medications", f"<list><item>Insulin glargine {x} units at night</item></list>")
    _, loss = read(sent, paper("New", "20270202", "Voss", taken("Warfarin", "11289"), dose(10)), paper("Old", "20260110", "Heart", taken("Warfarin", "11289", "aborted"), dose(40)))
    assert "same details" not in loss and "different comments" not in loss and "do not say exactly the same" in loss


def test_each_author_acts_for_their_own_practice(sent):
    where = lambda doc, name: doc | {"content": doc["content"].replace("</assignedPerson>", f"</assignedPerson><representedOrganization><name>{name}</name></representedOrganization>", 1)}
    for second in ("Heart", "Voss"):            # another person, and the same name in another practice
        b, _ = read(sent, where(paper("New", "20270202", "Voss", taken("Warfarin", "11289")), "Kidney Center"),
                    where(paper("Old", "20260110", second, taken("Clopidogrel", "32968")), "City Hospital"))
        urls = {e["fullUrl"]: e["resource"] for e in b["entry"]}
        said = [urls[a.get("onBehalfOf", a["who"])["reference"]]["name"] for p in every(b, "Provenance") for a in p["agent"]
                if a["type"]["coding"][0]["code"] == "author"]      # without an NPI, the practice itself is the author
        assert said == ["Kidney Center", "City Hospital"], second


def test_another_address_phone_or_language_in_a_further_note_is_told(sent):
    new, old = paper("New", "20270202", "Voss"), paper("Old", "20260110", "Heart")
    old["content"] = old["content"].replace("<patient>", '<addr><streetAddressLine>9 Elm St</streetAddressLine></addr><telecom value="tel:+1-617-555-0199"/><patient>', 1)
    _, loss = read(sent, new, old)
    assert "another address" in loss and "9 Elm St" in loss and "another phone or email" in loss and "555-0199" in loss


def test_the_note_that_calls_itself_a_referral_note_is_the_referral_note(sent):
    summary, referral = paper("Summary", "20250101", "Heart", section("42349-1", "Reason", "Chest pain")), paper("Referral", "20270202", "Voss")
    referral["content"] = re.sub(r"<title>", '<code code="57133-1" codeSystem="2.16.840.1.113883.6.1"/><title>', re.sub(r"<code code=\"[^>]*/>(?=\s*<title>Referral)", "", referral["content"]), count=1)
    b, _ = read(sent, summary, referral)
    assert "Chest pain" not in str(one(b, "ServiceRequest").get("reasonCode")) and "Chest pain" in str(one(b, "ServiceRequest")["note"])
    assert "note 1 of 2" in str([d for d in every(b, "DocumentReference")]) or 'From "Summary"' in str(one(b, "ServiceRequest")["note"])


def test_of_two_referral_notes_the_newest_counts(sent):
    a_note = lambda title, day, why: (lambda d: d | {"content": d["content"].replace("<title>", '<code code="57133-1" codeSystem="2.16.840.1.113883.6.1"/><title>', 1)})(
        paper(title, day, "Voss", section("42349-1", "Reason", why)))
    old, new = a_note("Old", "20200115", "Wisdom tooth"), a_note("New", "20270202", "Oral evaluation")
    for order in ((old, new), (new, old)):
        b, _ = read(sent, *order)
        assert [r["text"] for r in one(b, "ServiceRequest")["reasonCode"]] == ["Oral evaluation"]


def test_no_allergy_in_one_note_and_one_in_the_other(sent):
    _, loss = read(sent, paper("New", "20270202", "Voss", reacts_to("No known allergies")), paper("Old", "20260110", "Heart", reacts_to("Penicillin")))
    assert "do not agree about allergies" in loss and "No known allergies" in loss and "Penicillin" in loss
    _, loss = read(sent, paper("New", "20270202", "Voss", reacts_to("Latex")), paper("Old", "20260110", "Heart", reacts_to("No allergy to eggs")))
    assert "do not agree about allergies" not in loss


def test_the_note_with_sections_is_the_referral_note(sent):
    scan = {"id": "scan.xml", "mime_type": "text/xml", "content": paper("Scan", "20270101", "Heart")["content"].replace(
        "<structuredBody></structuredBody>", '<nonXMLBody><text mediaType="application/pdf" representation="B64">JVBERi0xLjQ=</text></nonXMLBody>')}
    b, loss = read(sent, scan, paper("Referral note", "20270202", "Voss", section("42349-1", "Reason", "Oral evaluation")))
    assert one(b, "ServiceRequest")["reasonCode"][0]["text"] == "Oral evaluation" and "PDF is attached as sent" in loss
    assert len(every(b, "DocumentReference")) == 2


def test_a_letter_and_a_form_beside_the_note_stay_attached(sent):
    letter = {"id": "letter.txt", "mime_type": "text/plain", "content": "She is anxious about needles."}
    form = {"id": "form.png", "mime_type": "image/png", "encoding": "base64", "content": "iVBORw0KGgo="}
    b, loss = read(sent, paper("Referral note", "20270202", "Voss", taken("Warfarin", "11289")), letter, form)
    assert len(every(b, "DocumentReference")) == 3 and "anxious about needles" in str(one(b, "ServiceRequest")["note"])
    assert "The image is attached as sent. The bridge did not read it." in loss and "notes. All are read" not in loss
    assert "note 1 of" not in str(b)


def test_one_note_reads_as_before(sent):
    b, loss = read(sent, *sent["documents"])
    assert "(note 1 of" not in str(b) + loss and len(every(b, "Provenance")) == 1


# ---------------------------------------------------------- race, ethnicity and birth sex, when sent
CDC = "2.16.840.1.113883.6.238"


def about_her(sent, people: str = "", social: str = "", order: str = "") -> tuple[dict, str]:
    doc = paper("Referral note", "20270202", "Voss", section("29762-2", "Social history", "Text", social))
    doc["content"] = doc["content"].replace("</patient>", people + "</patient>").replace("<ClinicalDocument ", '<ClinicalDocument xmlns:sdtc="urn:hl7-org:sdtc" ')
    env = sent
    if order:
        pid = next(x for x in sent["hl7v2"].split("\r") if x.startswith("PID"))
        fields = (pid.split("|") + [""] * 30)[:31]
        fields[10], fields[22] = order.split("|")
        env = change(sent, pid, "|".join(fields).rstrip("|"))
    b, loss = read(env, doc)
    return {x["url"].rsplit("us-core-")[-1]: x for x in one(b, "Patient").get("extension", [])}, loss


def picked(extension: dict) -> list[tuple]:
    return [(x["url"], x["valueCoding"]["code"]) if "valueCoding" in x else ("text", x["valueString"]) for x in extension["extension"]]


def test_race_ethnicity_and_birth_sex_are_carried(sent):
    got, _ = about_her(sent, f'<raceCode code="2106-3" displayName="White" codeSystem="{CDC}"/><sdtc:raceCode code="2108-9" displayName="European" codeSystem="{CDC}"/>'
                       f'<ethnicGroupCode code="2186-5" displayName="Not Hispanic or Latino" codeSystem="{CDC}"/>',
                       f'<entry><observation><code code="76689-9" codeSystem="2.16.840.1.113883.6.1"/><value xsi:type="CD" code="F" codeSystem="2.16.840.1.113883.5.1"/></observation></entry>')
    assert picked(got["race"]) == [("ombCategory", "2106-3"), ("detailed", "2108-9"), ("text", "White, European")]
    assert picked(got["ethnicity"]) == [("ombCategory", "2186-5"), ("text", "Not Hispanic or Latino")] and got["birthsex"]["valueCode"] == "F"


@pytest.mark.parametrize("race, want", [
    ('nullFlavor="NI"', None), ('nullFlavor="ASKU"', [("ombCategory", "ASKU"), ("text", "Asked but unknown")]),
    ('code="W" codeSystem="2.999.5" displayName="White"', [("text", "White")]),
    (f'code="2131-1" codeSystem="{CDC}" displayName="Other Race"', [("text", "Other Race")])])
def test_a_race_that_is_not_known_or_not_in_the_list(sent, race, want):
    got, loss = about_her(sent, f"<raceCode {race}/>")
    assert (picked(got["race"]) if "race" in got else None) == want and "race" not in loss


def test_race_from_the_order(sent):
    got, _ = about_her(sent, order="2028-9^Asian^CDCREC~2054-5^Black^HL70005|2135-2^Hispanic^HL70189")
    assert picked(got["race"]) == [("ombCategory", "2028-9"), ("ombCategory", "2054-5"), ("text", "Asian, Black")] and "ethnicity" in got
    got, _ = about_her(sent, order="2028-9^Asian^L|")
    assert picked(got["race"]) == [("text", "Asian")]                     # the sender's own list: words only
    got, loss = about_her(sent, f'<raceCode code="2106-3" displayName="White" codeSystem="{CDC}"/>', order="2028-9^Asian^CDCREC|")
    assert picked(got["race"])[0] == ("ombCategory", "2106-3") and "The order says something else about the patient's race" in loss
