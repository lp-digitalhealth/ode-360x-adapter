"""A medication list points to the medicines. The doctor reads each one, or that it is missing (#57)."""
import httpx
import pytest

from ode_adapter import answer_text
from ode_adapter.ports import BackendError
from test_adapter import _adapter, _pcc55, _task
from test_answers_going_back import answer, concept
from test_ohia_test_server import backend

WARFARIN = {"resourceType": "MedicationStatement", "id": "w", "status": "active", "medicationCodeableConcept": concept("Warfarin 5 mg"),
            "dosage": [{"text": "1 daily"}]}
OLD = {"resourceType": "MedicationRequest", "id": "o", "status": "stopped", "medicationReference": {"reference": "Medication/m"}}
DRUG = {"resourceType": "Medication", "id": "m", "code": concept("Clopidogrel 75 mg")}


def a_list(*entries, **more):
    entries = [e if isinstance(e, dict) else {"item": {"reference": e}} for e in entries]
    return {"resourceType": "List", "id": "l", "status": "current", "mode": "snapshot",
            "code": {"coding": [{"system": "http://loinc.org", "code": "10160-0"}]}} | ({"entry": entries} if entries else {}) | more


def with_server(monkeypatch, *there, fails=None):
    """The dental side's FHIR server, and what was asked of it."""
    asked, store = [], {f"{r['resourceType']}/{r['id']}": r for r in there}

    def read(self, address):
        asked.append(address)
        if fails:
            raise fails
        if address not in store:
            raise BackendError("not there", 404)
        return store[address]
    monkeypatch.setattr("ode_adapter.plugins.fhir.generic_r4.GenericR4Backend.read", read)
    monkeypatch.setattr("ode_adapter.plugins.fhir.generic_r4.GenericR4Backend.fhir_address", "https://dental.example.org/fhir")
    return asked


def test_the_medicines_are_read_from_the_server(monkeypatch):
    asked = with_server(monkeypatch, WARFARIN, OLD, DRUG)
    text, loss, _ = answer(a_list("MedicationStatement/w", "https://dental.example.org/fhir/MedicationRequest/o/_history/2", "MedicationStatement/w"))
    assert text.count("Medication: Warfarin 5 mg | dose: 1 daily") == 1
    assert "Medication: STOPPED: Clopidogrel 75 mg" in text
    assert "Not carried in the answer" not in loss and "COULD NOT BE READ" not in text
    assert asked == ["MedicationStatement/w", "MedicationRequest/o", "Medication/m"]


def test_what_came_with_the_list_is_not_read_again(monkeypatch):
    asked = with_server(monkeypatch)
    text, loss, _ = answer(a_list("MedicationStatement/w", "MedicationRequest/o"), WARFARIN, OLD, DRUG)
    assert not asked and text.count("Warfarin 5 mg") == text.count("Clopidogrel 75 mg") == 1 and "Not carried in the answer" not in loss
    inside = a_list("#w", contained=[WARFARIN])
    assert "Warfarin 5 mg" in answer(inside)[0] and not asked
    assert "Medication: Clopidogrel 75 mg" in answer(a_list("Medication/m"), DRUG)[0]


def test_a_missing_medicine_is_said_to_the_doctor(monkeypatch):
    with_server(monkeypatch, WARFARIN)
    text, loss, _ = answer(a_list("MedicationStatement/gone", {"item": {"reference": "MedicationStatement/gone2", "display": "Apixaban"}}, "MedicationStatement/w"))
    assert "1 MORE ON THE LIST COULD NOT BE READ" in text and "MedicationStatement/gone could not be read" in loss
    assert "Medication: Apixaban | only the name on the list was received" in text and "Warfarin 5 mg" in text


@pytest.mark.parametrize("error", [BackendError("no answer"), BackendError("down", 502), BackendError("token", 401), httpx.ConnectTimeout("slow")])
def test_a_server_that_fails_is_asked_once_and_the_answer_still_goes(monkeypatch, error):
    asked = with_server(monkeypatch, fails=error)
    text, _, _ = answer(a_list("MedicationStatement/a", "MedicationStatement/b"))
    assert len(asked) == 1 and "2 MORE ON THE LIST COULD NOT BE READ" in text


