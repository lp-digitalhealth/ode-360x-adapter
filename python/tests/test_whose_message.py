"""Is a message about the patient of the referral? And which practice's referral is answered? (issue 64)"""
from __future__ import annotations

import base64
import json
import re

import pytest

from kidney import REFERRAL, adapter, envelope, need_messages
from ode_adapter import registry
from ode_adapter.config import Settings
from ode_adapter.engine import _can_mean, _part_of, _reply_notes
from ode_adapter.hl7v2 import Party, ReferralContext
from ode_adapter.request_to_fhir import check_patient
from ode_adapter.stores import Episode

NAME, BORN, NUMBER = ("Brooks^Angela", "Smith^John"), ("19680912", "19500101"), ("KHC-0061142", "OTHER-9")
OUR_OID, OTHER_OID = "2.999.360.8.1.1", "2.999.77.1"
ANSWERS = ["04-accept", "05-appointment-booked", "06-interim-result", "07-outcome", "08a-decline", "08e-no-show", "08f-cancel-request", "08g-cancel-confirmed"]
NUMBER_OF_DOCTOR = ("KHC-0061142", "NS-77")
RESULTS = ["06-interim-result", "07-outcome"]


@pytest.fixture(autouse=True)
def _messages():
    need_messages()


def told(result: dict) -> str:
    return " ".join(x for x in result.get("loss_notes", []) if x.startswith("Check the patient"))


def message(folder: str, *changes: tuple[str, str]) -> dict:
    env = envelope(folder)
    for old, new in changes:
        assert old in env["hl7v2"]
        env["hl7v2"] = env["hl7v2"].replace(old, new)
    return env


def resources(path, kind: str) -> list[dict]:
    return [e["resource"] for e in json.loads(path.read_text("utf-8"))["entry"] if e["resource"]["resourceType"] == kind]


def with_document(env: dict, *changes: tuple[str, str]) -> dict:
    text = base64.b64decode(env["documents"][0]["content"]).decode()
    for old, new in changes:
        assert old in text
        text = text.replace(old, new)
    return env | {"documents": [env["documents"][0] | {"content": base64.b64encode(text.encode()).decode()}]}


def on_files(tmp_path, *folders):
    return adapter(*folders, fhir=registry.create("fhir", "file", output_dir=str(tmp_path)))


# --------------------------------------------------------------- later messages
@pytest.mark.parametrize("folder", ANSWERS)
def test_the_right_patient_needs_no_check(folder):
    assert told(adapter("01-request-coded").handle_inbound(envelope(folder))) == ""


@pytest.mark.parametrize("folder", ANSWERS)
def test_another_birth_date_is_refused(folder, tmp_path):
    a = on_files(tmp_path, "01-request-coded")
    before = a.store.get(REFERRAL)
    with pytest.raises(ValueError, match="different patients: birth date"):
        a.handle_inbound(message(folder, NAME, BORN))
    assert [p.name for p in tmp_path.iterdir()] == [f"{REFERRAL}.json"] and a.store.get(REFERRAL) == before


def test_a_number_from_somebody_else_does_not_hide_another_patient():
    with pytest.raises(ValueError, match="family name"):
        adapter("01-request-coded").handle_inbound(message("08f-cancel-request", NAME, (OUR_OID, OTHER_OID)))


def test_another_name_with_the_same_number_is_told_where_the_dentist_reads():
    out = adapter("01-request-coded").handle_inbound(message("08f-cancel-request", NAME))
    assert "different family name" in told(out) and "different first name" in told(out)
    assert out["resources"][0]["note"] == [{"authorString": "360X bridge", "text": "\n".join(out["loss_notes"])}]


def test_a_twin_is_told():
    out = adapter("01-request-coded").handle_inbound(message("04-accept", ("Brooks^Angela", "Brooks^Carla"), (OUR_OID, OTHER_OID)))
    assert "different first name" in told(out) and "different first name" in out["task"]["note"][0]["text"]


