"""The specification says what the ODE guide says: a dentist's diagnosis is text, and no dentist has to code it."""
from pathlib import Path

import pytest

SPEC = Path(__file__).resolve().parents[2] / "spec"
OPENAPI = (SPEC / "api" / "ode-openapi.yaml").read_text(encoding="utf-8")


def example(name, following):
    return OPENAPI.split(f"\n    {name}:\n", 1)[1].split(f"\n    {following}:\n", 1)[0]


@pytest.mark.parametrize("path", sorted(p for p in SPEC.rglob("*") if p.suffix in (".md", ".yaml")), ids=lambda p: p.name)
def test_snodent_is_not_asked_for(path):
    assert "snodent" not in path.read_text(encoding="utf-8").lower()


def test_a_dentists_diagnosis_is_words_without_an_icd_code():
    text = example("dentalToDentalReferral", "dentalToMedicalReferral")
    assert "text: 'Periapical abscess without sinus'" in text
    assert "icd-10-cm" not in text


def test_a_medical_condition_keeps_its_code_beside_the_words():
    text = example("dentalToMedicalReferral", "referralTask")
    assert "G47.33" in text and "text: 'Suspected obstructive sleep apnea'" in text


@pytest.mark.parametrize("direction, asked", [("medical → dental", True), ("dental → dental", False), ("dental → medical", False)])
def test_only_a_medical_sender_is_asked_for_icd_10(direction, asked):
    text = (SPEC / "mapping" / "360x-cow-crosswalk.md").read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if line.startswith(f"| **{direction}** |"))
    assert ("ICD-10-CM `reasonCode`" in row) is asked


@pytest.mark.parametrize("place, following", [("  - name: Medications", "  - name: Attachments"), ("  /:", "  /ServiceRequest:"),
                                              ("  /MedicationRequest:", "  /List/{id}:"), ("    ODEMedicationList:", "      x-fhir-profile:")])
def test_a_medication_can_be_in_two_places(place, following):
    text = OPENAPI.split(f"\n{place}\n", 1)[1].split(f"\n{following}", 1)[0]
    assert "MedicationRequest" in text and "MedicationStatement" in text


def test_provenance_is_recommended_and_not_required():
    text = OPENAPI.split("\n  /:\n", 1)[1].split("\n  /ServiceRequest:", 1)[0]
    assert "`Provenance`" in text and "recommended, not required" in " ".join(text.split())
