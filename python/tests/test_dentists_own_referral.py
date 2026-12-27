"""A referral that the dentist places (#63): it can be sent as a real 360X package, what is refused leaves nothing
behind, and it says how soon by a date."""
from __future__ import annotations

import re
from dataclasses import replace

import pytest

import ode_adapter.plugins  # noqa: F401
from kidney import need_messages, package
from ode_adapter import hl7v2, registry
from ode_adapter.engine import Adapter
from test_demo_page import page

RICH = {"direction": "dental-to-medical", "needed_by": "2095-03-01",
        "patient": {"given": "Ray", "family": "Feld", "mrn": "M-1", "birthDate": "1961-08-24", "gender": "male"},
        "referring_provider": {"name": "A Dentist", "given": "A", "family": "Dentist", "organization": "Dental practice"},
        "rendering_provider": {"name": "B Doctor", "given": "B", "family": "Doctor", "organization": "Clinic", "organization_oid": "2.999.2"},
        "diagnoses": [{"display": "Ulcer, left side of the tongue"}], "service": {"display": "Biopsy"},
        "reason_text": "Please look at the ulcer."}
ADDRESSES = {"recipient": "doctor@clinic.direct.example.org", "sender": "dentist@practice.direct.example.org"}



def bridge(codec="xdm-zip", tmp_path=None):
    fhir = (registry.create("fhir", "file", output_dir=str(tmp_path)) if tmp_path
            else registry.create("fhir", "generic-r4", dry_run=True))
    return Adapter(fhir=fhir, codec=registry.create("codec", codec), outbound=registry.create("transport", "capture"))


def place(a, number="R-1", **changes):
    return a.handle_referral_initiation(referral_id=number, rich=RICH | ADDRESSES | changes)


def of(bundle, kind):
    return [e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == kind]


def without_oid():
    return {"rendering_provider": {"name": "B Doctor", "organization": "Clinic"}}


def test_a_real_package_goes_out_and_the_other_side_can_read_it():
    a = bridge()
    out = place(a)
    assert out["loss_notes"] == []
    got = bridge().handle_inbound(a.outbound.sent[0])
    order, patient = of(got["bundle"], "ServiceRequest")[0], of(got["bundle"], "Patient")[0]
    assert order["reasonCode"] == [{"text": "Please look at the ulcer."}]            # the dentist's words, and no more
    assert order["occurrencePeriod"] == {"end": "2095-03-01"}
    assert patient["identifier"] == [{"system": "urn:oid:2.999.1.1", "value": "M-1"}]
    # What the dentist's system gets names the same practices and the same number.
    assert patient["identifier"] == of(out["bundle"], "Patient")[0]["identifier"]
    assert ({o["identifier"][0]["value"] for o in of(out["bundle"], "Organization")}
            == {"urn:oid:2.999.1", "urn:oid:2.999.2"})


def test_the_dentist_can_cancel_it_with_a_real_package():
    a = bridge()
    place(a)
    out = a.handle_task_event({"resourceType": "Task", "status": "cancelled",
                               "identifier": [{"system": "urn:ohia:referral-id", "value": "R-1"}]})
    assert out["event"] == "cancel-request" and len(a.outbound.sent) == 2


@pytest.mark.parametrize("wrong, said", [
    (without_oid(), "Clinic (the receiver)"),
    ({"rendering_provider": {"name": "B", "organization": "Clinic", "organization_oid": "Clinic-7"}}, "not an OID"),
    ({"rendering_provider": {"name": "B", "organization": "Clinic", "organization_oid": "urn:oid:2.999.1"}}, "own OID"),
    ({"needed_by": "soon"}, "not a date"),
    ({"needed_by": None, "priority": "urgent"}, "by a date, not by a word"),
    ({"referring_provider": None}, "ORC-12")])
def test_what_is_refused_leaves_nothing_behind(tmp_path, wrong, said):
    a = bridge(tmp_path=tmp_path)
    with pytest.raises(ValueError, match=re.escape(said)):
        place(a, **wrong)
    assert not list(tmp_path.iterdir()) and not a.outbound.sent and not a.store.all()