def test_the_check_on_an_accept_is_written_too(tmp_path):
    """An accept writes nothing else, so the note needs a resource of its own."""
    a = on_files(tmp_path, "01-request-coded")
    a.handle_inbound(envelope("04-accept"))
    assert len(list(tmp_path.iterdir())) == 1
    a.handle_inbound(message("04-accept", NAME))
    said = resources(tmp_path / f"{REFERRAL}.update-1.json", "Communication")[0]
    assert "different family name" in said["note"][0]["text"] and said["note"][0]["authorString"] == "360X bridge"


@pytest.mark.parametrize("folder, where", [("05-appointment-booked", "comment"), ("08e-no-show", "note")])
def test_the_check_stands_on_the_visit(folder, where):
    out = adapter("01-request-coded").handle_inbound(message(folder, NAME))
    assert "different family name" in json.dumps(out["resources"][0][where])


def test_a_repeated_cancellation_with_another_name_is_told():
    out = adapter("01-request-coded", "08f-cancel-request").handle_inbound(message("08f-cancel-request", NAME))
    assert out["action"] == "cancellation_already_requested" and "different family name" in told(out)


def test_the_bridges_own_notes_do_not_go_to_the_doctor():
    a = adapter("01-request-coded")
    task = a.handle_inbound(message("08f-cancel-request", NAME))["resources"][0]
    task = task | {"status": "accepted", "note": task["note"] + [{"text": "Please confirm by phone"}]}
    sent = a.handle_task_event(task)["packaged"]["hl7v2"]
    assert "Please confirm by phone" in sent and "Check the patient" not in sent
    assert "Your own words need a note of their own" in " ".join(a.handle_inbound(message("08f-cancel-request")) and _reply_notes(task)[1])


OWN = (f"KHC-0061142^^^&{OUR_OID}&ISO", f"NS-77^^^&{OTHER_OID}&ISO")


@pytest.mark.parametrize("name", ["Brooks-Smith^Angela", "Brooks Jr^Angela", "Lee^Angela"])
def test_a_new_family_name_with_the_doctors_own_number_is_told_and_not_refused(name):
    out = adapter("01-request-coded").handle_inbound(message("04-accept", ("Brooks^Angela", name), OWN))
    assert "same date of birth and first name, and a different family name" in told(out)


@pytest.mark.parametrize("changes", [
    [("Brooks^Angela", "Smith^A")], [("Brooks^Angela", "Smith^Angela"), ("19680912", "1968")], [("Brooks^Angela", "Smith^Angela"), ("|F|", "|M|")]])
def test_a_new_family_name_needs_all_else_to_agree(changes):
    with pytest.raises(ValueError, match="family name"):
        adapter("01-request-coded").handle_inbound(message("04-accept", *changes, OWN))


def test_a_number_that_nobody_has_links_nobody():
    with_ssn = lambda n: ("KHC-0061142^", f"{n}^^^&2.16.840.1.113883.4.1&ISO^SS~KHC-0061142^")
    a = adapter()
    a.handle_inbound(message("01-request-coded", with_ssn("999999999")))
    with pytest.raises(ValueError, match="family name"):
        a.handle_inbound(message("04-accept", NAME, ("19680912", ""), with_ssn("999-99-9999"), (OUR_OID, OTHER_OID)))


@pytest.mark.parametrize("folder, before", [("04-accept", []), ("08f-cancel-request", ["08f-cancel-request"])])
def test_the_same_check_is_written_once(folder, before, tmp_path):
    a = on_files(tmp_path, "01-request-coded", *before)
    files = len(list(tmp_path.iterdir()))
    for _ in range(3):
        assert "different first name" in told(a.handle_inbound(message(folder, NAME)))
    assert len(list(tmp_path.iterdir())) == files + 1


def test_the_same_words_about_another_message_are_new(tmp_path):
    a = on_files(tmp_path)                          # an unknown referral: the words are the same each time
    pdf = lambda text: {"id": "2", "mime_type": "application/pdf", "encoding": "base64", "content": base64.b64encode(text).decode()}
    for n, env in enumerate([message("04-accept"), message("08a-decline"), message("08a-decline", NAME, BORN, NUMBER),
                             message("08a-decline") | {"documents": [pdf(b"one")]}, message("08a-decline") | {"documents": [pdf(b"two")]}], 1):
        for _ in range(2):
            a.handle_inbound(env)
            assert len(list(tmp_path.iterdir())) == n


