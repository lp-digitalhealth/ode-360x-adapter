"""Requests that are valid and unlike the reference ones: what the audit of sprint 4 found.

A wrong answer here is a clinical one: a stopped drug shown as current, a reaction that vanishes,
two patients in one file. The reference messages (test_request_to_fhir.py) have none of these.
"""
from __future__ import annotations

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


@pytest.mark.parametrize("line, kept, priority", [
    ("Priority: urgent", False, "urgent"), ("Priority: urgent - uncontrolled bleeding since Monday", True, None),
    ("Priority: High, within 48 hours", True, None)])
def test_a_priority_line_keeps_what_else_it_says(line, kept, priority):
    b, _ = note("42349-1", f"<paragraph>Please see.</paragraph><paragraph>{line}</paragraph>")
    sr = one(b, "ServiceRequest")
    assert (line in sr["reasonCode"][0]["text"], sr.get("priority")) == (kept, priority)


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
    assert "Only the first C-CDA is read" in " ".join(adapter().handle_inbound(sent | {"documents": sent["documents"] + [same]})["loss_notes"])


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
    assert "focus" not in task and len(task["identifier"]) == 2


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


def test_raw_is_the_message_as_received():
    need_messages()
    a = adapter("01-request-coded")
    assert a.store.get(REFERRAL).received == raw("01-request-coded") and "received" not in a.store.all()[0]