def test_another_server_or_another_resource_is_not_read(monkeypatch):
    asked = with_server(monkeypatch, WARFARIN)
    text, _, _ = answer(a_list("https://other.example.org/fhir/MedicationStatement/w", "Condition/c", "MedicationStatement/../Patient"))
    assert not asked and "Warfarin" not in text and "3 MORE" in text
    monkeypatch.setattr("ode_adapter.plugins.fhir.generic_r4.GenericR4Backend.read", lambda self, address: WARFARIN)
    assert "Warfarin" not in answer(a_list("MedicationStatement/x"))[0]


def test_a_medicine_of_another_patient_is_refused(monkeypatch):
    with_server(monkeypatch, WARFARIN | {"subject": {"reference": "Patient/2"}})
    with pytest.raises(ValueError, match="different patients"):
        answer(a_list("MedicationStatement/w"), patient={"resourceType": "Patient", "id": "1"})


@pytest.mark.parametrize("more", [{}, {"emptyReason": concept("Not asked")}])
def test_an_empty_list_is_not_no_medication(more):
    text, _, _ = answer(a_list(**more))
    assert "does not say that the patient takes none" in text and (not more or "Not asked" in text)


def test_what_the_list_says_about_a_medicine(monkeypatch):
    asked = with_server(monkeypatch, WARFARIN, OLD, DRUG)
    text, loss, _ = answer(a_list({"item": {"reference": "MedicationRequest/o", "display": "Ibuprofen"}, "deleted": True, "flag": concept("Ceased")},
                                  {"item": {"reference": "MedicationStatement/w"}, "flag": concept("Dose changed")}, mode="changes", note=[{"text": "From the pharmacy"}]))
    assert asked == ["MedicationStatement/w"]
    assert "REMOVED FROM THE LIST: Ibuprofen | Ceased" in text and "Medication list: Warfarin 5 mg | Dose changed" in text
    assert "ONLY WHAT CHANGED" in text and "From the pharmacy" in text


def test_a_list_not_in_use_or_in_error_is_not_followed(monkeypatch):
    asked = with_server(monkeypatch, WARFARIN)
    assert "RETIRED, NO LONGER IN USE" in answer(a_list("MedicationStatement/w", status="retired"))[0]
    text, loss, _ = answer(a_list("MedicationStatement/w", status="entered-in-error"))
    assert "Warfarin" not in text and "entered in error: not sent" in loss
    unknown = [{"url": "http://x.example.org/not", "valueBoolean": True}]
    text, loss, _ = answer(a_list({"item": {"reference": "MedicationStatement/w"}, "modifierExtension": unknown}))
    assert "Warfarin" not in text and "changes its meaning" in loss and not asked
    with_server(monkeypatch, WARFARIN | {"status": "entered-in-error"})
    text, loss, _ = answer(a_list({"item": {"reference": "MedicationStatement/w", "display": "Warfarin"}, "flag": concept("New")}))
    assert "Warfarin" not in text and "entered in error" in loss


def test_other_lists_stay_as_they_were(monkeypatch):
    asked = with_server(monkeypatch)
    text, loss, _ = answer({"resourceType": "List", "status": "current", "entry": [{"item": {"reference": "Condition/1"}}]})
    assert "Not carried in the answer: List" in loss and "Medication" not in text and not asked


def test_nothing_is_read_when_there_is_no_document():
    a = _adapter()
    a.handle_inbound(_pcc55("REF-1001"))
    a.fhir.read = lambda address: pytest.fail("read")
    a.handle_task_event(_task("accepted"), result_resources=[a_list("MedicationStatement/w")])


def test_fetch_results_follows_the_list():
    server, b = backend()
    for r in (WARFARIN, OLD, DRUG, a_list("MedicationStatement/w", "MedicationRequest/o", "MedicationStatement/gone")):
        server.store[(r["resourceType"], r["id"])] = r
    server.store[("Task", "t")] = {"resourceType": "Task", "id": "t", "output": [{"valueReference": {"reference": x}} for x in ("List/l", "MedicationStatement/w")]}
    assert [r["id"] for r in b.fetch_results("t")] == ["l", "w", "o", "m"]
    assert b.read("MedicationStatement/w")["status"] == "active"