def test_a_repeated_cancellation_with_the_same_check_writes_nothing(tmp_path):
    a = on_files(tmp_path, "01-request-coded")
    for _ in range(2):
        a.handle_inbound(message("08f-cancel-request", NAME))
    assert len(list(tmp_path.iterdir())) == 2


def test_the_message_says_which_numbers_are_one_person():
    """The message has the number of the referral and the doctor's own; the document only the doctor's own."""
    env = with_document(message("07-outcome", ("KHC-0061142^", f"NS-77^^^&{OTHER_OID}&ISO^MR~KHC-0061142^")),
                        (OUR_OID, OTHER_OID), NUMBER_OF_DOCTOR, ("Brooks", "Lee"), ("Angela", "Angie"), ('<birthTime value="19680912"', '<birthTime nullFlavor="UNK"'))
    out = adapter("01-request-coded").handle_inbound(env)
    assert "same patient number, and a different family name" in told(out) and "in common" not in told(out)


@pytest.mark.parametrize("ssn", ["219099999", "***-**-6781"])
def test_a_social_security_number_can_be_written_in_two_ways(ssn):
    with_ssn = lambda n: ("KHC-0061142^", f"{n}^^^&2.16.840.1.113883.4.1&ISO^SS~KHC-0061142^")
    a = adapter()
    a.handle_inbound(message("01-request-coded", with_ssn("219-09-9999")))
    assert told(a.handle_inbound(message("04-accept", with_ssn(ssn)))) == ""


@pytest.mark.parametrize("written", ["1968-09-12", "09/12/1968"])
def test_a_birth_date_of_the_document_in_another_form_is_not_another_date(written):
    assert told(adapter("01-request-coded").handle_inbound(with_document(envelope("07-outcome"), ("19680912", written)))) == ""
    with pytest.raises(ValueError, match="birth date"):
        adapter("01-request-coded").handle_inbound(with_document(envelope("07-outcome"), ("19680912", "01/01/1950")))
    assert 'can not be read: "about 1968"' in told(adapter("01-request-coded").handle_inbound(with_document(envelope("07-outcome"), ("19680912", "about 1968"))))


def test_a_corrected_referral_can_not_be_about_somebody_else(tmp_path):
    a = on_files(tmp_path, "01-request-coded")
    before = (tmp_path / f"{REFERRAL}.json").read_bytes()
    with pytest.raises(ValueError, match="the one that it replaces are about different patients"):
        a.handle_inbound(with_document(message("01-request-coded", NAME, BORN, NUMBER), ("Brooks", "Smith"), ("Angela", "John"), BORN, NUMBER))
    assert (tmp_path / f"{REFERRAL}.json").read_bytes() == before


def test_a_corrected_referral_can_correct_the_birth_date(tmp_path):
    fixed = ("19680912", "19680913")
    out = on_files(tmp_path, "01-request-coded").handle_inbound(with_document(message("01-request-coded", fixed), fixed))
    assert "birth date differ" in told(out)
    assert "birth date differ" in json.dumps(resources(tmp_path / f"{REFERRAL}.json", "Task")[0]["note"])


def test_nothing_to_compare_is_told():
    out = adapter("01-request-coded").handle_inbound(message("04-accept", ("19680912", ""), (OUR_OID, OTHER_OID)))
    assert "no patient number in common, and the date of birth can not be compared" in told(out)


@pytest.mark.parametrize("ours, theirs, expected", [
    (dict(family="Muñoz", given=["José"]), dict(family="MUNOZ", given=["Jose Luis"]), []),
    (dict(family="Brooks", given=["Angela"]), dict(family="Brooks", given=["A."]), []),
    (dict(family="Brooks", given=["Angela"]), dict(family="Brooks"), [])])
