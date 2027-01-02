"""Adapter recheck — focused tests for the adapter core itself.

Independent of the stub. Covers inbound (PCC-55), cancellation (PCC-58), the
outbound state machine (PCC-55 to PCC-59), the loss profile, content transforms,
correlation, plugin selection, and the closed loop. Stdlib-only:

    python3 tests/test_adapter.py
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import ode_adapter.plugins  # noqa: E402,F401
from ode_adapter import (hl7v2, registry, state_machine, ccda_to_fhir, request_to_fhir,  # noqa: E402
                         fhir_to_ccda, cow, config, referral_fhir)
from ode_adapter.engine import Adapter  # noqa: E402
from ode_adapter.xdm import XdmDocument  # noqa: E402
from tools.stub_360x_sender import (build_cancellation, example_context,  # noqa: E402
                                    example_request)

SAMPLE = os.path.join(ROOT, "samples", "referral_request.xml")


def _adapter():
    return Adapter(fhir=registry.create("fhir", "generic-r4", dry_run=True),
                   codec=registry.create("codec", "json-envelope"),
                   outbound=registry.create("transport", "capture"))


def _cda() -> str:
    with open(SAMPLE, encoding="utf-8") as fh:
        return fh.read()


def _pcc55(referral_id="REF-1001", with_cda=True) -> dict:
    return {
        "direct_message_id": "<m@x>", "submission_set_id": "sub-1",
        "sender_direct_address": "med@x", "recipient_direct_address": "dent@y",
        "transaction": "PCC-55",
        "hl7v2": example_request(referral_id),
        "documents": ([{"id": "doc-1", "mime_type": "text/xml", "content": _cda()}]
                      if with_cda else []),
    }


def _types(bundle) -> set:
    return {e["resource"]["resourceType"] for e in bundle["entry"]}


def _find(bundle, rtype) -> dict | None:
    for e in bundle["entry"]:
        if e["resource"]["resourceType"] == rtype:
            return e["resource"]
    return None


DENTAL_RESULTS = [
    {"resourceType": "ClinicalImpression",
     "summary": "Active disease treated; no active oral infection."},
    {"resourceType": "Procedure", "status": "completed",
     "code": {"coding": [{"system": "http://www.ada.org/cdt", "code": "D7140",
                          "display": "Extraction, erupted tooth"}],
              "text": "Extraction, erupted tooth"},
     "bodySite": [{"text": "30 (Universal)"}]},
    {"resourceType": "Observation", "_dental_perio": True,
     "code": {"text": "Perio pocket depth tooth 30"},
     "valueQuantity": {"value": 5, "unit": "mm"}},
    {"resourceType": "CarePlan", "description": "Recall in 3 months."},
]
MEDICAL_ONLY = [
    {"resourceType": "ClinicalImpression", "summary": "No active oral infection."},
    {"resourceType": "CarePlan", "description": "Routine follow-up."},
]
PATIENT = {"identifier": [{"system": "2.16.840.1.113883.19.5", "value": "MRN-558211"}],
           "name": [{"given": ["Wilma"], "family": "Stonewright"}]}


def _task(status, referral="REF-1001"):
    return {"resourceType": "Task", "status": status,
            "identifier": [{"system": "urn:ohia:referral-id", "value": referral}]}


# ============================ INBOUND (PCC-55) ============================== #
def test_inbound_creates_expected_resources():
    res = _adapter().handle_inbound(_pcc55())
    b = res["bundle"]
    assert b["type"] == "transaction"
    assert all(e["request"]["method"] == "POST" for e in b["entry"])
    expected = {"Patient", "Practitioner", "Organization", "Condition",
                "MedicationRequest", "AllergyIntolerance", "ServiceRequest",
                "Task", "Provenance"}
    assert expected <= _types(b), expected - _types(b)


def test_inbound_task_is_requested_with_referral_id():
    res = _adapter().handle_inbound(_pcc55("REF-77"))
    assert res["referral_id"] == "REF-77"
    assert res["task_id"] and res["service_request_id"]
    task = _find(res["bundle"], "Task")
    sr = _find(res["bundle"], "ServiceRequest")
    assert task["status"] == "requested"
    for r in (task, sr):
        assert any(i["system"] == "urn:ohia:referral-id" and i["value"] == "REF-77"
                   for i in r["identifier"])


def test_inbound_condition_is_tongue_cancer():
    cond = _find(_adapter().handle_inbound(_pcc55())["bundle"], "Condition")
    label = (cond.get("code", {}).get("text") or "").lower()
    assert "tongue" in label, label


def test_provenance_is_stamped_at_runtime():
    prov = _find(_adapter().handle_inbound(_pcc55())["bundle"], "Provenance")
    assert prov["recorded"] != "1970-01-01T00:00:00Z"
    # parseable and recent-ish (this decade)
    yr = datetime.fromisoformat(prov["recorded"].replace("Z", "+00:00")).year
    assert yr >= 2025


def test_inbound_request_without_any_document_raises():
    try:
        _adapter().handle_inbound(_pcc55(with_cda=False))
    except ValueError as e:
        assert "no document" in str(e)
    else:
        raise AssertionError("expected ValueError for a request without a document")


def test_unsupported_inbound_transaction_raises():
    env = _pcc55()
    env["transaction"] = "PCC-99"
    try:
        _adapter().handle_inbound(env)
    except ValueError as e:
        assert "Unsupported" in str(e) or "PCC-99" in str(e)
    else:
        raise AssertionError("expected ValueError for unsupported transaction")


# ============================ CANCELLATION (PCC-58) ======================== #
def test_cancellation_is_a_request_until_the_receiver_confirms():
    a = _adapter()
    a.handle_inbound(_pcc55("REF-CX"))
    res = a.handle_inbound(build_cancellation("REF-CX"))
    assert res["action"] == "cancellation_requested" and res["cancellation_task_id"]
    task = res["resources"][0]
    assert task["meta"]["profile"] == [config.PROFILE_ODE_CANCELLATION_TASK]
    assert task["status"] == "requested" and task["code"]["coding"][0]["code"] == "abort"
    assert task["focus"]["reference"] == f"Task/{res['task_id']}"
    assert a.store.get("REF-CX").status == "requested"      # nothing is cancelled yet
    again = a.handle_inbound(build_cancellation("REF-CX"))
    assert again["action"] == "cancellation_already_requested"

    out = a.handle_task_event({**_task("accepted", "REF-CX"), "code": task["code"]})
    assert (out["transaction"], out["event"]) == ("PCC-58", "cancel-confirmed")
    ep = a.store.get("REF-CX")
    assert ep.status == "cancelled" and ep.business_status == "cancelled"


def test_receiver_may_carry_on_after_a_cancellation_request():
    a = _adapter()
    a.handle_inbound(_pcc55("REF-CX"))
    task = a.handle_inbound(build_cancellation("REF-CX"))["resources"][0]
    out = a.handle_task_event({**_task("rejected", "REF-CX"), "code": task["code"]})
    assert out["action"] == "no_outbound_for_status"        # 360X has no message for "no"
    done = a.handle_task_event(_task("completed", "REF-CX"), result_resources=MEDICAL_ONLY)
    assert done["transaction"] == "PCC-57" and a.store.get("REF-CX").status == "completed"


def test_dental_side_asks_to_cancel_its_own_referral():
    a = _initiated()
    out = a.handle_task_event(_task("cancelled", "REF-D1"))
    assert out["event"] == "cancel-request"
    assert a.store.get("REF-D1").status == "requested"
    r = a.handle_inbound(_reply_env(a, "cancel-confirmed"))
    assert r["task_status"] == "cancelled" and r["request_status"] == "revoked"


def test_cancellation_without_episode_is_safe():
    res = _adapter().handle_inbound(build_cancellation("REF-NONE"))
    assert res["action"] == "cancellation_no_episode"


# ============================ CORRELATION ================================== #
def test_episode_is_stored():
    a = _adapter()
    a.handle_inbound(_pcc55("REF-ST"))
    ep = a.store.get("REF-ST")
    assert ep is not None and ep.status == "requested" and ep.task_id
    assert len(a.store.all()) == 1


# ============================ OUTBOUND ===================================== #
def _emit(status, **kw):
    a = _adapter()
    a.handle_inbound(_pcc55())
    return a.handle_task_event(_task(status), patient=PATIENT, **kw)


def _orc(out):
    v2 = hl7v2.parse(out["packaged"]["hl7v2"])
    return v2.message_type, v2.get("ORC", 1), v2.get("ORC", 5)


def test_outbound_completed_is_pcc57_with_document():
    out = _emit("completed", result_resources=MEDICAL_ONLY)
    assert out["transaction"] == "PCC-57"
    assert out["packaged"]["documents"], "PCC-57 should carry a C-CDA"
    assert _orc(out) == ("OSU^O51^OSU_O51", "SC", "CM")


def test_outbound_first_answer_is_pcc55():
    out = _emit("accepted")
    assert out["transaction"] == "PCC-55"
    assert not out["packaged"]["documents"]
    assert _orc(out) == ("OSU^O51^OSU_O51", "OK", "IP")
    out = _emit("rejected")
    assert out["transaction"] == "PCC-55"
    assert _orc(out) == ("OSU^O51^OSU_O51", "UA", "CA")


def test_outbound_decline_after_accept_is_pcc56():
    a = _adapter()
    a.handle_inbound(_pcc55())
    a.handle_task_event(_task("accepted"))
    out = a.handle_task_event({**_task("rejected"),
                               "statusReason": cow.decline_reason_concept("capacity")})
    assert out["transaction"] == "PCC-56"
    assert _orc(out) == ("OSU^O51^OSU_O51", "UA", "CA")
    assert hl7v2.parse(out["packaged"]["hl7v2"]).status_reason == config.DECLINE_REASONS["capacity"]


def test_accept_is_sent_once():
    a = _adapter()
    a.handle_inbound(_pcc55())
    a.handle_task_event(_task("accepted"))
    assert a.handle_task_event(_task("in-progress"))["action"] == "no_outbound_for_status"


def test_outbound_interim_is_pcc59_with_document():
    out = _emit("in-progress", interim=True, result_resources=MEDICAL_ONLY)
    assert out["transaction"] == "PCC-59"
    assert out["packaged"]["documents"]
    assert _orc(out) == ("OSU^O51^OSU_O51", "SC", "A")


def test_receiver_cannot_cancel_only_decline_or_confirm():
    assert _emit("cancelled")["event"] == "decline"


def test_nothing_is_sent_about_a_referral_without_a_request_on_record():
    try:
        _adapter().handle_task_event(_task("accepted", "REF-NONE"))
    except ValueError as e:
        assert "no request on record" in str(e)
    else:
        raise AssertionError("expected ValueError")


def test_outbound_unknown_status_emits_nothing():
    out = _emit("draft")
    assert out["action"] == "no_outbound_for_status"


# ============================ LOSS PROFILE ================================= #
def test_loss_notes_for_dental_content():
    out = _emit("completed", result_resources=DENTAL_RESULTS)
    notes = " ".join(out["loss_notes"]).lower()
    assert len(out["loss_notes"]) == 2, out["loss_notes"]
    assert "cdt" in notes and "periodontal" in notes
    cda = out["packaged"]["documents"][0]["content"]
    assert "Dental Findings" in cda
    # the CDT *code* is not emitted as structured data — narrative only
    assert "D7140" not in cda


def test_no_loss_notes_for_medical_only():
    out = _emit("completed", result_resources=MEDICAL_ONLY)
    assert out["loss_notes"] == []
    assert "Dental Findings" not in out["packaged"]["documents"][0]["content"]


# ============================ STATE MACHINE (unit) ========================= #
def test_state_machine_mapping():
    ev = state_machine.task_event
    cases = {"accepted": "accept", "in-progress": "accept", "rejected": "decline",
             "failed": "decline", "completed": "outcome", "draft": None}
    for status, event in cases.items():
        assert ev(status, initiated_by="medical") == event, status
    assert ev("in-progress", interim=True) == "interim"
    assert ev("in-progress", accepted=True) is None
    assert ev("cancelled", initiated_by="dental") == "cancel-request"
    assert ev("cancelled", initiated_by="medical", cancel_requested=True) == "cancel-confirmed"
    tx = state_machine.transaction
    assert tx("decline", accepted=False) == "PCC-55" and tx("decline", accepted=True) == "PCC-56"


def test_reply_statuses_exist_in_the_guide():
    codes = {"referral-sent", "received", "scheduled", "accepted", "declined", "pa-approved",
             "interim-results", "appointment-booked", "appointment-noshow", "outcome-final",
             "cancelled"}
    assert {d.business_status for d in state_machine.REPLIES.values()} <= codes


# ============================ TRANSFORMS (unit) ============================ #
def test_ccda_to_fhir_unit():
    b = request_to_fhir.transform_request([XdmDocument("note", "text/xml", _cda())], referral_id="REF-U")
    assert b["type"] == "transaction"
    assert {"Patient", "Condition", "ServiceRequest", "Task"} <= _types(b)


def test_fhir_to_ccda_dental_vs_medical_unit():
    cda_d, notes_d = fhir_to_ccda.build_consultation_note(
        patient=PATIENT, result_resources=DENTAL_RESULTS)
    cda_m, notes_m = fhir_to_ccda.build_consultation_note(
        patient=PATIENT, result_resources=MEDICAL_ONLY)
    assert notes_d and not notes_m
    assert "Assessment and Plan" in cda_d and "Assessment and Plan" in cda_m


# ============================ PLUGINS / FACTORY =========================== #
def test_registry_lists_expected_plugins():
    p = registry.all_plugins()
    assert "generic-r4" in p["fhir"] and "onyx" in p["fhir"]
    assert "json-envelope" in p["codec"] and "xdm-zip" in p["codec"]
    assert {"capture", "direct", "http"} <= set(p["transport"])


def test_from_config_builds_default_adapter():
    a = Adapter.from_config()
    assert a.fhir and a.codec and a.outbound


def test_onyx_backend_handles_inbound():
    a = Adapter(fhir=registry.create("fhir", "onyx", dry_run=True),
                codec=registry.create("codec", "json-envelope"),
                outbound=registry.create("transport", "capture"))
    res = a.handle_inbound(_pcc55("REF-ONYX"))
    assert res["referral_id"] == "REF-ONYX" and res["task_id"]


# ============================ CLOSED LOOP ================================= #
def test_inbound_then_outbound_loop():
    a = _adapter()
    inb = a.handle_inbound(_pcc55("REF-LOOP"))
    assert inb["referral_id"] == "REF-LOOP"
    out = a.handle_task_event(_task("completed", "REF-LOOP"),
                              patient=PATIENT, result_resources=DENTAL_RESULTS)
    assert out["transaction"] == "PCC-57" and out["referral_id"] == "REF-LOOP"
    assert a.outbound.sent and a.outbound.sent[0]["transaction"] == "PCC-57"


# ================= DENTAL-INITIATED: PCC-55 OUT (mirror) ================== #
def _dental_sr(referral="REF-D1"):
    return {"resourceType": "ServiceRequest", "id": "sr-" + referral,
            "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral}],
            "requester": {"display": "Dana Ortiz"},
            "reasonCode": [{"text": "Oral evaluation before radiation"}]}


def test_dental_initiation_emits_pcc55_referral_note():
    a = _adapter()
    out = a.handle_referral_initiation(
        referral_id="REF-D1", patient=PATIENT, service_request=_dental_sr(),
        conditions=[{"code": {"text": "Head and neck cancer"}}])
    assert out["transaction"] == "PCC-55"
    assert a.outbound.sent and a.outbound.sent[0]["transaction"] == "PCC-55"
    cda = out["packaged"]["documents"][0]["content"]
    assert config.DOC_REFERRAL_NOTE in cda           # 57133-1 Referral Note
    assert "Reason for Referral" in cda


def test_dental_initiation_opens_episode_referral_sent():
    a = _adapter()
    a.handle_referral_initiation(referral_id="REF-D2", patient=PATIENT,
                                 service_request=_dental_sr("REF-D2"))
    ep = a.store.get("REF-D2")
    assert ep is not None and ep.initiated_by == "dental"
    assert ep.business_status == "referral-sent"


def test_dental_referral_note_flags_dental_loss():
    _cda, notes = fhir_to_ccda.build_referral_note(
        patient=PATIENT, conditions=[{"code": {"coding": [
            {"system": config.SYS_CDT, "code": "D0150"}], "text": "Comprehensive eval"}}])
    assert notes and "narrative only" in " ".join(notes).lower()


# ================= REPLY INGESTION: 360X -> COW/FHIR ====================== #
APPT = {"appointment_id": ("APT-1", "2.999.9.3"), "start": "2026-07-15T09:00:00-05:00"}


def _reply_env(a, event, referral="REF-D1", *, cda=None, **kw):
    """The other side's answer to a referral that `a` placed."""
    ep = a.store.get(referral)
    ctx = ep.context if ep else example_context(referral)
    build = (hl7v2.build_status if hl7v2.EVENTS[event][0].startswith("OSU")
             else hl7v2.build_appointment)
    return {"direct_message_id": "<r@x>", "submission_set_id": "s",
            "sender_direct_address": "med@x", "recipient_direct_address": "dent@y",
            "hl7v2": build(event, ctx, **kw),
            "documents": [{"id": "d", "mime_type": "text/xml", "content": cda}] if cda else []}


