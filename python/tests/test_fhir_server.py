"""The bridge with a FHIR server (#61). Every test runs against a stand-in that answers as HAPI does, and also against a
real server if ODE_TEST_FHIR_SERVER has its address (CI: a HAPI container). Test data only."""
from __future__ import annotations

import os
import uuid

import httpx
import pytest

import ode_adapter.plugins  # noqa: F401
from hapi_stand_in import BASE, StandIn
from kidney import envelope, need_messages
from ode_adapter import hl7v2, registry
from ode_adapter.engine import Adapter
from ode_adapter.ports import BackendBadInput, BackendError
from test_adapter import _consult_cda
from test_dentists_own_referral import ADDRESSES, RICH

testclient = pytest.importorskip("fastapi.testclient")        # here: it needs the real httpx.Client when it is loaded
NUMBER = "urn:ohia:referral-id"
ABORT = {"coding": [{"system": "http://hl7.org/fhir/CodeSystem/task-code", "code": "abort"}]}


class Side:
    """The bridge, and what the dentist sees on the server."""

    def __init__(self, base: str, backend: str = "generic-r4", **kw):
        self.base, self.number = base, "REF-" + uuid.uuid4().hex[:8]
        self.bridge = Adapter(fhir=registry.create("fhir", backend, base_url=base, dry_run=False, **kw),
                              codec=registry.create("codec", "json-envelope"), outbound=registry.create("transport", "capture"))

    def message(self, folder: str, **change) -> dict:
        env = envelope(folder)
        env["hl7v2"] = env["hl7v2"].replace("REF-2027-008", self.number)
        for old, new in change.items():
            assert old in env["hl7v2"]
            env["hl7v2"] = env["hl7v2"].replace(old, new)
        return env

    def get(self, address: str) -> dict:
        return self.bridge.fhir.read(address)

    def all(self, kind: str) -> list[dict]:
        found = self.bridge.fhir.find_by_referral(self.number)
        return sorted((r for r in found if r["resourceType"] == kind), key=lambda r: r["id"])

    def task(self, status: str, **more) -> dict:
        return {"resourceType": "Task", "status": status, "identifier": [{"system": NUMBER, "value": self.number}], **more}


@pytest.fixture(params=["stand-in", "live"])
def side(request, monkeypatch):
    need_messages()
    if request.param == "live":
        base = os.environ.get("ODE_TEST_FHIR_SERVER")
        if not base:
            pytest.skip("ODE_TEST_FHIR_SERVER has no address")
        return Side(base)
    server = StandIn()
    monkeypatch.setattr(httpx, "Client", server.client)
    out = Side(BASE)
    out.server = server
    return out


@pytest.fixture
def broken(monkeypatch):
    """A stand-in only: a real server can not be told to fail."""
    need_messages()
    server = StandIn()
    monkeypatch.setattr(httpx, "Client", server.client)
    out = Side(BASE)
    out.server = server
    return out


def test_a_cancelled_referral_is_closed_on_the_server(side):
    out = side.bridge.handle_inbound(side.message("01-request-coded"))
    assert out["task_id"] and out["service_request_id"]
    task, order = f"Task/{out['task_id']}", f"ServiceRequest/{out['service_request_id']}"
    assert (side.get(task)["status"], side.get(order)["status"]) == ("requested", "active")
    side.bridge.handle_task_event(side.task("accepted"))
    asked = side.bridge.handle_inbound(side.message("08f-cancel-request"))
    assert side.get(f"Task/{asked['cancellation_task_id']}")["focus"]["reference"].startswith(task)
    side.bridge.handle_task_event(side.task("accepted", code=ABORT))
    assert (side.get(task)["status"], side.get(order)["status"]) == ("cancelled", "revoked")


