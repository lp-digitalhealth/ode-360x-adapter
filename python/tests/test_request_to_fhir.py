"""The referral request in each of the five forms a practice sends (ohia-test-data, 360x).

What must hold for all of them: nothing is lost, no code is made up, and the original is attached.
The facts are read from the test data's own records, not from the bridge.
"""
from __future__ import annotations

import base64
import json
import re

import pytest

from kidney import MESSAGES, REFERRAL, REQUESTS, SET, adapter, envelope, need_messages
from ode_adapter import config
from ode_adapter.request_to_fhir import transform_request
from ode_adapter.xdm import XdmDocument

ORIGINAL = {"03c-request-plain-letter": "letter.txt"}
SNOMED, ICD10, RXNORM = config.SYS_SNOMED, config.SYS_ICD10, config.SYS_RXNORM


@pytest.fixture(scope="module", autouse=True)
def _messages_are_there():
    need_messages()


def convert(folder: str) -> dict:
    return adapter().handle_inbound(envelope(folder))


def every(bundle: dict, kind: str) -> list[dict]:
    return [e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == kind]


def one(bundle: dict, kind: str) -> dict:
    found = every(bundle, kind)
    assert len(found) == 1, kind
    return found[0]


def codes(node) -> set[tuple[str, str]]:
    """Every (system, code) anywhere in it."""
    out = set()
    if isinstance(node, dict):
        if "system" in node and "code" in node:
            out.add((node["system"], node["code"]))
        for value in node.values():
            out |= codes(value)
    elif isinstance(node, list):
        for value in node:
            out |= codes(value)
    return out


def words(bundle: dict) -> str:
    """All text a person can read in the resources, without the attached files."""
    out = []

    def walk(node, key=""):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, list):
            for v in node:
                walk(v, key)
        elif isinstance(node, str) and key not in ("data", "hash"):
            out.append(node)
    walk(bundle)
    return re.sub(r"\s+", " ", " ".join(out))


FACTS = [  # what the patient's dentist must be able to read, whatever the form
    "Oral evaluation before kidney transplant",
    "End-stage renal disease", "Dependence on renal dialysis", "Type 2 diabetes with diabetic chronic kidney disease",
    "Hypertensive chronic kidney disease, stage 5 or end-stage renal disease", "Long-term insulin use",
    "Insulin glargine", "Amlodipine", "Carvedilol", "Aspirin (low dose, daily, over the counter)", "Clopidogrel (Plavix)",
    "Atorvastatin", "Sevelamer carbonate", "Cinacalcet", "Heparin (during dialysis only)", "Epoetin alfa (at dialysis)",
    "No known drug allergies", "hemodialysis for 14 months", "no dental care in more than three years",
    "left forearm fistula. No blood pressure cuff or IV on the left arm", "contact our office about bleeding risk before any extraction",
    "Humana Medicare Advantage", "Supplemental dental benefit", "H12345678"]


@pytest.mark.parametrize("folder", REQUESTS)
def test_no_fact_is_lost(folder):
    result = convert(folder)
    said = words(result["bundle"])
    if folder.startswith("03b"):          # the facts are inside the PDF, attached as sent
        docs = one(result["bundle"], "DocumentReference")["content"]
        pdf = base64.b64decode(docs[1]["attachment"]["data"])
        assert docs[1]["attachment"]["contentType"] == "application/pdf"
        assert pdf == (MESSAGES / folder / "letter.pdf").read_bytes()
        facts = [f for f in FACTS if f.startswith(("Oral", "Humana", "Supp", "H123"))]
    else:
        facts = FACTS
    assert [f for f in facts if f not in said] == []


@pytest.mark.parametrize("folder", REQUESTS)
def test_the_original_is_attached_unchanged(folder):
    b = convert(folder)["bundle"]
    doc = one(b, "DocumentReference")
    sent = (MESSAGES / folder / ORIGINAL.get(folder, "document.xml")).read_bytes()
    assert base64.b64decode(doc["content"][0]["attachment"]["data"]) == sent
    assert config.PROFILE_ODE_DOCUMENT in doc["meta"]["profile"]
    url = next(e["fullUrl"] for e in b["entry"] if e["resource"] is doc)
    assert {"reference": url} in one(b, "ServiceRequest")["supportingInfo"]
    assert url == one(b, "Task")["input"][0]["valueReference"]["reference"]