def _consult_cda():
    cda, _ = fhir_to_ccda.build_consultation_note(
        patient=PATIENT, result_resources=MEDICAL_ONLY)
    return cda


def _initiated():
    a = _adapter()
    a.handle_referral_initiation(referral_id="REF-D1", patient=PATIENT,
                                 service_request=_dental_sr())
    return a


def test_reply_accept_sets_task_accepted():
    a = _initiated()
    r = a.handle_inbound(_reply_env(a, "accept", notes=["Accepted; patient will be seen."]))
    assert r["transaction"] == "PCC-55"
    assert r["task_status"] == "accepted" and r["business_status"] == "accepted"
    assert a.store.get("REF-D1").status == "accepted"
    assert r["task"]["note"][0]["text"] == "Accepted; patient will be seen."
    assert not r["resources"]                 # 360X does not name who accepted: none made up


def test_reply_decline_leaves_the_order_open_and_keeps_the_reason():
    a = _initiated()
    r = a.handle_inbound(_reply_env(a, "decline", reason="No capacity this quarter."))
    assert r["transaction"] == "PCC-55"
    assert r["task_status"] == "rejected" and r["business_status"] == "declined"
    assert r["request_status"] == "active"
    assert r["task"]["statusReason"]["text"] == "No capacity this quarter."


