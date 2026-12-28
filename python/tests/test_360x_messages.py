"""The bridge against the reference 360X messages of ohia-test-data (see kidney.py)."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from kidney import MESSAGES, REFERRAL, adapter, envelope, need_messages, raw
from ode_adapter import ccda_to_fhir, config, cow, hl7v2, registry

APPOINTMENT = ("NS-APT-20270204-01", "2.999.360.8.2.2")

# folder -> what the message says, and its transaction when the referral was not (or was)
# accepted before. From "What 360X requires" in the sprint plan.
EVENTS = {
    "01-request-coded": ("request", "PCC-55"),
    "02-request-semi-structured": ("request", "PCC-55"),
    "03a-request-text-in-ccda": ("request", "PCC-55"),
    "03b-request-pdf-in-ccda": ("request", "PCC-55"),
    "03c-request-plain-letter": ("request", "PCC-55"),
    "04-accept": ("accept", "PCC-55"),
    "05-appointment-booked": ("appointment-booked", "PCC-60"),
    "06-interim-result": ("interim", "PCC-59"),
    "07-outcome": ("outcome", "PCC-57"),
    "08a-decline": ("decline", "PCC-55"),
    "08b-decline-after-accept": ("decline", "PCC-56"),
    "08c-appointment-rescheduled": ("appointment-moved", "PCC-60"),
    "08d-appointment-cancelled": ("appointment-cancelled", "PCC-60"),
    "08e-no-show": ("no-show", "PCC-61"),
    "08f-cancel-request": ("cancel-request", "PCC-58"),
    "08g-cancel-confirmed": ("cancel-confirmed", "PCC-58"),
}


@pytest.fixture(scope="module", autouse=True)
def _messages_are_there():
    need_messages()


def task(status: str, **more) -> dict:
    return {"resourceType": "Task", "status": status, **more,
            "identifier": [{"system": "urn:ohia:referral-id", "value": REFERRAL}]}


def assert_same(built: str, folder: str) -> None:
    """Every segment and field equal, except the time and number of the message, and the
    dentist's own patient number, which the reference adds and 360X does not require."""
    got, want = hl7v2.parse(built), hl7v2.parse(raw(folder))
    want.segments.pop("IN1", None)              # insurance: optional; not built yet (issue C1)
    assert built.endswith("\r") and "\n" not in built
    assert list(got.segments) == list(want.segments)
    for name, rows in want.segments.items():
        for row_got, row_want in zip(got.segments[name], rows, strict=True):
            row_got, row_want = list(row_got), list(row_want)
            if name == "MSH":
                assert row_got[7][-5:] == "+0000" and row_got[10]
                row_got[7] = row_want[7]
                row_got[10] = row_want[10]
            if name == "PID":
                row_want[3] = row_want[3].split("~")[0]
            assert row_got == row_want, name


def test_every_message_folder_is_covered():
    assert {p.name for p in MESSAGES.iterdir() if p.is_dir()} == set(EVENTS)


@pytest.mark.parametrize("folder", EVENTS)
def test_reads_every_message(folder):
    m = hl7v2.parse(raw(folder))
    assert m.event == EVENTS[folder][0]
    assert (m.referral_id, m.referral_authority) == (REFERRAL, "2.999.360.8.1.2")
    assert m.patient_name == "Angela Brooks"
    assert m.get("PID", 3, 1) == "KHC-0061142"
    if m.event.startswith("appointment") or m.event == "no-show":
        assert m.appointment_id == APPOINTMENT
        assert m.appointment_start.endswith(":00Z")
        assert m.appointment_provider.npi == "2100000258"


# ------------------------------------------------------------- the bridge answers
def test_request_is_built_like_the_reference():
    ref = hl7v2.parse(raw("01-request-coded"))
    built = hl7v2.build_request(ref.context(), reason=hl7v2.unescape(ref.get("OBR", 31)[1:]),
                                seen_by="2027-02-16")
    assert_same(built, "01-request-coded")


