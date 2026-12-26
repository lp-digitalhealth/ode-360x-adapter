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
    assert not asked and "Warfarin" not in text and "2 MORE" in text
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
    assert asked == ["MedicationRequest/o", "Medication/m", "MedicationStatement/w"]
    assert "REMOVED FROM THE LIST: Clopidogrel 75 mg | Ceased" in text and "REMOVED FROM THE LIST: STOPPED: Clopidogrel" in text and "Medication list: Warfarin 5 mg | Dose changed" in text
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


@pytest.mark.parametrize("more, shown", [({"code": concept("Medicines to avoid")}, False), ({"title": "Medicines to avoid"}, True), ({"title": "Do NOT take", "code": None}, True)])
def test_medicines_to_avoid_never_read_as_taken(more, shown):
    text, loss, _ = answer(a_list("Medication/m", {"item": {"display": "Aspirin", "type": "Medication"}}, **more), DRUG)
    if shown:
        title = more["title"]
        assert f"Medication: Clopidogrel 75 mg | on the list '{title}'" in text and f"Medication: Aspirin | on the list '{title}'" in text
    else:
        assert "Clopidogrel" not in text and "Not carried in the answer: List, Medication" in loss


def test_the_title_of_the_list_stands_beside_the_medicine():
    text = answer(a_list("MedicationStatement/w", title="Stop before surgery"), WARFARIN)[0]
    assert "Medication: Warfarin 5 mg | dose: 1 daily | on the list 'Stop before surgery'" in text and text.count("Warfarin") == 1


def test_an_allergy_on_the_list_is_no_medication():
    text, loss, _ = answer(a_list({"item": {"reference": "AllergyIntolerance/1", "display": "Penicillin"}}, "MedicationStatement/w"), WARFARIN)
    assert "Penicillin" not in text and "AllergyIntolerance 'Penicillin' is no medication" in loss and "Warfarin" in text


def test_the_same_number_on_another_server_is_another_medicine(monkeypatch):
    with_server(monkeypatch, WARFARIN)
    text, _, _ = answer(a_list("MedicationStatement/w", {"item": {"reference": "https://pharmacy.example.org/fhir/MedicationStatement/w", "display": "Apixaban"}}))
    assert "Medication: Warfarin 5 mg" in text and "Medication: Apixaban | only the name" in text
    there = {"resourceType": "Bundle", "type": "collection", "entry": [{"fullUrl": "https://pharmacy.example.org/fhir/MedicationStatement/w", "resource": WARFARIN}]}
    assert "COULD NOT" not in answer(a_list("https://pharmacy.example.org/fhir/MedicationStatement/w"), there)[0]


def test_a_drug_that_is_held_back_is_said():
    text, loss, _ = answer(a_list("Medication/m"), DRUG | {"status": "entered-in-error"})
    assert "Clopidogrel" not in text and "Medication 'Clopidogrel 75 mg' was entered in error" in loss
    text, loss, _ = answer(a_list("Medication/m"), DRUG | {"modifierExtension": [{"url": "http://x.example.org/not"}]})
    assert "Clopidogrel" not in text and "1 ON THE LIST NOT CERTAIN" in text and "changes its meaning" in loss


BROKEN = [{"code": {"coding": None}}, {"code": {"coding": [None]}}, {"code": "x"}, {"code": []}, {"entry": [None]}, {"entry": {}}, {"entry": {"item": 1}}, {"entry": [{"item": "x"}]},
          {"entry": [{"item": {"reference": 7}}]}, {"status": 7}, {"note": 7}, {"emptyReason": "x"}, {"entry": [{"item": {"type": 7}}]}]


@pytest.mark.parametrize("wrong", BROKEN, ids=str)
def test_a_list_that_is_not_right_does_not_stop_the_answer(wrong):
    assert "Medication: Warfarin 5 mg" in answer(WARFARIN, a_list() | wrong)[0]