def test_reply_pcc57_outcome_completes_and_writes_resources():
    a = _initiated()
    r = a.handle_inbound(_reply_env(a, "outcome", "REF-D1", cda=_consult_cda()))
    assert r["task_status"] == "completed" and r["business_status"] == "outcome-final"
    assert r["request_status"] == "completed"
    types = {x["resourceType"] for x in r["resources"]}
    assert {"ClinicalImpression", "DocumentReference"} <= types


def test_reply_pcc57_missing_cda_raises():
    a = _initiated()
    try:
        a.handle_inbound(_reply_env(a, "outcome", "REF-D1"))
    except ValueError as e:
        assert "Consultation Note" in str(e) or "C-CDA" in str(e)
    else:
        raise AssertionError("expected ValueError for missing consultation note")


def test_reply_pcc59_interim_in_progress():
    a = _initiated()
    r = a.handle_inbound(_reply_env(a, "interim", "REF-D1", cda=_consult_cda()))
    assert r["task_status"] == "in-progress" and r["business_status"] == "interim-results"


def test_reply_pcc60_appointment_writes_booked_appointment():
    a = _initiated()
    r = a.handle_inbound(_reply_env(a, "appointment-booked", **APPT))
    assert r["business_status"] == "appointment-booked"
    appt = r["resources"][0]
    assert appt["resourceType"] == "Appointment" and appt["status"] == "booked"
    assert appt["start"] == "2026-07-15T14:00:00Z"
    assert "end" not in appt and r["loss_notes"]           # not given, so not made up
    assert appt["_end"]["extension"][0]["valueCode"] == "unknown" and "_start" not in appt     # FHIR: both times or neither