def test_the_fhir_is_written_before_the_package_goes_out_and_after_it_is_made(monkeypatch):
    a, order = bridge(), []
    for thing, name in ((a.codec, "pack"), (a.fhir, "submit_referral_bundle"), (a.outbound, "send")):
        def call(*args, _was=getattr(thing, name), _name=name, **kw):
            order.append(_name)
            return _was(*args, **kw)
        monkeypatch.setattr(thing, name, call)
    place(a)
    assert order == ["pack", "submit_referral_bundle", "send"]


@pytest.mark.parametrize("word", ["urgent", "STAT", "asap"])
def test_a_word_is_never_a_priority(word):
    a = bridge("json-envelope")
    out = place(a, priority=word)
    assert "priority" not in of(out["bundle"], "ServiceRequest")[0]
    assert word not in str(out["packaged"]) and "Priority" not in str(out["packaged"])
    assert any(word in n and "2095-03-01" in n for n in out["loss_notes"])


def test_the_date_is_in_the_fhir_and_the_note():
    out = place(bridge("json-envelope"), needed_by="3/1/2095")
    assert of(out["bundle"], "ServiceRequest")[0]["occurrencePeriod"] == {"end": "2095-03-01"}
    assert of(out["bundle"], "Task")[0]["restriction"] == {"period": {"end": "2095-03-01"}}
    assert "To be seen by: 2095-03-01" in out["packaged"]["documents"][0]["content"]
    assert "TQ1||||||||20950301" in out["packaged"]["hl7v2"]


def test_routine_without_a_date_still_goes_out():
    out = place(bridge("json-envelope"), priority="routine", needed_by=None)
    assert [n for n in out["loss_notes"] if "TQ1-8" in n] and "occurrencePeriod" not in of(out["bundle"], "ServiceRequest")[0]


def test_without_the_oid_the_json_envelope_works_and_says_what_is_missing():
    out = place(bridge("json-envelope"), **without_oid())
    assert any("MSH-6" in n and "organization_oid" in n for n in out["loss_notes"])


@pytest.mark.parametrize("missing", ["recipient", "sender"])
def test_an_example_address_is_named(missing):
    assert [missing in n for n in place(bridge(), **{missing: None})["loss_notes"] if "example address" in n] == [True]


def test_sent_again_it_replaces_the_first_and_later_messages_use_the_new_one():
    a = bridge("json-envelope")
    place(a, **without_oid())
    place(a)
    assert a.store.get("R-1").context.recipient.oid == "2.999.2" and len(a.store.all()) == 1


def test_sent_again_about_somebody_else_it_is_refused(tmp_path):
    a = bridge(tmp_path=tmp_path)
    place(a)
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    with pytest.raises(ValueError, match="different patients"):
        place(a, patient=RICH["patient"] | {"mrn": "M-2", "family": "Stone", "birthDate": "1950-01-01"})
    assert before == {f.name: f.read_bytes() for f in tmp_path.iterdir()} and len(a.outbound.sent) == 1


def test_a_number_whose_referral_is_under_way_is_not_sent_again():
    a = bridge("json-envelope")
    place(a, number="REF-UI", **{"patient": page("P.dentalInitiate('REF-UI')")["body"]["patient"]})
    a.handle_inbound(page("P.dentalReply('accept', 'REF-UI')")["payload"])
    with pytest.raises(ValueError, match="answered or cancelled already"):
        place(a, number="REF-UI")


@pytest.mark.parametrize("field, told", [(3, "MSH-4"), (5, "MSH-6")])
def test_a_doctors_referral_without_an_oid_says_at_once_that_no_answer_can_be_packed(field, told):
    need_messages()
    env = registry.create("codec", "xdm-zip").unpack(package("01-request-coded"))
    msh, rest = env.hl7v2.split("\r", 1)
    parts = msh.split("|")
    parts[field] = parts[field].split("^")[0]
    env.hl7v2 = "|".join(parts) + "\r" + rest
    a = bridge()
    a.codec.unpack = lambda raw: env
    notes = [n for n in a.handle_inbound({})["loss_notes"] if "no OID" in n]
    assert len(notes) == 1 and told in notes[0] and "ask the sender to send it again" in notes[0]


@pytest.mark.parametrize("name", ["Clinic^KIDCLINIC^L", "Clinic^clinic.example.org^DNS"])
def test_a_name_in_the_place_of_the_oid_is_no_oid(name):
    need_messages()
    env = registry.create("codec", "xdm-zip").unpack(package("01-request-coded"))
    parts = env.hl7v2.split("|")
    parts[3] = name
    env.hl7v2 = "|".join(parts)
    a = bridge()
    a.codec.unpack = lambda raw: env
    assert [n for n in a.handle_inbound({})["loss_notes"] if "no OID" in n and "MSH-4" in n]