@pytest.mark.parametrize("folder", REQUESTS)
def test_no_clinical_code_is_made_up(folder):
    """Every SNOMED CT, ICD-10-CM, RxNorm, CPT or CDT code was sent, or is one of two fixed ones."""
    b = convert(folder)["bundle"]
    path = MESSAGES / folder / "document.xml"
    sent = path.read_text(encoding="utf-8") if path.exists() else ""
    clinical = {(s, c) for s, c in codes(b) if s in (SNOMED, ICD10, RXNORM, config.SYS_CPT, config.SYS_CDT, config.SYS_HCPCS)}
    fixed = {(SNOMED, "103696004")}                    # the guide's category of every referral
    if folder == "01-request-coded":
        fixed.add((SNOMED, "409137002"))               # HL7's map of the coded "no drug allergy"
    assert {c for c in clinical - fixed if f'code="{c[1]}"' not in sent} == set()
    assert (clinical - fixed == set()) == (folder != "01-request-coded")
    assert not {c for s, c in codes(b) if s == config.SYS_CDT}


def test_coded_request_keeps_every_code_with_the_words():
    b = convert("01-request-coded")["bundle"]
    records = {n: json.loads((SET / "uc08-kidney-records" / f"{n}.json").read_text("utf-8")) for n in ("problem", "medication")
               } if (SET / "uc08-kidney-records").is_dir() else None
    problems = {c["code"]["text"]: codes(c["code"]) for c in every(b, "Condition")}
    drugs = [codes(m["medicationCodeableConcept"]) for m in every(b, "MedicationRequest")]
    assert len(problems) == 5 and len(drugs) == 10
    if records:
        assert problems == {p["name"]: {(ICD10, p["icd10"])} | ({(SNOMED, p["snomed"])} if p["snomed"] else set())
                            for p in records["problem"]}
        assert drugs == [{(RXNORM, m["rxnorm"])} for m in records["medication"]]
    assert next(c for c in every(b, "Condition") if "dialysis" in c["code"]["text"])["onsetDateTime"] == "2025-12"
    assert all(m["intent"] == "plan" and m["reportedBoolean"] for m in every(b, "MedicationRequest"))


def test_the_senders_names_for_codes_are_words_not_official_names():
    b = convert("01-request-coded")["bundle"]
    for kind, element in (("Condition", "code"), ("MedicationRequest", "medicationCodeableConcept"), ("PractitionerRole", "specialty")):
        for r in (x for x in every(b, kind) if element in x):
            code = r[element][0] if element == "specialty" else r[element]
            assert code["text"] and not any("display" in c for c in code["coding"])
    diabetes = next(c for c in every(b, "Condition") if "E11.22" in json.dumps(c))
    assert "771000119108: Chronic kidney disease due to type 2 diabetes mellitus" in diabetes["note"][0]["text"]
    assert "_names" not in json.dumps(b)


@pytest.mark.parametrize("folder", REQUESTS)
def test_the_author_of_the_document_is_a_us_core_resource(folder):
    b = convert(folder)["bundle"]
    author = one(b, "DocumentReference")["author"][0]["reference"]
    found = next(e["resource"] for e in b["entry"] if e["fullUrl"] == author)
    assert "us-core" in found["meta"]["profile"][0]
    assert found["resourceType"] == ("Practitioner" if folder.startswith("03c") else "PractitionerRole")


def test_no_known_drug_allergies_never_becomes_a_drug_allergy():
    allergy = one(convert("01-request-coded")["bundle"], "AllergyIntolerance")
    assert codes(allergy["code"]) == {(SNOMED, "409137002")}
    assert allergy["code"]["text"].startswith("No known drug allergies")