def answer(side, event: str, cda: str | None = None, **kw) -> dict:
    build = hl7v2.build_appointment if "appointment" in event else hl7v2.build_status
    return side.bridge.handle_inbound({
        "direct_message_id": "<r@x>", "submission_set_id": "s", "sender_direct_address": "m@x", "recipient_direct_address": "d@y",
        "hl7v2": build(event, side.bridge.store.get(side.number).context, **kw),
        "documents": [{"id": "d", "mime_type": "text/xml", "content": cda}] if cda else []})


def place(side, **change) -> dict:
    return side.bridge.handle_referral_initiation(referral_id=side.number, rich=RICH | ADDRESSES | change)


def note_of(patient_words: str) -> str:
    return _consult_cda().replace("Wilma", "Ray").replace("Stonewright", "Feld").replace("MRN-558211", "M-1").replace(
        "2.16.840.1.113883.19.5", "2.999.1.1").replace("No active oral infection.", patient_words)


def test_the_doctors_answers_reach_the_dentists_own_referral(side):
    out = place(side)
    ep = side.bridge.store.get(side.number)
    task, order = f"Task/{ep.task_id}", f"ServiceRequest/{ep.service_request_id}"
    assert ep.task_id and out["service_request_id"] == ep.service_request_id and side.get(order)["status"] == "active"
    answer(side, "accept", notes=["First note."])
    answer(side, "appointment-booked", appointment_id=("APT-" + side.number, "2.999.2.3"), start="2095-02-01T09:00:00-05:00",
           end="2095-02-01T09:30:00-05:00")
    answer(side, "interim", note_of("Biopsy taken."), notes=["Second note."])
    interim = {o["valueReference"]["reference"] for o in side.get(task)["output"]}
    answer(side, "outcome", note_of("The ulcer has healed."))
    done = side.get(task)
    assert (done["status"], side.get(order)["status"]) == ("completed", "completed")
    assert done["owner"]["display"] == "Clinic"
    assert [n["text"] for n in done["note"]] == ["First note.", "Second note."]       # none is lost
    results = {o["valueReference"]["reference"] for o in done["output"]}
    assert interim < results                                                          # nor a result
    inbox = {f"{r['resourceType']}/{r['id']}": r for r in side.bridge.fhir.find_by_referral(side.number)}
    assert results | {task, order} <= set(inbox) and "The ulcer has healed." in str(inbox) and "Biopsy taken." in str(inbox)
    assert not [r for r in results if r.startswith(("urn:", "Patient/"))]
    assert len([a for a in inbox if a.startswith("Appointment/")]) == 1


@pytest.mark.parametrize("before, status", [([], "rejected"), (["accept"], "failed")])
def test_a_decline_leaves_the_order_open_for_another_practice(side, before, status):
    """Clinical Order Workflows: only who placed the order closes it."""
    place(side)
    ep = side.bridge.store.get(side.number)
    for event in before:
        answer(side, event)
    answer(side, "decline", reason="No capacity this quarter.")
    task = side.get(f"Task/{ep.task_id}")
    assert (task["status"], task["statusReason"]["text"]) == (status, "No capacity this quarter.")
    assert side.get(f"ServiceRequest/{ep.service_request_id}")["status"] == "active"
    with pytest.raises(ValueError, match="a new referral needs a new number"):
        place(side)


def test_the_inbox_shows_the_referral_and_a_no_show(side):
    place(side)
    answer(side, "accept")
    v2 = hl7v2.build_appointment("no-show", side.bridge.store.get(side.number).context, appointment_id=("A", "2.999.2.3"), start="2095-02-01T09:00:00-05:00")
    side.bridge.handle_inbound({"direct_message_id": "<r@x>", "submission_set_id": "s", "sender_direct_address": "m@x",
                                "recipient_direct_address": "d@y", "hl7v2": v2, "documents": []})
    found = side.bridge.fhir.find_by_referral(side.number)
    kinds = [r["resourceType"] for r in found]
    assert {"Task", "ServiceRequest", "Patient", "Condition", "Communication"} <= set(kinds)
    missed, = [r for r in found if r["resourceType"] == "Communication"]
    ep = side.bridge.store.get(side.number)
    assert missed["basedOn"] == [{"reference": f"ServiceRequest/{ep.service_request_id}"}]
    assert missed["partOf"] == [{"reference": f"Task/{ep.task_id}"}]
    assert kinds.count("Task") == kinds.count("Patient") == 1                         # each once