def test_two_ways_to_write_one_name(ours, theirs, expected):
    assert check_patient({"name": [theirs], "birthDate": "1968-09-12"}, {"name": [ours], "birthDate": "1968-09-12"}, "they") == expected


def test_one_practice_can_give_two_numbers():
    ids = lambda *v: {"identifier": [{"system": "urn:oid:1.2", "value": x} for x in v]}
    assert check_patient(ids("CHART"), ids("CHART", "ACCOUNT"), "they") == check_patient(ids("ACCOUNT", "CHART"), ids("CHART", "ACCOUNT"), "they") == []
    with pytest.raises(ValueError, match="patient number"):
        check_patient(ids("X"), ids("CHART", "ACCOUNT"), "they")


def test_a_number_from_a_practice_that_only_gives_its_name_is_compared():
    by_name = (f"&{OUR_OID}&ISO", "Kidney Care")
    a = adapter()
    a.handle_inbound(with_document(message("01-request-coded", by_name)))
    with pytest.raises(ValueError, match="different patients: patient number"):
        a.handle_inbound(message("04-accept", by_name, NUMBER))


# --------------------------------------------------- an answer and its document
@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("folder", RESULTS)
def test_an_answer_with_somebody_elses_document_is_refused(folder, known, tmp_path):
    a = on_files(tmp_path, *(["01-request-coded"] if known else []))
    files = sorted(tmp_path.iterdir())
    with pytest.raises(ValueError, match="the message and its document are about different patients"):
        a.handle_inbound(with_document(envelope(folder), BORN))
    assert sorted(tmp_path.iterdir()) == files


def test_an_answer_to_an_unknown_referral_is_kept_and_told(tmp_path):
    out = on_files(tmp_path).handle_inbound(envelope("07-outcome"))
    assert "does not know this referral" in told(out)
    written = json.loads((tmp_path / f"{REFERRAL}.update-1.json").read_text("utf-8"))
    document = next(e["resource"] for e in written["entry"] if e["resource"]["resourceType"] == "DocumentReference")
    assert "does not know this referral" in document["description"]


def test_a_document_that_disagrees_only_with_the_referral_is_refused():
    """The message leaves the birth date out, so only the referral can tell."""
    with pytest.raises(ValueError, match="the document and the referral are about different patients: birth date"):
        adapter("01-request-coded").handle_inbound(with_document(message("07-outcome", ("19680912", "")), BORN))


def test_a_name_in_one_piece_can_not_be_compared():
    env = envelope("07-outcome")
    text = base64.b64decode(env["documents"][0]["content"]).decode()
    text = re.sub(r"(<patientRole[^>]*>)(\s*<id [^>]*/>)+", r"\1", text)
    env["documents"][0]["content"] = base64.b64encode(re.sub(r"(<patient>\s*)<name.*?</name>", r"\1<name>John Smith</name>", text, count=1, flags=re.S).encode()).decode()
    assert "the name can not be compared" in told(adapter("01-request-coded").handle_inbound(env))


def test_a_second_document_in_an_answer_is_compared_and_told(tmp_path):
    env = envelope("07-outcome")
    second = with_document(env, BORN)["documents"][0]
    with pytest.raises(ValueError, match="the message and its document are about different patients"):
        on_files(tmp_path, "01-request-coded").handle_inbound(env | {"documents": env["documents"] + [second]})
    pdf = {"id": "2", "mime_type": "application/pdf", "encoding": "base64", "content": "JVBERg=="}
    for folder in ("07-outcome", "04-accept", "08f-cancel-request"):
        env = envelope(folder)
        out = adapter("01-request-coded").handle_inbound(env | {"documents": env["documents"] + [pdf]})
        assert "1 document in this message was not carried over" in " ".join(out["loss_notes"])


def test_a_damaged_second_document_does_not_stop_the_answer():
    env = envelope("07-outcome")
    env["documents"].append({"id": "2", "mime_type": "text/xml", "content": "<ClinicalDocument>"})
    out = adapter("01-request-coded").handle_inbound(env)
    assert out["event"] == "outcome" and "1 document in this message was not carried over" in " ".join(out["loss_notes"])


