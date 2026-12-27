"""The FHIR of a referral that the dentist places fits the profiles that it names (#66). HL7's validator checks the
same referrals in the build (tools/validate_output.py); here is what it found, one by one."""
from __future__ import annotations

import json

import pytest

from ode_adapter import config
from ode_adapter.hl7v2 import is_npi
from ode_adapter.referral_fhir import US_CORE, build_referral_bundle
from test_demo_page import page
from test_dentists_own_referral import RICH, bridge, of, place
from tools.validate_output import PLACED


def build(**changes):
    loss: list[str] = []
    return build_referral_bundle({"referral_id": "R-1"} | RICH | changes, loss), " ".join(loss)


def one(bundle, kind):
    (found,) = of(bundle, kind)
    return found


def dentist(**who):
    bundle, loss = build(referring_provider=who, rendering_provider=None)
    return of(bundle, "Practitioner"), loss


def test_the_order_says_that_it_is_a_referral():
    assert one(build()[0], "ServiceRequest")["category"][0]["coding"][0]["code"] == "103696004"


def test_practices_and_payers_are_active():
    bundle, _ = build(coverage={"payer": "A plan", "member_id": "7"})
    assert [o["active"] for o in of(bundle, "Organization")] == [True] * 3
    assert all(o["meta"]["profile"] == [US_CORE + "organization"] for o in of(bundle, "Organization"))


def test_a_diagnosis_is_on_the_problem_list_as_in_a_referral_that_comes_in():
    found = one(build()[0], "Condition")
    assert found["meta"]["profile"] == [US_CORE + "condition-problems-health-concerns"]
    assert found["category"][0]["coding"][0]["code"] == "problem-list-item"
    assert found["code"] == {"text": "Ulcer, left side of the tongue"}


def test_a_medicine_is_reported_and_nobody_is_named_as_its_prescriber():
    bundle, _ = build(medications=[{"display": "Warfarin 5 mg"}])
    drug = one(bundle, "MedicationRequest")
    assert (drug["intent"], drug["reportedBoolean"]) == ("plan", True) and "requester" not in drug


def test_a_code_does_not_get_the_dentists_words_as_its_official_name():
    bundle, _ = build(medications=[{"code": "855332", "display": "Warfarin, the 5 mg one"}, {"code": "617310"}])
    first, second = (m["medicationCodeableConcept"] for m in of(bundle, "MedicationRequest"))
    assert first == {"coding": [{"system": config.SYS_RXNORM, "code": "855332"}], "text": "Warfarin, the 5 mg one"}
    assert second == {"coding": [{"system": config.SYS_RXNORM, "code": "617310"}], "text": "617310"}


@pytest.mark.parametrize("said, family, given", [
    ("Nadia Patel", "Patel", ["Nadia"]), ("Dr. Nadia Patel", "Patel", ["Nadia"]), ("Samuel Okafor, DDS", "Okafor", ["Samuel"]),
    ("Prof. Dr. Ana M. O'Neil-Smith, DMD, Ph.D.", "O'Neil-Smith", ["Ana", "M."]), ("Evan Cho MD", "Cho", ["Evan"]),
    ("José Muñoz", "Muñoz", ["José"]), ("Anna Do", "Do", ["Anna"])])
def test_a_name_with_one_reading_is_split(said, family, given):
    (who,), loss = dentist(name=said, npi="2100000258")
    name = who["name"][0]
    assert (name["text"], name["family"], name["given"]) == (said, family, given) and not loss
    assert who["meta"]["profile"] == [US_CORE + "practitioner"]


@pytest.mark.parametrize("said", [
    "Nadia", "Dr. Nadia", "Dr. Patel", "Maria Garcia Lopez", "Van Berg", "Patel, Nadia", "Nadia Patel, Riverside", "Smith & Jones",
    "Riverside Dental", "Unknown provider", "ANNA MARIA DO", "Evan DO", "Nadia P.", "N. P.", "Nadia Patel 2", "MD", ","])
def test_a_name_that_can_be_read_in_two_ways_stays_as_written(said):
    (who,), loss = dentist(name=said, npi="2100000258")
    assert who["name"] == [{"text": said}] and "meta" not in who
    assert "which part is the family name" in loss


def test_the_parts_of_a_name_can_be_given():
    (who,), loss = dentist(name="Dr. Maria Garcia Lopez", given="Maria", family="Garcia Lopez", npi="2100000258")
    assert who["name"] == [{"text": "Dr. Maria Garcia Lopez", "family": "Garcia Lopez", "given": ["Maria"]}] and "meta" in who and not loss