def test_reply_pcc61_noshow_writes_communication():
    a = _initiated()
    r = a.handle_inbound(_reply_env(a, "no-show", **APPT))
    assert r["business_status"] == "appointment-noshow"
    assert r["resources"][0]["resourceType"] == "Communication"


def test_reply_without_prior_initiation_is_safe():
    a = _adapter()
    r = a.handle_inbound(_reply_env(a, "accept", "REF-ORPHAN"))
    assert r["task_status"] == "accepted"
    assert a.store.get("REF-ORPHAN") is not None


def test_an_answer_is_handed_on():
    a = _initiated()
    out = a.handle_inbound(_reply_env(a, "outcome", "REF-D1", cda=_consult_cda()))
    assert any(r["resourceType"] == "DocumentReference" for r in out["resources"])


# ================= UNIT: reply mapping + consult parser =================== #
def test_transform_consultation_note_unit():
    b = ccda_to_fhir.transform_consultation_note(_consult_cda(), referral_id="REF-U")
    assert b["type"] == "transaction"
    assert {"Patient", "ClinicalImpression", "DocumentReference"} <= _types(b)


def test_business_status_concept_uses_dental_value_set():
    c = cow.business_status_concept("outcome-final")
    assert c["coding"][0]["system"] == config.COW_BUSINESS_STATUS_SYSTEM