def test_a_request_with_too_little_to_compare_is_told():
    """Between the order and the note, and between two notes."""
    few = [(NUMBER[0], "NS-77"), (OUR_OID, OTHER_OID), ('<birthTime value="19680912"', '<birthTime nullFlavor="UNK"')]
    first = envelope("01-request-coded")
    assert "the order and the document have no patient number in common, and the date of birth" in told(adapter().handle_inbound(with_document(first, *few)))
    second = with_document(first, *few)["documents"][0] | {"id": "2"}
    assert "two of the documents have no patient number in common, and the date of birth" in told(
        adapter().handle_inbound(first | {"documents": first["documents"] + [second]}))


def test_a_file_inside_the_document_of_an_answer_is_for_a_person_to_check():
    env = with_document(envelope("07-outcome"), ("<structuredBody>", '<nonXMLBody><text mediaType="text/plain">Letter</text></nonXMLBody><structuredBody>'))
    assert "whose name is in the file inside the document" in told(adapter("01-request-coded").handle_inbound(env))


@pytest.mark.parametrize("folder, what", [("03a-request-text-in-ccda", "letter"), ("03b-request-pdf-in-ccda", "PDF"), ("03c-request-plain-letter", "letter")])
def test_a_letter_or_a_pdf_is_for_a_person_to_check(folder, what):
    out = adapter().handle_inbound(envelope(folder))
    assert f"can not tell whose name is in the {what}" in told(out)
    task = next(e["resource"] for e in out["bundle"]["entry"] if e["resource"]["resourceType"] == "Task")
    assert f"can not tell whose name is in the {what}" in json.dumps(task["note"])


# ------------------------------------------ two practices, one referral number
SECOND = [("2.999.360.8.1.2", "2.999.77.2"), (OUR_OID, OTHER_OID), NAME, BORN, NUMBER]


@pytest.fixture
def two():
    a = adapter("01-request-coded")
    first = a.store.get(REFERRAL).authority
    assert first == SECOND[0][0]
    a.handle_inbound(with_document(message("01-request-coded", *SECOND), ("Brooks", "Smith"), ("Angela", "John"), BORN, NUMBER, (OUR_OID, OTHER_OID)))
    return a


def its_task(practice: str | None, status: str = "accepted") -> dict:
    more = [{"system": f"urn:oid:{practice}", "value": REFERRAL}] if practice else []
    return {"resourceType": "Task", "status": status, "identifier": [{"system": "urn:ohia:referral-id", "value": REFERRAL}, *more]}


@pytest.mark.parametrize("practice, patient, other", [(SECOND[0][0], "Brooks", SECOND[0][1]), (SECOND[0][1], "Smith", SECOND[0][0])])
def test_the_task_says_which_practice_is_answered(two, practice, patient, other):
    hl7 = two.handle_task_event(its_task(practice))["packaged"]["hl7v2"]
    assert f"{patient}^" in hl7 and practice in hl7 and other not in hl7
    assert two.store.get(REFERRAL, practice).accepted and not two.store.get(REFERRAL, other).accepted


@pytest.mark.parametrize("prefix", ["", "urn:oid:"])
def test_an_appointment_says_which_practice(two, prefix):
    when = dict(referral_id=REFERRAL, appointment_start="2027-03-01T09:00:00-05:00")
    assert "Smith^" in two.handle_appointment_event(**when, practice=prefix + SECOND[0][1])["packaged"]["hl7v2"]
    with pytest.raises(ValueError, match="more than one practice.*Say which one"):
        two.handle_appointment_event(**when)


def test_the_practice_is_never_guessed(two):
    for task in (its_task(None), its_task("2.999.5")):
        with pytest.raises(ValueError, match="more than one practice.*Say which one"):
            two.handle_task_event(task)
    for other in ("2.999.5", "2.999.360.8.1.7", "2.999"):       # also another clinic of the same organization
        with pytest.raises(ValueError, match="from another practice"):
            adapter("01-request-coded").handle_task_event(its_task(other))