def test_nobody_is_made_up_where_only_the_practice_is_named():
    bundle, loss = build(rendering_provider={"organization": "Clinic"})
    assert len(of(bundle, "Practitioner")) == 1 and "Unknown" not in json.dumps(bundle) and not loss
    assert set(of(bundle, "PractitionerRole")[1]) == {"resourceType", "organization"}


def test_without_an_npi_no_profile_is_claimed():
    (who,), loss = dentist(name="Nadia Patel")
    assert "meta" not in who and "identifier" not in who and not loss


def test_a_number_with_a_wrong_check_digit_is_not_an_npi_and_the_dentist_is_told():
    a = bridge("json-envelope")
    out = place(a, referring_provider={"name": "Nadia Patel", "npi": "2100000259"})
    who = of(out["bundle"], "Practitioner")[0]
    assert "identifier" not in who and "meta" not in who
    assert any("2100000259 is not a valid NPI" in n for n in out["loss_notes"])


def test_a_specialty_without_a_code_is_text():
    bundle, _ = build(referring_provider={"name": "Nadia Patel", "specialty": "General Dentistry"})
    assert of(bundle, "PractitionerRole")[0]["specialty"] == [{"text": "General Dentistry"}]


def test_the_insurance():
    bundle, loss = build(coverage={"payer": "A plan", "member_id": "7", "relationship": "Self"})
    cov = one(bundle, "Coverage")
    assert cov["meta"]["profile"] == [US_CORE + "coverage"] and not loss
    assert cov["identifier"] == [{"type": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/v2-0203", "code": "MB"}]}, "value": "7"}]
    assert cov["relationship"]["coding"][0]["code"] == "self" and cov["subscriber"] == cov["beneficiary"]


@pytest.mark.parametrize("missing", ["member_id", "relationship"])
def test_insurance_that_is_not_complete_claims_no_profile(missing):
    said = {"payer": "A plan", "member_id": "7", "relationship": "child"}
    del said[missing]
    assert "meta" not in one(build(coverage=said)[0], "Coverage")


def test_a_relationship_that_is_no_code_stays_text():
    cov = one(build(coverage={"payer": "A plan", "member_id": "7", "relationship": "stepchild"})[0], "Coverage")
    assert cov["relationship"] == {"text": "stepchild"} and "subscriber" not in cov


def test_insurance_without_a_payer_is_told():
    bundle, loss = build(coverage={"member_id": "7"})
    assert not of(bundle, "Coverage") and "names no payer" in loss
    assert "insurance" not in one(bundle, "ServiceRequest")


def test_a_patient_with_few_facts():
    patient = one(build(patient={"mrn": "M-1", "family": "Feld"})[0], "Patient")
    assert patient["gender"] == "unknown" and patient["name"] == [{"family": "Feld"}]


def test_the_order_points_to_what_led_to_it():
    bundle, _ = build(medications=[{"display": "Warfarin 5 mg"}])
    where = {e["fullUrl"]: e["resource"]["resourceType"] for e in bundle["entry"]}
    assert [where[s["reference"]] for s in one(bundle, "ServiceRequest")["supportingInfo"]] == ["Condition", "List"]
    order = one(build(diagnoses=[])[0], "ServiceRequest")
    assert order["supportingInfo"] == [{"display": "Please look at the ulcer."}]
    assert order["meta"]["profile"] == [config.PROFILE_ODE_DENTAL_TO_MEDICAL]


def test_the_guides_profile_is_not_claimed_without_what_it_requires():
    bundle, loss = build(diagnoses=[], reason_text=None)
    order = one(bundle, "ServiceRequest")
    assert order["meta"]["profile"] == [US_CORE + "servicerequest"] and "supportingInfo" not in order
    assert "a finding or a reason" in loss


def test_the_demo_page_shows_fictional_npis_and_a_dentists_words():
    for persona in ("dental", "medical"):
        got = page(f"P.richReferral('R', {{}}, '{persona}')")
        npis = [got[p]["npi"] for p in ("referring_provider", "rendering_provider")]
        assert all(is_npi(n) and n.startswith("21") for n in npis)         # 21...: the people in ohia-test-data
    assert not any(d.get("code") for d in page("P.dentalInitiate('R')")["body"]["diagnoses"])


def test_the_referrals_of_the_build_check_can_be_placed():
    rich = {"page": page("P.dentalInitiate('R')")["body"], **PLACED}
    for number, body in rich.items():
        text = json.dumps(bridge("json-envelope").handle_referral_initiation(referral_id=number, rich=body)["bundle"])
        assert "example.org" not in text and "null" not in text and '""' not in text and "[]" not in text, number