@pytest.mark.parametrize("wrong", [{"medicationReference": "x"}, {"medicationReference": []}, {"contained": None}, {"dosage": 7}, {"status": 7}, {"note": [None]}, {"subject": {"display": 5}}, {"subject": {"identifier": 5}},
                                   {"contained": [{"resourceType": 5, "id": "x"}]}], ids=str)
def test_a_medicine_that_is_not_right_does_not_stop_the_answer(monkeypatch, wrong):
    with_server(monkeypatch, WARFARIN | wrong)
    assert "Medication" in answer(a_list("MedicationStatement/w"))[0]


def test_the_two_lines_about_one_medicine_agree():
    unknown = [{"url": "http://x.example.org/not", "valueBoolean": True}]
    text = answer(a_list({"item": {"reference": "MedicationStatement/w"}, "deleted": True}), WARFARIN)[0]
    assert "Medication: Warfarin" not in text and text.count("REMOVED FROM THE LIST: Warfarin 5 mg") == 2
    assert "UNCERTAIN, ASK THE DENTAL OFFICE: Warfarin 5 mg" in answer(a_list({"item": {"reference": "#w"}, "modifierExtension": unknown}, contained=[WARFARIN]))[0]
    assert "ON A LIST THAT IS NOT IN USE: Warfarin 5 mg" in answer(a_list("#w", contained=[WARFARIN], status="retired"))[0]
    both = answer(a_list({"item": {"reference": "MedicationStatement/w"}, "deleted": True}), a_list("MedicationStatement/w", id="l2"), WARFARIN)[0]
    assert "Medication: REMOVED FROM ONE LIST, STILL ON ANOTHER: Warfarin 5 mg" in both and "Medication: Warfarin" not in both
    twice = answer(a_list({"item": {"reference": "MedicationStatement/w"}, "deleted": True}), WARFARIN, {"resourceType": "Bundle", "entry": [{"resource": dict(WARFARIN)}]})[0]
    assert "Medication: Warfarin" not in twice
    order = OLD | {"status": "active"}
    assert "Medication: Clopidogrel" not in answer(a_list({"item": {"reference": "Medication/m"}, "deleted": True}), order, DRUG)[0]


def pharmacy(*there):
    return {"resourceType": "Bundle", "type": "collection", "entry": [{"fullUrl": f"https://pharmacy.example.org/fhir/{r['resourceType']}/{r['id']}", "resource": r} for r in there]}


def test_a_drug_of_another_server_is_not_looked_up_on_ours(monkeypatch):
    asked = with_server(monkeypatch, DRUG, WARFARIN)
    text = answer(a_list({"item": {"reference": "https://pharmacy.example.org/fhir/MedicationRequest/o", "display": "Apixaban"}}), pharmacy(OLD | {"status": "active"}))[0]
    assert "Medication: Apixaban" in text and "Clopidogrel" not in text and not asked
    assert "1 MORE ON THE LIST COULD NOT BE READ" in answer(pharmacy(a_list("MedicationStatement/w")))[0] and not asked


def test_the_mark_stands_at_the_right_one_of_two_with_the_same_number():
    other = WARFARIN | {"medicationCodeableConcept": concept("Apixaban")}
    for results in ((WARFARIN, pharmacy(other)), (pharmacy(other), WARFARIN)):
        text = answer(a_list({"item": {"reference": "MedicationStatement/w"}, "deleted": True}), *results)[0]
        assert "Medication: Apixaban" in text and "Medication: Warfarin" not in text and "REMOVED FROM THE LIST: Warfarin 5 mg" in text


def test_an_order_that_is_still_on_the_list_is_not_removed():
    order = OLD | {"status": "active"}
    text = answer(a_list({"item": {"reference": "Medication/m"}, "deleted": True}, "MedicationRequest/o"), order, DRUG)[0]
    assert text.count("Medication: Clopidogrel 75 mg") == 1