def test_without_who_gave_the_number_the_advice_is_another_one():
    need_messages()
    env = registry.create("codec", "xdm-zip").unpack(package("01-request-coded"))
    env.hl7v2 = env.hl7v2.replace("REF-2027-008^^2.999.360.8.1.2^ISO", "REF-2027-008")
    a = bridge()
    a.codec.unpack = lambda raw: env
    (note,) = [n for n in a.handle_inbound({})["loss_notes"] if "no OID" in n]
    assert "ORC-2" in note and "second referral" in note


def test_a_doctors_referral_with_both_oids_says_nothing_about_them():
    need_messages()
    assert not [n for n in bridge().handle_inbound(package("01-request-coded"))["loss_notes"] if "no OID" in n]


def test_the_demo_page_sends_a_date_and_the_practices_oid():
    for persona in ("dental", "medical"):
        got = page(f"P.richReferral('R', {{neededBy: '2027-04-05'}}, '{persona}')")
        assert got["needed_by"] == "2027-04-05" and "priority" not in got
    body = page("P.dentalInitiate('REF-UI')")["body"]
    out = bridge().handle_referral_initiation(referral_id="REF-UI", rich=body)
    assert not [n for n in out["loss_notes"] if "OID" in n or "TQ1-8" in n]
    sent = page("P.medicalInitiate('REF-UI', null, {neededBy: '2027-04-05'})")["payload"]
    assert "TQ1||||||||20270405" in sent["hl7v2"] and "Priority" not in sent["documents"][0]["content"]
    cleared = page("P.richReferral('R', {neededBy: ''}, 'dental')")
    assert not cleared["needed_by"]
    assert "TQ1" not in page("P.medicalInitiate('REF-UI', null, {neededBy: ''})")["payload"]["hl7v2"]


def test_the_same_number_does_not_go_to_another_practice():
    a = bridge()
    place(a)
    with pytest.raises(ValueError, match="went to Clinic"):
        place(a, rendering_provider={"name": "C", "organization": "Hospital", "organization_oid": "2.999.7"})
    assert len(a.outbound.sent) == 1 and a.store.get("R-1").context.recipient.oid == "2.999.2"


@pytest.mark.parametrize("change", [{"birthDate": "1961-08-25"}, {"family": "Field"}])
def test_an_answer_can_cross_with_a_correction(change):
    a = bridge("json-envelope")
    place(a)
    first = a.store.get("R-1").context
    place(a, patient=RICH["patient"] | change)
    env = {"direct_message_id": "<r@x>", "submission_set_id": "s", "sender_direct_address": "m@x", "recipient_direct_address": "d@y",
           "hl7v2": hl7v2.build_status("accept", first), "documents": []}
    out = a.handle_inbound(env)
    assert out["event"] == "accept" and "Check the patient" in str(out)
    somebody_else = env | {"hl7v2": env["hl7v2"].replace("19610824", "19500101")}
    with pytest.raises(ValueError, match="different patients"):
        a.handle_inbound(somebody_else)


def test_a_transport_that_can_not_send_is_refused_before_anything_is_written(tmp_path):
    a = bridge(tmp_path=tmp_path)
    a.outbound = registry.create("transport", "direct")
    with pytest.raises(NotImplementedError):
        place(a)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("written, sent", [("2095-03-01T23:30:00-08:00", "2095-03-01"), ("2095-03-01T10:00:00Z", "2095-03-01"), ("01/03/2095", "2095-01-03")])
def test_how_a_date_was_read_is_told(written, sent):
    out = place(bridge("json-envelope"), needed_by=written)
    assert of(out["bundle"], "Task")[0]["restriction"]["period"]["end"] == sent
    assert [written in n and sent in n for n in out["loss_notes"]] == [True]


def test_a_date_in_the_past_is_told_and_a_wrong_weekday_refused():
    assert "in the past" in place(bridge(), needed_by="2020-01-01")["loss_notes"][0]
    with pytest.raises(ValueError, match="weekday"):
        place(bridge(), needed_by="Monday, March 2, 2027")