def test_text_request_is_text_and_says_so():
    result = convert("02-request-semi-structured")
    b = result["bundle"]
    for kind, element, count in (("Condition", "code", 5), ("MedicationRequest", "medicationCodeableConcept", 10),
                                 ("AllergyIntolerance", "code", 1)):
        found = every(b, kind)
        assert len(found) == count
        assert all(set(r[element]) == {"text"} and "no code" in r["note"][0]["text"] for r in found)
    listed = " ".join(result["loss_notes"])
    # a practice reads this note on a page, so it is in plain words
    assert "which benefit pays (dental or medical)" in listed and "billing rail" not in listed and "inextricable" not in listed
    assert all(x in listed for x in ("Not coded by the sender", "Clopidogrel (Plavix)", "Long-term insulin use"))
    assert "Not coded by the sender" in one(b, "Task")["note"][0]["text"]


@pytest.mark.parametrize("folder", REQUESTS)
def test_what_is_not_standard_360x_is_marked(folder):
    result = convert(folder)
    marked = folder.startswith("03")
    texts = (" ".join(result["loss_notes"]), one(result["bundle"], "DocumentReference")["description"],
             one(result["bundle"], "Task")["note"][0]["text"])
    assert [("Not standard 360X" in t) for t in texts] == [marked] * 3


@pytest.mark.parametrize("folder", REQUESTS)
def test_the_referral_itself(folder):
    b = convert(folder)["bundle"]
    sr, task = one(b, "ServiceRequest"), one(b, "Task")
    assert sr["meta"]["profile"] == [config.PROFILE_ODE_MED_TO_DENTAL]
    assert task["meta"]["profile"] == [config.PROFILE_ODE_REFERRAL_TASK]
    for r in (sr, task):
        assert r["identifier"][0] == {"system": "urn:ohia:referral-id", "value": REFERRAL}
        assert r["authoredOn"] == "2027-02-02T11:00:00-05:00" or folder.startswith("03c")
    assert task["businessStatus"]["coding"][0]["code"] == "referral-sent"
    assert set(sr["code"]) == {"text"}                          # 360X carries no code for it
    assert sr["occurrencePeriod"] == {"end": "2027-02-16"}
    assert "priority" not in sr and "priority" not in task      # the date tells how urgent it is
    assert "owner" not in task
    urls = {e["fullUrl"]: e["resource"] for e in b["entry"]}
    asker = urls[urls[sr["requester"]["reference"]]["practitioner"]["reference"]]
    assert (asker["identifier"][0]["value"], asker["name"][0]["family"]) == ("2100000241", "Voss")
    patient = urls[sr["subject"]["reference"]]
    assert {"system": "urn:oid:2.999.360.8.1.1", "value": "KHC-0061142"} in patient["identifier"]
    assert (patient["birthDate"], patient["gender"]) == ("1968-09-12", "female")
    plans = [urls[i["reference"]] for i in sr["insurance"]]
    assert [p["class"][0]["value"] for p in plans] == ["Humana Medicare Advantage", "Supplemental dental benefit"]
    assert all(p["subscriberId"] == "H12345678" and p["period"] == {"start": "2027-01-01", "end": "2027-12-31"} for p in plans)
    assert [urls[p["payor"][0]["reference"]]["name"] for p in plans] == ["Humana", "Humana Dental"]


@pytest.mark.parametrize("folder", REQUESTS)
def test_every_reference_resolves_and_only_us_core_extensions_are_added(folder):
    b = convert(folder)["bundle"]
    urls = {e["fullUrl"] for e in b["entry"]}
    text = json.dumps(b)
    assert set(re.findall(r'"reference": "([^"]+)"', text)) <= urls
    # Angela was asked for her race and ethnicity, and declined. A plain letter has no place for that.
    asked = [] if folder == "03c-request-plain-letter" else [
        {"url": f"http://hl7.org/fhir/us/core/StructureDefinition/us-core-{what}", "extension": [
            {"url": "ombCategory", "valueCoding": {"system": "http://terminology.hl7.org/CodeSystem/v3-NullFlavor", "code": "ASKU"}},
            {"url": "text", "valueString": "Asked but unknown"}]} for what in ("race", "ethnicity")]
    patient = next(e["resource"] for e in b["entry"] if e["resource"]["resourceType"] == "Patient")
    assert patient.pop("extension", []) == asked
    assert "xtension" not in re.sub(r'"(data|hash)": "[^"]*"', "", json.dumps(b))


