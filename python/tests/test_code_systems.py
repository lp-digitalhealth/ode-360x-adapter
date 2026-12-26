"""A code is never sent under the name of another code system (#56)."""
import json
import re
import xml.etree.ElementTree as ET

import pytest

from ode_adapter import config, fhir_to_ccda, referral_fhir
from test_demo_page import page

ICD, SNOMED, CDT = "2.16.840.1.113883.6.90", "2.16.840.1.113883.6.96", "2.16.840.1.113883.6.13"


def sent(**rich):
    """(the codings in the FHIR, the (code, OID) pairs in the document, its text, the loss notes)"""
    rich = {"referral_id": "R", "direction": "dental-to-dental", "patient": {"given": "A", "family": "B"}} | rich
    bundle = referral_fhir.build_referral_bundle(rich)
    cda, loss = fhir_to_ccda.build_referral_note(rich=rich)
    kinds = {"Condition": "code", "ServiceRequest": "code", "MedicationRequest": "medicationCodeableConcept"}
    concepts = [e["resource"][kinds[e["resource"]["resourceType"]]] for e in bundle["entry"] if e["resource"]["resourceType"] in kinds]
    root = ET.fromstring(cda)
    pairs = {(x.get("code"), x.get("codeSystem")) for x in root.iter() if x.get("code")}
    return concepts, pairs, re.sub(r"\s+", " ", " ".join(root.itertext())), " ".join(loss)


def diagnosis(code, system=None, display="Words of the dentist"):
    return sent(diagnoses=[{"code": code, "display": display} | ({"system": system} if system is not None else {})])


@pytest.mark.parametrize("system", ["snomed", "SNOMED CT", "http://snomed.info/sct", "https://snomed.info/sct/", SNOMED, f"urn:oid:{SNOMED}"])
def test_snomed_stays_snomed(system):
    concepts, pairs, _, loss = diagnosis("109564008", system)
    assert concepts[0]["coding"][0]["system"] == config.SYS_SNOMED
    assert ("109564008", SNOMED) in pairs and "109564008" not in loss


@pytest.mark.parametrize("system", [None, "", "icd10", "ICD-10", "ICD-10-CM", config.SYS_ICD10, ICD, f"urn:oid:{ICD}"])
def test_icd_stays_icd(system):
    concepts, pairs, _, loss = diagnosis("K13.79", system)
    assert concepts[0]["coding"][0]["system"] == config.SYS_ICD10
    assert ("K13.79", ICD) in pairs and "K13.79" not in loss


@pytest.mark.parametrize("code, system", [("K1379", None), ("C01", None), ("K13.79", "ICD"), ("k13.79", "  "), ("S02.5XXA", None)])
def test_what_was_rightly_icd_before_still_is(code, system):
    assert (code, ICD) in diagnosis(code, system)[1]


@pytest.mark.parametrize("item, usual, system", [
    ({"code": "99242"}, config.SYS_CPT, config.SYS_CPT), ({"code": "0001F"}, config.SYS_CPT, config.SYS_CPT), ({"code": "D7140"}, config.SYS_CPT, None),
    ({"code": "306206005"}, config.SYS_CPT, None), ({"code": "1116635"}, config.SYS_RXNORM, config.SYS_RXNORM), ({"code": "0093-7146-56"}, config.SYS_RXNORM, None),
    ({"code": "99242", "system": " "}, config.SYS_CPT, config.SYS_CPT)])
def test_a_code_without_a_system_must_look_like_the_usual_one(item, usual, system):
    assert config.system_of(item, usual) == system


@pytest.mark.parametrize("code, system", [("12345", "house codes"), ("K13.79", "icd9"), ("109564008", None), ("D0150", None), ("109564008", "  ")])
def test_an_unknown_system_gets_no_label(code, system):
    concepts, pairs, text, loss = diagnosis(code, system)
    assert concepts[0] == {"text": "Words of the dentist"}
    assert code not in {c for c, _ in pairs}
    assert f"Words of the dentist ({code})" in text and f"the code {code} is not sent as a code" in loss