def test_a_list_of_another_server_says_nothing_about_our_medicine():
    other = WARFARIN | {"medicationCodeableConcept": concept("Apixaban")}
    entry = {"item": {"reference": "MedicationStatement/w", "display": "Apixaban"}}
    for there in ([], [other]):
        text = answer(pharmacy(a_list(entry | {"deleted": True}), *there), WARFARIN)[0]
        assert "Medication: Warfarin 5 mg" in text and "Medication: Apixaban" not in text and "REMOVED FROM THE LIST: Apixaban" in text
    text = answer(pharmacy(a_list(entry)), WARFARIN)[0]
    assert "Medication: Warfarin 5 mg" in text and "Medication: Apixaban" in text


def test_a_newer_copy_of_a_removed_medicine_is_marked_too():
    copy = WARFARIN | {"meta": {"versionId": "2"}}
    assert "Medication: Warfarin" not in answer(a_list({"item": {"reference": "MedicationStatement/w"}, "deleted": True}), WARFARIN, copy)[0]
    inside = {"resourceType": "Procedure", "status": "completed", "code": concept("Other"), "contained": [WARFARIN | {"medicationCodeableConcept": concept("Aspirin")}]}
    assert "Medication: Aspirin" in answer(a_list({"item": {"reference": "MedicationStatement/w"}, "deleted": True}), WARFARIN, inside)[0]


@pytest.mark.parametrize("address", [None, 7, [], "", "urn:uuid:1"], ids=str)
def test_a_bundle_with_a_wrong_address_is_still_sent(address):
    done = {"resourceType": "Procedure", "status": "completed", "code": concept("Extraction")}
    assert "Procedure: Extraction" in answer({"resourceType": "Bundle", "entry": [{"fullUrl": address, "resource": done}]})[0]


def test_an_entry_without_a_kind_does_not_stop_the_answer():
    broken = {"resourceType": "Bundle", "entry": [{"fullUrl": "urn:uuid:1", "resource": {"status": "active"}}, {"resource": a_list("urn:uuid:1")}, {"resource": WARFARIN}]}
    assert "Medication: Warfarin 5 mg" in answer(broken)[0]


def test_nothing_on_the_list_goes_without_a_word():
    avoid = {"resourceType": "List", "id": "avoid", "status": "current", "code": concept("Medicines to avoid")}
    loss = answer(a_list("Device/d", "List/avoid"), {"resourceType": "Device", "id": "d"}, avoid)[1]
    assert "Not carried in the answer: Device, List" in loss
    assert "1 MORE ON THE LIST COULD NOT BE READ" in answer(a_list("List/avoid"))[0]
    codes = {"coding": [{"system": "http://loinc.org", "code": "10160-0"}, {"code": "x", "display": "Stopped medicines"}]}
    assert "Clopidogrel 75 mg | on the list 'Stopped medicines'" in answer(a_list("Medication/m", code=codes), DRUG)[0]


def test_the_status_stands_in_every_line_about_a_medicine():
    text = answer(a_list({"item": {"reference": "MedicationRequest/o"}, "flag": concept("Unchanged")}), OLD, DRUG)[0]
    assert "Medication list: STOPPED: Clopidogrel 75 mg | Unchanged" in text
    assert "Medication: INACTIVE: Clopidogrel 75 mg" in answer(a_list("Medication/m"), DRUG | {"status": "inactive"})[0]


def test_the_name_of_the_drug_is_found(monkeypatch):
    with_server(monkeypatch, OLD | {"status": "active"})
    assert "Medication: Ibuprofen 400" in answer(a_list({"item": {"reference": "MedicationRequest/o", "display": "Ibuprofen 400"}}))[0]
    asked = with_server(monkeypatch, DRUG)
    assert "Medication: STOPPED: Clopidogrel 75 mg" in answer(a_list("MedicationRequest/o"), OLD)[0] and asked == ["Medication/m"]


def test_nil_known_is_said_as_it_is():
    text = answer(a_list(emptyReason={"coding": [{"code": "nilknown", "display": "Nil Known"}]}))[0]
    assert "the dental side knows of no medication" in text and "This alone" not in text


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