@pytest.mark.parametrize("folder, before, change", [
    ("04-accept", [], task("accepted")),
    ("06-interim-result", ["accepted"], task("in-progress")),
    ("07-outcome", ["accepted"], task("completed")),
    ("08a-decline", [], task("rejected", statusReason={
        "text": "Unable to schedule the patient within the time requested"})),
    ("08b-decline-after-accept", ["accepted"],
     task("rejected", statusReason={"text": "Cannot contact patient"})),
])
def test_status_messages_match_the_reference(folder, before, change):
    a = adapter("01-request-coded")
    for status in before:
        a.handle_task_event(task(status))
    out = a.handle_task_event(change, interim=folder == "06-interim-result",
                              result_resources=[{"resourceType": "ClinicalImpression",
                                                 "summary": "Oral evaluation."}])
    assert (out["event"], out["transaction"]) == EVENTS[folder]
    assert_same(out["packaged"]["hl7v2"], folder)


def test_appointment_messages_match_the_reference():
    a = adapter("01-request-coded")
    who = hl7v2.parse(raw("05-appointment-booked")).get("AIP", 3)
    first, moved = "2027-02-04T10:00:00-05:00", "2027-02-09T10:00:00-05:00"
    a.handle_appointment_event(referral_id=REFERRAL, appointment_start=first, provider=who)
    ep = a.store.get(REFERRAL)
    assert ep.appointment["id"]
    number = ep.appointment["id"], ep.appointment["authority"]
    for folder, event, start in (("08d-appointment-cancelled", "cancelled", None),
                                 ("08e-no-show", "no-show", None),
                                 ("08c-appointment-rescheduled", "moved", moved)):
        ep.appointment |= {"start": first}
        out = a.handle_appointment_event(referral_id=REFERRAL, event=event,
                                         appointment_start=start)
        assert (out["event"], out["transaction"]) == EVENTS[folder]
        built = hl7v2.parse(out["packaged"]["hl7v2"])
        assert built.appointment_id == number               # the same appointment throughout
        assert_same(out["packaged"]["hl7v2"].replace(hl7v2.entity(*number),
                                                     hl7v2.entity(*APPOINTMENT)), folder)
    booked = hl7v2.build_appointment("appointment-booked", ep.context, start=first,
                                     appointment_id=APPOINTMENT, provider=hl7v2.Provider.read(who))
    assert_same(booked, "05-appointment-booked")


def test_cancellation_messages_match_the_reference():
    ref = hl7v2.parse(raw("01-request-coded")).context()
    assert_same(hl7v2.build_status("cancel-request", ref, reason="Patient chose another dentist"),
                "08f-cancel-request")
    a = adapter("01-request-coded")
    asked = a.handle_inbound(envelope("08f-cancel-request"))
    assert asked["action"] == "cancellation_requested"
    abort = asked["resources"][0]
    assert abort["statusReason"]["text"] == "Patient chose another dentist"
    assert a.store.get(REFERRAL).status == "requested"      # asked, not yet cancelled
    out = a.handle_task_event(task("accepted", code=abort["code"]))
    assert (out["event"], out["transaction"]) == EVENTS["08g-cancel-confirmed"]
    assert_same(out["packaged"]["hl7v2"], "08g-cancel-confirmed")