def test_a_corrected_referral_takes_the_place_of_the_first(side):
    first = side.bridge.handle_inbound(side.message("01-request-coded"))
    second = side.bridge.handle_inbound(side.message("01-request-coded", **{"20270216": "20270215"}))
    old, new = side.get(f"ServiceRequest/{first['service_request_id']}"), side.get(f"ServiceRequest/{second['service_request_id']}")
    assert (old["status"], new["status"]) == ("revoked", "active")
    assert new["replaces"] == [{"reference": f"ServiceRequest/{old['id']}"}] and new["occurrencePeriod"]["end"] == "2027-02-15"
    closed = side.get(f"Task/{first['task_id']}")
    assert closed["status"] == "cancelled" and "corrected referral" in closed["statusReason"]["text"]
    assert side.get(f"Task/{second['task_id']}")["status"] == "requested"
    # An answer on the first one is not sent to the doctor. The bridge's own change of it is no decline.
    with pytest.raises(ValueError, match=f"answer Task/{second['task_id']}"):
        side.bridge.handle_task_event(side.task("accepted", id=first["task_id"]))
    assert side.bridge.handle_task_event(side.task("cancelled", id=first["task_id"]))["action"] == "no_outbound_for_status"
    assert not side.bridge.outbound.sent
    assert side.bridge.handle_task_event(side.task("accepted", id=second["task_id"]))["event"] == "accept"


def test_the_dentists_own_corrected_referral_too(side):
    place(side)
    first = side.bridge.store.get(side.number).task_id
    place(side, reason_text="Please look at the ulcer again.")
    now = side.bridge.store.get(side.number).task_id
    assert now != first and (side.get(f"Task/{first}")["status"], side.get(f"Task/{now}")["status"]) == ("cancelled", "requested")
    answer(side, "decline", reason="No capacity.")
    assert side.get(f"Task/{now}")["status"] == "rejected" and side.get(f"Task/{first}")["status"] == "cancelled"


def test_the_server_refuses_with_its_reason(side):
    with pytest.raises(BackendError, match="HTTP 404"):
        side.bridge.fhir.get_task("no-such-task")
    wrong = {"resourceType": "Bundle", "type": "transaction", "entry": [{"resource": {
        "resourceType": "Task", "status": "requested", "intent": "order", "for": {"reference": "Patient/not-there"}},
        "request": {"method": "POST", "url": "Task"}}]}
    with pytest.raises(BackendBadInput, match="Patient/not-there.*Nothing was stored"):
        side.bridge.fhir.submit_referral_bundle(wrong)


# --------------------------- when the server fails --------------------------- #
@pytest.mark.parametrize("wrong, said", [(httpx.ConnectError("no http://user:secret@host"), "can not be reached"), (503, "HTTP 503"),
                                         (302, "HTTP 302"), (401, "HTTP 401")])
def test_a_server_that_fails_is_a_502_with_words(broken, monkeypatch, wrong, said):
    from ode_adapter import app
    monkeypatch.setattr(app, "adapter", broken.bridge)
    monkeypatch.setattr(app.settings, "inbound_token", "t")
    http = testclient.TestClient(app.app, headers={"Authorization": "Bearer t"}, raise_server_exceptions=False)
    monkeypatch.setattr(httpx, "Client", broken.server.client)
    broken.server.fails = lambda method, path: wrong
    for out in (http.post("/360x/inbound", json=broken.message("01-request-coded")), http.get(f"/episodes/{broken.number}/inbox")):
        assert out.status_code == 502 and said in out.json()["detail"] and "secret" not in out.text
    assert not broken.bridge.store.all()