def test_only_profiles_at_the_guide_address_are_configured():
    profiles = [v for k, v in vars(config).items() if k.startswith("PROFILE_")]
    assert profiles
    assert all(p.startswith("http://hl7.org/fhir/us/ode/") for p in profiles)


# ================= OUTBOUND: appointment (SIU) mirror ==================== #
def test_outbound_appointment_keeps_its_id():
    a = _adapter()
    a.handle_inbound(_pcc55("REF-A"))
    sent = [a.handle_appointment_event(referral_id="REF-A", event=event, appointment_start=start)
            for event, start in (("booked", "2026-07-15T09:00:00-05:00"),
                                 ("moved", "2026-07-16T09:00:00-05:00"),
                                 ("cancelled", None))]
    v2 = [hl7v2.parse(o["packaged"]["hl7v2"]) for o in sent]
    assert [m.get("MSH", 9, 2) for m in v2] == ["S12", "S13", "S15"]
    assert {o["transaction"] for o in sent} == {"PCC-60"}
    assert len({m.appointment_id for m in v2}) == 1
    assert v2[0].get("TQ1", 7) == "20260715140000+0000"
    assert v2[2].get("TQ1", 7) == v2[1].get("TQ1", 7)
    assert all(m.referral_id == "REF-A" for m in v2)