def test_an_address_that_is_not_known_here_stays_as_sent():
    concepts, pairs, text, loss = diagnosis("K13", "http://hl7.org/fhir/sid/icd-10")       # WHO's, not ICD-10-CM
    assert concepts[0]["coding"][0]["system"] == "http://hl7.org/fhir/sid/icd-10"
    assert "K13" not in {c for c, _ in pairs} and "(K13)" in text and "no name for its system" in loss
    assert ("X1", "1.2.3.4") in diagnosis("X1", "urn:oid:1.2.3.4")[1]


@pytest.mark.parametrize("system", ["cdt", config.SYS_CDT, CDT])
def test_cdt_is_words_in_the_document(system):
    _, pairs, text, _ = diagnosis("D0150", system)
    assert "D0150" not in {c for c, _ in pairs} and "Dental diagnosis (CDT): Words of the dentist" in text


def test_services_and_medications():
    concepts, pairs, _, loss = sent(service={"code": "306206005", "system": "http://snomed.info/sct", "display": "Referral"},
                                    medications=[{"code": "1", "system": "house codes", "display": "Warfarin"},
                                                 {"code": "387458008", "system": "snomed", "display": "Aspirin"}, {"code": "855332", "display": "Warfarin 5 mg"}])
    systems = {(c.get("coding") or [{}])[0].get("code"): (c.get("coding") or [{}])[0].get("system") for c in concepts}
    assert systems == {"306206005": config.SYS_SNOMED, None: None, "387458008": config.SYS_SNOMED, "855332": config.SYS_RXNORM}
    assert {("306206005", SNOMED), ("387458008", SNOMED), ("855332", "2.16.840.1.113883.6.88")} <= pairs
    assert "1" not in {c for c, _ in pairs} and "Medication 'Warfarin': the code 1 is not sent as a code" in loss
    _, pairs, text, loss = sent(service={"code": "77", "system": "house codes", "display": "Evaluation"})
    assert "77" not in {c for c, _ in pairs} and "Requested: Evaluation (77)" in text and "77" in loss
    assert 'displayName="77"' in fhir_to_ccda.build_referral_note(rich={"service": {"code": "77", "system": "house"}})[0]


@pytest.mark.parametrize("kind, code, system", [
    ("diagnoses", c, s) for c, s in [("12345", "house codes"), ("109564008", "snomed"), ("109564008", "SNOMED CT"), ("109564008", config.SYS_SNOMED), ("K13.79", "ICD-10"),
                                    ("K1379", ""), ("D0150", ""), ("109564008", ""), ("D0150", config.SYS_CDT), ("K13.79", ICD), ("K13.79", "ICD")]] + [
    ("medications", c, s) for c, s in [("855332", ""), ("0093-7146-56", ""), ("387458008", "snomed"), ("855332", config.SYS_RXNORM)]] + [
    ("service", c, s) for c, s in [("99242", ""), ("D7140", ""), ("D7140", "cdt"), ("G0101", config.SYS_HCPCS)]])
def test_the_demo_page_labels_a_code_as_the_bridge_does(kind, code, system):
    item = {"code": code, "system": system, "display": "Words"}
    form = {kind: item if kind == "service" else [item]}
    if kind == "service" and not system:            # the page fills in the system of its example
        rich = f"Object.assign(P.richReferral('R', {{}}, 'medical'), {json.dumps(form)})"
    else:
        rich = f"P.richReferral('R', {json.dumps(form)}, 'medical')"
    found = {(x.get("code"), x.get("codeSystem")) for x in ET.fromstring(page(f"P.referralNoteCda({rich})")).iter() if x.get("code") == code}
    assert found == {pair for pair in sent(**form)[1] if pair[0] == code}