def test_a_server_that_refuses_the_referral_is_a_422_and_nothing_is_sent(broken):
    broken.server.fails = lambda method, path: 422 if method == "POST" else None
    with pytest.raises(BackendBadInput, match="told to fail"):
        place(broken)
    assert not broken.bridge.outbound.sent and not broken.bridge.store.all()


def test_the_first_referral_is_closed_later_if_the_server_failed(broken):
    first = broken.bridge.handle_inbound(broken.message("01-request-coded"))
    corrected = broken.message("01-request-coded", **{"20270216": "20270215"})
    broken.server.fails = lambda method, path: 503 if method == "PATCH" else None
    with pytest.raises(BackendError):
        broken.bridge.handle_inbound(corrected)
    broken.server.fails = lambda method, path: None
    assert broken.bridge.handle_inbound(corrected)["action"] == "already_received"
    assert broken.get(f"Task/{first['task_id']}")["status"] == "cancelled"
    assert [r["status"] for r in broken.all("ServiceRequest")] == ["revoked", "active"]      # and no third one


def test_the_dentists_corrected_referral_is_sent_once_also_if_the_first_can_not_be_closed(broken):
    place(broken)
    broken.server.fails = lambda method, path: 503 if method == "PATCH" else None
    out = place(broken, reason_text="Again.")
    assert any("still open" in n for n in out["loss_notes"]) and len(broken.bridge.outbound.sent) == 2
    broken.server.fails = lambda method, path: None
    place(broken, reason_text="Once more.")
    assert [r["status"] for r in broken.all("ServiceRequest")] == ["revoked", "revoked", "active"]


def test_a_first_referral_that_was_deleted_does_not_stop_the_corrected_one(broken):
    first = broken.bridge.handle_inbound(broken.message("01-request-coded"))
    for address in (f"Task/{first['task_id']}", f"ServiceRequest/{first['service_request_id']}"):
        del broken.server.held[address]
    out = broken.bridge.handle_inbound(broken.message("01-request-coded", **{"20270216": "20270215"}))
    assert "replaces" not in broken.get(f"ServiceRequest/{out['service_request_id']}")


def test_a_server_that_does_not_say_where_is_told(broken):
    was = broken.server.transaction
    broken.server.transaction = lambda bundle: (was(bundle), httpx.Response(200, json={"resourceType": "Bundle"}))[1]
    out = broken.bridge.handle_inbound(broken.message("01-request-coded"))
    assert any("did not say where" in n for n in out["loss_notes"])


def test_a_server_without_revinclude_still_shows_the_referral(broken):
    out = broken.bridge.handle_inbound(broken.message("01-request-coded"))
    was = broken.server.search
    broken.server.search = lambda kind, params: was(kind, params) if "_revinclude" not in params else broken.server.refuse(400, "not known")
    assert {out["task_id"], out["service_request_id"]} <= {r["id"] for r in broken.bridge.fhir.find_by_referral(broken.number)}


@pytest.mark.parametrize("backend, more", [
    ("medplum", {"client_id": "c", "client_secret": "s3cret", "token_url": "http://fhir.test/token"}),
    ("ohia-test-server", {"token": "t", "delivery": "store"})])
def test_notes_are_added_on_the_other_servers_too(broken, backend, more):
    was = broken.server.answer
    broken.server.answer = lambda r: httpx.Response(200, json={"access_token": "x"}) if r.url.path == "/token" else was(r)
    side = Side(BASE, backend, **more)
    side.server = broken.server
    side.server.held["Task/1"] = {"resourceType": "Task", "id": "1", "status": "requested", "note": [{"text": "The dentist's."}]}
    side.bridge.fhir.update_task_status("1", "accepted", note="The doctor's.")
    assert [n["text"] for n in side.get("Task/1")["note"]] == ["The dentist's.", "The doctor's."]