# ---------------------------------------------------------------- notes unlike the reference
CDA = """<ClinicalDocument xmlns="urn:hl7-org:v3" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<code code="57133-1" codeSystem="2.16.840.1.113883.6.1"/>
<recordTarget><patientRole><id root="2.16.840.1.113883.4.1" extension="999-99-9999"/><id root="2.999.1" extension="A1"/>
<patient><name><given>Test</given><family>Person</family></name><birthTime value="19700101"/></patient></patientRole></recordTarget>
<component><structuredBody><component><section><code code="{loinc}" codeSystem="2.16.840.1.113883.6.1"/><title>Part</title>
<text>{text}</text>{entry}</section></component></structuredBody></component></ClinicalDocument>"""


def note(loinc: str, text: str, entry: str = "") -> tuple[dict, list[str]]:
    loss: list[str] = []
    cda = CDA.format(loinc=loinc, text=text, entry=entry)
    return transform_request([XdmDocument("n", "text/xml", cda)], referral_id="R", loss_notes=loss), loss


def problem(attributes: str, value: str, more: str = "") -> str:
    return (f'<entry><act><entryRelationship><observation {attributes}><text><reference value="#p1"/></text>{more}'
            f'<value xsi:type="CD" {value}/></observation></entryRelationship></act></entry>')


def test_a_problem_the_patient_does_not_have():
    b, _ = note("11450-4", '<list><item ID="p1">No diabetes</item></list>',
                problem('negationInd="true"', 'code="73211009" codeSystem="2.16.840.1.113883.6.96" displayName="Diabetes"'))
    assert codes(one(b, "Condition")["verificationStatus"]) == {(
        "http://terminology.hl7.org/CodeSystem/condition-ver-status", "refuted")}


def test_a_code_without_a_known_system_stays_text():
    b, loss = note("11450-4", '<list><item ID="p1">Odd thing</item></list>', problem("", 'code="123"'))
    assert one(b, "Condition")["code"] == {"text": "Odd thing"} and "Odd thing" in " ".join(loss)


def test_text_beside_the_entries_is_kept():
    b, _ = note("11450-4", '<list><item ID="p1">Asthma</item><item>Latex reaction in 2019</item></list>',
                problem("", 'code="195967001" codeSystem="2.16.840.1.113883.6.96"'))
    assert len(every(b, "Condition")) == 1
    assert "Latex reaction in 2019" in one(b, "ServiceRequest")["note"][0]["text"]


@pytest.mark.parametrize("text, count", [("<paragraph>None reported</paragraph>", 0), ("Denies any", 0),
                                         ("<table><tbody><tr><td>Asthma</td><td>2019</td></tr><tr><td>Gout</td></tr></tbody></table>", 2)])
def test_text_problems(text, count):
    b, _ = note("11450-4", text)
    assert len(every(b, "Condition")) == count
    assert count or one(b, "ServiceRequest")["note"][0]["text"].startswith("Part\n")


def test_other_sections_are_kept_as_text():
    b, loss = note("30954-2", "<paragraph>INR 2.4 on 1 May</paragraph>", "<entry/>")
    assert "INR 2.4" in one(b, "ServiceRequest")["note"][0]["text"] and "structured entries" in " ".join(loss)


def test_a_social_security_number_is_not_copied():
    b, _ = note("11450-4", "x")
    assert [i["value"] for i in one(b, "Patient")["identifier"]] == ["A1"]


def test_an_order_and_a_note_about_two_patients_are_refused():
    env = envelope("01-request-coded")
    env["hl7v2"] = env["hl7v2"].replace("KHC-0061142", "KHC-0061143")
    with pytest.raises(ValueError, match="different patients"):
        adapter().handle_inbound(env)


@pytest.mark.parametrize("content", ["not xml", "<a/>", '<!DOCTYPE x [<!ENTITY a "b">]><ClinicalDocument xmlns="urn:hl7-org:v3"/>'])
def test_unreadable_documents_are_refused(content):
    with pytest.raises(ValueError):
        transform_request([XdmDocument("n", "text/xml", content)], referral_id="R")