def test_outbound_appointment_needs_a_time_zone():
    a = _adapter()
    a.handle_inbound(_pcc55("REF-A"))
    try:
        a.handle_appointment_event(referral_id="REF-A", appointment_start="2026-07-15T09:00")
    except ValueError as e:
        assert "time zone" in str(e)
    else:
        raise AssertionError("expected ValueError")


def test_outbound_noshow_emits_pcc61():
    a = _adapter()
    a.handle_inbound(_pcc55("REF-A"))
    a.handle_appointment_event(referral_id="REF-A", appointment_start=APPT["start"])
    out = a.handle_appointment_event(referral_id="REF-A", no_show=True)
    assert out["transaction"] == "PCC-61"
    assert hl7v2.parse(out["packaged"]["hl7v2"]).get("MSH", 9, 2) == "S26"


# ================= SCENARIOS: full loops both directions ================= #
def test_scenario_dental_initiated_end_to_end():
    """Dental PMS initiates; medical peer accepts then sends the outcome."""
    a = _adapter()
    a.handle_referral_initiation(referral_id="REF-SC1", patient=PATIENT,
                                 service_request=_dental_sr("REF-SC1"))
    a.handle_inbound(_reply_env(a, "accept", "REF-SC1"))
    a.handle_inbound(_reply_env(a, "outcome", "REF-SC1", cda=_consult_cda()))
    ep = a.store.get("REF-SC1")
    assert ep.status == "completed" and ep.business_status == "outcome-final"
    assert a.outbound.sent[0]["transaction"] == "PCC-55"


def test_scenario_medical_initiated_end_to_end():
    """Medical EHR initiates (inbound PCC-55); dental fulfiller completes (outbound)."""
    a = _adapter()
    inb = a.handle_inbound(_pcc55("REF-SC2"))
    assert inb["task_id"]
    out = a.handle_task_event(_task("completed", "REF-SC2"),
                              patient=PATIENT, result_resources=DENTAL_RESULTS)
    assert out["transaction"] == "PCC-57" and out["business_status"] == "outcome-final"