def test_medplums_token_server_does_not_quote_the_secret(broken):
    broken.server.answer = lambda r: httpx.Response(400, json={"issue": [{"diagnostics": "wrong secret s3cret"}]})
    side = Side(BASE, "medplum", client_id="c", client_secret="s3cret", token_url="http://fhir.test/token")
    with pytest.raises(BackendError) as told:
        side.get("Task/1")
    assert "HTTP 400" in str(told.value) and "s3cret" not in str(told.value)


def test_the_inbox_shows_all_that_the_referral_wrote(side):
    """As the `file` backend does: also medicines, allergies and diagnoses."""
    out = side.bridge.handle_inbound(side.message("01-request-coded"))
    wrote = [e["resource"]["resourceType"] for e in out["bundle"]["entry"]]
    seen = [r["resourceType"] for r in side.bridge.fhir.find_by_referral(side.number)]
    missing = {k for k in wrote if seen.count(k) < wrote.count(k)}
    assert not missing


def ids(side, number: str | None = None) -> set[str]:
    return {f"{r['resourceType']}/{r['id']}" for r in side.bridge.fhir.find_by_referral(number or side.number)}


def test_a_worklist_does_not_bring_in_another_patient(side):
    """The dental system keeps a List of what is to do. It names the referrals of all patients."""
    other = Side(side.base)
    mine, theirs = (x.bridge.handle_inbound(x.message("01-request-coded")) for x in (side, other))
    before = ids(side)
    side.bridge.fhir.submit_referral_bundle({"resourceType": "Bundle", "type": "transaction", "entry": [{
        "request": {"method": "POST", "url": "List"}, "resource": {"resourceType": "List", "status": "current", "mode": "working",
        "entry": [{"item": {"reference": f"Task/{x['task_id']}"}} for x in (mine, theirs)]}}]})
    assert ids(side) == before and not before & ids(other)


def test_the_inbox_is_fresh(side):
    first = side.bridge.handle_inbound(side.message("01-request-coded"))
    assert f"Task/{first['task_id']}" in ids(side)
    second = side.bridge.handle_inbound(side.message("01-request-coded", **{"20270216": "20270215"}))
    assert f"Task/{second['task_id']}" in ids(side)
    asked = side.bridge.handle_inbound(side.message("08f-cancel-request"))
    assert f"Task/{asked['cancellation_task_id']}" in ids(side)


def test_a_comma_in_a_number_is_not_an_or(side):
    side.bridge.handle_inbound(side.message("01-request-coded"))
    assert not ids(side, f"X,{NUMBER}|{side.number}")
    other = Side(side.base)
    other.number = f"A,{other.number}"
    place(other)
    assert f"Task/{other.bridge.store.get(other.number).task_id}" in ids(other)


def test_a_comma_in_an_appointments_number_does_not_change_another_appointment(side):
    place(side)
    answer(side, "accept")
    when = {"start": "2095-02-01T09:00:00-05:00", "end": "2095-02-01T09:30:00-05:00"}
    answer(side, "appointment-booked", appointment_id=(f"A-{side.number}", "2.999.2.3"), **when)
    answer(side, "appointment-booked", appointment_id=(f"B,urn:oid:2.999.2.3|A-{side.number}", "2.999.2.3"), **when)
    assert len(side.all("Appointment")) == 2


def test_pages_and_reads_without_end_are_stopped(broken, monkeypatch):
    broken.bridge.handle_inbound(broken.message("01-request-coded"))
    monkeypatch.setattr("ode_adapter.plugins.fhir.generic_r4.MOST_READS", 3)
    with pytest.raises(BackendError, match="names more than 3"):
        broken.bridge.fhir.find_by_referral(broken.number)
    broken.server.search = lambda kind, params: httpx.Response(200, json={"resourceType": "Bundle", "link": [
        {"relation": "next", "url": f"http://inside/fhir?_getpages={len(broken.server.asked)}"}]})
    with pytest.raises(BackendError, match="more than 100 pages"):
        broken.bridge.fhir.find_by_referral(broken.number)


