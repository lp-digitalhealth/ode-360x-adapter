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