# ------------------------------------------------------- the bridge receives answers
@pytest.mark.parametrize("folder, before, task_status, business_status, request_status", [
    ("04-accept", [], "accepted", "accepted", "active"),
    ("05-appointment-booked", ["04-accept"], "in-progress", "appointment-booked", "active"),
    ("06-interim-result", ["04-accept"], "in-progress", "interim-results", "active"),
    ("07-outcome", ["04-accept"], "completed", "outcome-final", "completed"),
    ("08a-decline", [], "rejected", "declined", "revoked"),
    ("08b-decline-after-accept", ["04-accept"], "rejected", "declined", "revoked"),
    ("08c-appointment-rescheduled", ["05-appointment-booked"], "in-progress",
     "appointment-booked", "active"),
    ("08d-appointment-cancelled", ["05-appointment-booked"], "in-progress", "accepted", "active"),
    ("08e-no-show", ["05-appointment-booked"], "in-progress", "appointment-noshow", "active"),
    ("08g-cancel-confirmed", ["04-accept"], "cancelled", "cancelled", "revoked"),
])
def test_answers_become_fhir(folder, before, task_status, business_status, request_status):
    r = adapter(*before).handle_inbound(envelope(folder))
    assert (r["event"], r["transaction"]) == EVENTS[folder]
    assert (r["task_status"], r["business_status"], r["request_status"]) == (
        task_status, business_status, request_status)
    if "appointment" in folder:
        appt = r["resources"][0]
        assert appt["identifier"][1]["value"] == APPOINTMENT[0]
        assert appt["status"] == ("cancelled" if folder.startswith("08d") else "booked")
        assert appt["start"] == ("2027-02-09T15:00:00Z" if folder.startswith("08c")
                                 else "2027-02-04T15:00:00Z")
    if folder == "08a-decline":
        assert r["task"]["statusReason"] == cow.decline_reason_concept(
            "Unable to schedule the patient within the time requested")


def test_the_message_decides_not_the_label():
    """Older senders label the first answer PCC-56. What the message says counts."""
    r = adapter().handle_inbound({**envelope("04-accept"), "transaction": "PCC-56"})
    assert (r["event"], r["transaction"]) == ("accept", "PCC-55")


def test_request_opens_the_referral():
    r = adapter().handle_inbound(envelope("01-request-coded"))
    assert r["referral_id"] == REFERRAL
    t = [e["resource"] for e in r["bundle"]["entry"] if e["resource"]["resourceType"] == "Task"]
    assert t[0]["meta"]["profile"] == [config.PROFILE_ODE_REFERRAL_TASK]


@pytest.mark.parametrize("before, after", [
    ("OSU^O51^OSU_O51", "OSU^O52"), ("ORC|OK|", "ORC|XX|"), ("ORC|OK|REF-2027-008", "ORC|OK|")])
def test_a_message_that_is_not_360x_is_refused(before, after):
    text = raw("04-accept")
    assert before in text
    with pytest.raises(ValueError):
        adapter().handle_inbound({**envelope("04-accept"),
                                  "hl7v2": text.replace(before, after)})


def test_a_request_to_cancel_an_unknown_referral_says_which_one():
    task = adapter().handle_inbound(envelope("08f-cancel-request"))["resources"][0]
    assert task["focus"] == {"type": "Task", "identifier": {"system": "urn:ohia:referral-id", "value": REFERRAL}}


def test_the_sentences_of_a_result_do_not_run_together():
    out = adapter("01-request-coded", "04-accept").handle_inbound(envelope("06-interim-result"))
    said = next(r["summary"] for r in out["resources"] if r["resourceType"] == "ClinicalImpression")
    assert "before transplant. Extract tooth #19" in said


@pytest.mark.parametrize("folder", ["05-appointment-booked", "08d-appointment-cancelled"])
def test_a_written_visit_has_both_times_or_says_that_one_is_not_known(folder, tmp_path):
    adapter(fhir=registry.create("fhir", "file", output_dir=str(tmp_path))).handle_inbound(envelope(folder))
    written = [e["resource"] for f in tmp_path.iterdir() for e in json.loads(f.read_text("utf-8"))["entry"]]
    (visit,) = (r for r in written if r["resourceType"] == "Appointment")
    assert "start" in visit and "end" not in visit and visit["_end"]["extension"][0]["valueCode"] == "unknown"
    assert not any(k.startswith("_") and k != "_end" for k in visit)


@pytest.mark.parametrize("inside, said", [("Plan:<list><item>Extract #19</item><item>Clean</item></list>", "Plan: Extract #19 Clean"),
                                          ("Loose<paragraph>Next<sup>1</sup>.</paragraph>", "Loose Next1."),
                                          ("<table><tr><td>Tooth</td><td>19</td></tr></table>", "Tooth 19")])
def test_blocks_of_a_section_are_words_apart(inside, said):
    assert ccda_to_fhir._narrative(ET.fromstring(f'<text xmlns="urn:hl7-org:v3">{inside}</text>')) == said