def test_a_task_that_is_gone_does_not_stop_the_doctors_answer(broken):
    place(broken)
    answer(broken, "accept")
    ep = broken.bridge.store.get(broken.number)
    del broken.server.held[f"Task/{ep.task_id}"]
    visit = answer(broken, "appointment-booked", appointment_id=("A", "2.999.2.3"), start="2095-02-01T09:00:00-05:00")
    assert not any("inbox" in n for n in visit["loss_notes"]) and broken.all("Appointment")     # the inbox does show it
    out = answer(broken, "outcome", note_of("Healed."))
    assert any(f"Task/{ep.task_id} is no longer" in n for n in out["loss_notes"])
    assert any("results are stored at" in n and "inbox does not show them" in n for n in out["loss_notes"])
    assert broken.bridge.store.get(broken.number).status == "completed"
    assert broken.get(f"ServiceRequest/{ep.service_request_id}")["status"] == "completed"


def test_a_confirmed_cancellation_is_closed_also_if_the_task_is_gone(broken):
    out = broken.bridge.handle_inbound(broken.message("01-request-coded"))
    broken.bridge.handle_inbound(broken.message("08f-cancel-request"))
    del broken.server.held[f"Task/{out['task_id']}"]
    said = broken.bridge.handle_task_event(broken.task("accepted", code=ABORT))
    assert any("no longer" in n for n in said["loss_notes"]) and broken.bridge.store.get(broken.number).cancellation == "confirmed"
    assert broken.get(f"ServiceRequest/{out['service_request_id']}")["status"] == "revoked"


def test_a_record_from_before_that_has_no_address_says_so(broken):
    def forget():
        ep = broken.bridge.store.get(broken.number)
        ep.task_id = ep.service_request_id = None
        broken.bridge.store.save(ep)
    broken.bridge.handle_inbound(broken.message("01-request-coded"))
    forget()
    out = broken.bridge.handle_inbound(broken.message("01-request-coded", **{"20270216": "20270215"}))
    assert any("corrects an earlier referral" in n and "by hand" in n for n in out["loss_notes"])
    forget()
    broken.bridge.handle_inbound(broken.message("08f-cancel-request"))
    out = broken.bridge.handle_task_event(broken.task("accepted", code=ABORT))
    assert any("does not know where the Task and the ServiceRequest" in n for n in out["loss_notes"])


def test_cancelling_the_replaced_task_says_that_nothing_was_sent(broken):
    first = place(broken)["task_id"]
    second = place(broken, reason_text="Again.")["task_id"]
    out = broken.bridge.handle_task_event(broken.task("cancelled", id=first))
    assert f"cancel Task/{second}" in out["loss_notes"][0] and len(broken.bridge.outbound.sent) == 2


@pytest.mark.parametrize("backend", ["generic-r4", "ohia-test-server"])
def test_a_refusal_after_the_message_is_sent_is_never_a_422(broken, backend):
    side = Side(BASE, backend, **({"token": "t", "delivery": "store"} if backend != "generic-r4" else {}))
    place(side)
    broken.server.fails = lambda method, path: 422 if method == "PATCH" else None
    assert any("still open" in n for n in place(side, reason_text="Again.")["loss_notes"])
    assert len(side.bridge.outbound.sent) == 2
    other = Side(BASE, backend, **({"token": "t", "delivery": "store"} if backend != "generic-r4" else {}))
    other.bridge.handle_inbound(other.message("01-request-coded"))
    other.bridge.handle_inbound(other.message("08f-cancel-request"))
    with pytest.raises(BackendError):
        other.bridge.handle_task_event(other.task("accepted", code=ABORT))
    assert len(other.bridge.outbound.sent) == 1