# ============ CONFORMANCE: ODE Native contract (openapi.yaml) ============ #
def _rich_med_to_dental(referral_id="REF-CONF"):
    """A medical->dental intake whose service is (wrongly) CDT-coded, to prove the
    bridge drops CDT for a medical-side receiver."""
    return {
        "referral_id": referral_id, "direction": "medical-to-dental",
        "patient": {"given": "John", "family": "Smith", "mrn": "MRN-9"},
        "diagnoses": [{"system": "icd10", "code": "C02.1",
                       "display": "Malignant neoplasm of border of tongue"}],
        "service": {"system": "cdt", "code": "D0150",
                    "display": "Comprehensive oral evaluation"},
        "medications": [{"code": "860975", "display": "metformin 500 MG"},
                        {"code": "314076", "display": "lisinopril 10 MG"}],
    }


def _entries(bundle, rtype):
    """(fullUrl, resource) pairs for a resource type — resources have been stripped of
    the internal `_fullUrl`, so the entry's fullUrl is the reference target."""
    return [(e["fullUrl"], e["resource"]) for e in bundle["entry"]
            if e["resource"]["resourceType"] == rtype]


def _find_all(bundle, rtype):
    return [r for _, r in _entries(bundle, rtype)]


def test_conformance_medical_to_dental_profile_and_codes():
    b = referral_fhir.build_referral_bundle(_rich_med_to_dental())
    sr = _find_all(b, "ServiceRequest")[0]
    assert sr["meta"]["profile"] == [config.PROFILE_ODE_MED_TO_DENTAL]
    # No CDT on a medical-side receiver; ICD-10 reasonCode present.
    systems = {c["system"] for c in sr["code"].get("coding", [])}
    assert config.SYS_CDT not in systems
    reason_systems = {c["system"] for rc in sr.get("reasonCode", [])
                      for c in rc.get("coding", [])}
    assert config.SYS_ICD10 in reason_systems


def test_conformance_medication_list_present_and_linked():
    b = referral_fhir.build_referral_bundle(_rich_med_to_dental())
    lists = _entries(b, "List")
    assert len(lists) == 1
    list_url, med_list = lists[0]
    assert med_list["meta"]["profile"] == [config.PROFILE_ODE_MEDICATION_LIST]
    assert med_list["status"] == "current" and med_list["mode"] == "snapshot"
    assert med_list["code"]["coding"][0]["code"] == config.MED_LIST_LOINC
    mr_urls = {u for u, _ in _entries(b, "MedicationRequest")}
    med_refs = {e["item"]["reference"] for e in med_list["entry"]}
    assert med_refs == mr_urls and len(med_refs) == 2
    # The ServiceRequest references the List (not each MedicationRequest).
    sr = _find_all(b, "ServiceRequest")[0]
    support = {s["reference"] for s in sr.get("supportingInfo", [])}
    assert list_url in support


def test_conformance_referral_task_profile_and_business_status():
    b = referral_fhir.build_referral_bundle(_rich_med_to_dental())
    task = _find_all(b, "Task")[0]
    assert task["meta"]["profile"] == [config.PROFILE_ODE_REFERRAL_TASK]
    bs = task["businessStatus"]["coding"][0]
    assert bs["system"] == "http://hl7.org/fhir/us/ode/CodeSystem/ode-referral-sub-status"
    assert bs["code"] == "received"


def test_conformance_dental_to_dental_keeps_cdt():
    rich = _rich_med_to_dental("REF-D2D")
    rich["direction"] = "dental-to-dental"
    rich["service"] = {"system": "cdt", "code": "D7210", "display": "Surgical extraction"}
    loss = []
    b = referral_fhir.build_referral_bundle(rich, loss)
    sr = _find_all(b, "ServiceRequest")[0]
    # The guide's profile requires the tooth, which the intake can not give: it is not claimed.
    assert sr["meta"]["profile"][0].endswith("us-core-servicerequest") and "the tooth" in loss[0] and "CDT" not in loss[0]
    systems = {c["system"] for c in sr["code"].get("coding", [])}
    assert config.SYS_CDT in systems


# ============================ runner ===================================== #
if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS  {t.__name__}")
            passed += 1
        except Exception as e:  # noqa: BLE001
            print(f"FAIL  {t.__name__}: {type(e).__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed, {len(tests)} total")
    sys.exit(1 if failed else 0)