@pytest.mark.parametrize("a, b, part", [("2.999.1", "2.999.1", True), ("2.999.1.7", "2.999.1", True), ("2.999.10", "2.999.1", False), ("2.999.1", "", False)])
def test_an_oid_under_another(a, b, part):
    assert _part_of(a, b) is part


@pytest.mark.parametrize("near", ["2.999.360.8.1", "2.999.360.8.1.7", f"{Settings().organization_oid}.7", "2.999.360.8.2"])
def test_with_two_practices_only_who_gave_the_number_counts(two, near):
    with pytest.raises(ValueError, match="Say which one"):
        two.handle_task_event(its_task(near))


@pytest.mark.parametrize("more", [
    {"system": "urn:oid:2.999.360.8.1", "value": REFERRAL},             # the practice itself, not its list of referrals
    {"system": f"urn:oid:{Settings().organization_oid}.7", "value": REFERRAL},     # the dental side's own
    {"system": "urn:oid:2.999.360.8.2", "value": REFERRAL},             # the same, as the referral names it
    {"system": None, "value": REFERRAL}, {"value": REFERRAL}])
def test_a_task_with_more_identifiers_still_works(more):
    task = its_task(None)
    task["identifier"].append(more)
    assert adapter("01-request-coded").handle_task_event(task)["event"] == "accept"


def test_the_practice_can_be_named_by_its_name(two):
    task = its_task(None)
    task["identifier"][0]["assigner"] = {"display": adapter("01-request-coded").store.get(REFERRAL).context.initiator.name}
    with pytest.raises(ValueError, match="Say which one"):      # both examples have one name
        two.handle_task_event(task)
    assert adapter("01-request-coded").handle_task_event(task)["event"] == "accept"


def test_one_practice_need_not_be_named():
    assert adapter("01-request-coded").handle_task_event(its_task(None))["event"] == "accept"


def test_the_address_for_appointments_takes_the_practice(two, monkeypatch):
    client = pytest.importorskip("fastapi.testclient")
    from ode_adapter import app
    monkeypatch.setattr(app, "adapter", two)
    monkeypatch.setattr(app, "settings", type(app.settings)(**{**vars(app.settings), "inbound_token": ""}))
    out = client.TestClient(app.app).post("/ode/appointment-event", json={
        "referral_id": REFERRAL, "appointment_start": "2027-03-01T09:00:00-05:00", "practice": SECOND[0][1]})
    assert out.status_code == 200 and out.json()["event"] == "appointment-booked"


def test_the_dentist_can_cancel_an_own_referral_whatever_own_number_the_task_has():
    ours = Settings().organization_oid
    for more in ("", ours, f"{ours}.2", f"{ours}.7"):
        a = adapter()
        a.handle_referral_initiation(referral_id=REFERRAL, rich={
            "patient": {"mrn": "1", "family": "Doe", "given": "Jo", "birthDate": "1970-01-01", "gender": "female"},
            "referring_provider": {"name": "A Dentist", "organization": "Dental"}, "rendering_provider": {"name": "B Doctor", "organization": "Clinic"},
            "reason_text": "Evaluation"})
        assert a.handle_task_event(its_task(more or None, "cancelled"))["event"] == "cancel-request"


@pytest.mark.parametrize("named, by, right", [
    ("2.999.8", "medical", True), ("2.999.9", "medical", True), ("2.999.3.1", "medical", True), ("2.999.3.1", "dental", False), ("2.999.8.5", "medical", False)])
def test_what_can_name_the_only_practice(named, by, right):
    """Directly above who gave the number; the sender; the receiver of a doctor's referral; and another list of the practice."""
    context = ReferralContext(referral_id="R", authority="2.999.8.4", placer_id="", patient="", orderer=None,
                              initiator=Party("Clinic", "2.999.9"), recipient=Party("Dental", "2.999.3"))
    assert _can_mean(named, Episode("R", "", "", "", "", context=context, initiated_by=by), "2.999.1") is right