@pytest.mark.parametrize("backend", ["generic-r4", "onyx", "ohia-test-server"])
def test_an_answer_that_is_not_fhir_is_unknown_and_not_a_refusal(broken, backend):
    side = Side(BASE, backend, **({"token": "t", "delivery": "store"} if backend == "ohia-test-server" else {}))
    was = broken.server.answer
    broken.server.answer = lambda r: was(r) and httpx.Response(200, text="<html>")
    with pytest.raises(BackendError, match="not FHIR"):
        side.bridge.handle_inbound(side.message("01-request-coded"))
    broken.server.answer = lambda r: httpx.Response(302)
    with pytest.raises(BackendError, match="302"):
        side.bridge.handle_inbound(side.message("01-request-coded"))


def test_a_404_of_a_gateway_is_a_fault_and_not_a_deleted_task(broken):
    """The FHIR server is down, and what stands before it says 404 in HTML. Nothing may count as done."""
    first = broken.bridge.handle_inbound(broken.message("01-request-coded"))
    was, html = broken.server.answer, httpx.Response(404, text="<html>")
    broken.server.answer = lambda r: html if r.method == "PATCH" else was(r)
    corrected = broken.message("01-request-coded", **{"20270216": "20270215"})
    with pytest.raises(BackendError):
        broken.bridge.handle_inbound(corrected)
    broken.server.answer = was
    broken.bridge.handle_inbound(corrected)
    assert broken.get(f"Task/{first['task_id']}")["status"] == "cancelled"
    broken.bridge.handle_inbound(broken.message("08f-cancel-request"))
    broken.server.answer = lambda r: html if r.method == "PATCH" else was(r)
    yes = broken.task("accepted", code=ABORT)
    with pytest.raises(BackendError):
        broken.bridge.handle_task_event(yes)
    broken.server.answer = was
    assert broken.bridge.handle_task_event(yes)["action"] == "cancellation_closed"
    assert broken.get(f"Task/{broken.bridge.store.get(broken.number).task_id}")["status"] == "cancelled"


def test_a_result_is_not_called_lost_if_the_change_has_no_answer_body(broken):
    place(broken)
    was = broken.server.answer
    broken.server.answer = lambda r: was(r) and httpx.Response(204) if r.method == "PATCH" else was(r)
    assert not any("inbox" in n for n in answer(broken, "outcome", note_of("Healed."))["loss_notes"])


def test_a_change_without_an_answer_body_is_done(broken):
    out = broken.bridge.handle_inbound(broken.message("01-request-coded"))
    was = broken.server.answer
    broken.server.answer = lambda r: was(r) and httpx.Response(204) if r.method == "PATCH" else was(r)
    broken.bridge.fhir.update_task_status(out["task_id"], "accepted")
    assert broken.get(f"Task/{out['task_id']}")["status"] == "accepted"


def test_parts_that_are_refused_in_a_200_are_told(broken):
    broken.server.transaction = lambda bundle: httpx.Response(200, json={"resourceType": "Bundle", "type": "batch-response", "entry": [
        {"response": {"status": "400", "outcome": {"issue": [{"diagnostics": "no such code"}]}}} for _ in bundle["entry"]]})
    with pytest.raises(BackendError, match="refused .* parts, and may have stored the others: no such code"):
        broken.bridge.handle_inbound(broken.message("01-request-coded"))


def test_a_404_of_the_token_server_is_not_a_missing_resource(broken):
    broken.server.answer = lambda r: httpx.Response(404)
    side = Side(BASE, "medplum", client_id="c", client_secret="s", token_url="http://fhir.test/token")
    with pytest.raises(BackendError) as told:
        side.get("Task/1")
    assert told.value.status is None


def test_the_ohia_test_servers_inbox_shows_results_and_visits(broken):
    side = Side(BASE, "ohia-test-server", token="t", delivery="store")
    place(side)
    answer(side, "accept")
    answer(side, "appointment-booked", appointment_id=("A", "2.999.2.3"), start="2095-02-01T09:00:00-05:00")
    answer(side, "outcome", note_of("The ulcer has healed."))
    seen = side.bridge.fhir.find_by_referral(side.number)
    assert "The ulcer has healed." in str(seen) and {"Appointment", "Patient"} <= {r["resourceType"] for r in seen}
