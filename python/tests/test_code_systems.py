"""A code is never sent under the name of another code system (#56)."""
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


def test_the_demo_page_does_the_same():
    form = {"diagnoses": [{"code": "12345", "system": "house codes", "display": "Words"}, {"code": "109564008", "system": "snomed", "display": "Caries"}]}
    import json
    cda = page(f"P.referralNoteCda(P.richReferral('REF-UI', {json.dumps(form)}, 'medical'))")
    assert 'code="12345"' not in cda and "Words (12345)" in cda and f'code="109564008" codeSystem="{SNOMED}"' in cda