@pytest.mark.parametrize("word", ["normal", "elective", "Non-Urgent", "R"])
def test_a_word_that_asks_for_no_hurry_needs_no_date(word):
    assert any(f'"{word}"' in n for n in place(bridge(), priority=word, needed_by=None)["loss_notes"])


def answer(a, referral_context, event="accept"):
    return a.handle_inbound({"direct_message_id": "<r@x>", "submission_set_id": "s", "sender_direct_address": "m@x",
                             "recipient_direct_address": "d@y", "hl7v2": hl7v2.build_status(event, referral_context), "documents": []})


def test_the_old_birth_date_is_good_only_until_an_answer_has_the_new_one():
    a = bridge("json-envelope")
    place(a)
    first = a.store.get("R-1").context
    place(a, patient=RICH["patient"] | {"birthDate": "1961-08-25"})
    answer(a, a.store.get("R-1").context)
    with pytest.raises(ValueError, match="birth date"):
        answer(a, first, "interim")


def test_a_correction_that_makes_it_somebody_else_is_refused():
    a = bridge("json-envelope")
    place(a)
    with pytest.raises(ValueError, match="somebody else"):
        place(a, patient=RICH["patient"] | {"given": "Quinn", "family": "Zed", "birthDate": "1990-01-01", "gender": "female"})
    # two things corrected: allowed, but an answer with the first ones is not taken for this patient
    first = a.store.get("R-1").context
    place(a, patient=RICH["patient"] | {"given": "Quinn", "birthDate": "1990-01-01"})
    with pytest.raises(ValueError, match="birth date"):
        answer(a, first)


def test_the_same_practice_can_be_written_a_little_differently_and_its_oid_stays_known():
    a = bridge()
    place(a)
    place(a, rendering_provider={"name": "B Doctor", "organization": "CLINIC. "})
    assert a.store.get("R-1").context.recipient.oid == "2.999.2"
    with pytest.raises(ValueError, match="write its name as before"):
        place(a, rendering_provider={"name": "B Doctor", "organization": "Hospital"})


def test_another_address_is_told_if_no_oid_shows_that_it_is_the_same_practice():
    a, b = bridge("json-envelope"), bridge("json-envelope")
    place(a, **without_oid())
    assert any("went to doctor@clinic" in n for n in place(a, **without_oid(), recipient="other@z.org")["loss_notes"])
    place(b)
    assert not [n for n in place(b, recipient="other@z.org")["loss_notes"] if "went to" in n]
    c = bridge("json-envelope")
    for _ in range(2):
        out = place(c, **without_oid(), recipient=None)
    assert not [n for n in out["loss_notes"] if "went to" in n]


def test_an_old_birth_date_that_was_never_given_opens_no_door():
    a = bridge("json-envelope")
    place(a, patient=RICH["patient"] | {"birthDate": None})
    place(a)
    env = hl7v2.build_status("accept", a.store.get("R-1").context).replace("19610824", "19500101")
    with pytest.raises(ValueError, match="birth date"):
        a.handle_inbound({"direct_message_id": "<r@x>", "submission_set_id": "s", "sender_direct_address": "m@x",
                          "recipient_direct_address": "d@y", "hl7v2": env, "documents": []})


def test_an_answer_without_a_birth_date_does_not_end_the_old_one():
    a = bridge("json-envelope")
    place(a)
    first = a.store.get("R-1").context
    place(a, patient=RICH["patient"] | {"birthDate": "1961-08-25"})
    answer(a, replace(first, patient=first.patient.replace("19610824", "")))
    assert answer(a, first, "decline")["event"] == "decline"


def test_a_name_corrected_after_the_birth_date_ends_the_old_one():
    a = bridge("json-envelope")
    place(a)
    first = a.store.get("R-1").context
    place(a, patient=RICH["patient"] | {"birthDate": "1961-08-25"})
    place(a, patient=RICH["patient"] | {"birthDate": "1961-08-25", "given": "Quinn"})
    with pytest.raises(ValueError, match="birth date"):
        answer(a, first)


def test_a_referral_can_be_completed_and_another_address_is_told_if_the_oid_is_not_repeated():
    a = bridge("json-envelope")
    place(a, patient={"mrn": "M-1"})
    place(a)
    assert any("went to" in n for n in place(a, **without_oid(), recipient="other@z.org")["loss_notes"])
