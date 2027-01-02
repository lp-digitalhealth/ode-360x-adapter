"""COW subset helpers — the scoped Clinical Order Workflows layer.

Everything here is *scoped to what 360X supports* (see
spec/mapping/360x-cow-crosswalk.md). It builds the COW/FHIR artifacts the bridge
applies on every reply: the dental `businessStatus`, `Task.output` wrapping, the
provisional dental profiles, and the non-document reply resources (Appointment from
PCC-60, Communication from PCC-61). Keeping it in one module makes the COW subset
auditable against the crosswalk.
"""
from __future__ import annotations

import re
import uuid

from . import config


def _urn() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


def business_status_concept(code: str) -> dict:
    """CodeableConcept for Task.businessStatus from the dental value set."""
    return {"coding": [{"system": config.COW_BUSINESS_STATUS_SYSTEM, "code": code,
                        "display": config.COW_BUSINESS_STATUS.get(code, code)}],
            "text": config.COW_BUSINESS_STATUS.get(code, code)}


def _concept(system: str, table: dict, code: str | None) -> dict | None:
    """CodeableConcept from a provisional value set; falls back to free text."""
    if not code:
        return None
    display = table.get(code)
    if display:
        return {"coding": [{"system": system, "code": code, "display": display}],
                "text": display}
    return {"text": code}   # unrecognized code -> carry the text (degraded)


def decline_reason_concept(code: str | None) -> dict | None:
    """Task.statusReason for a PCC-56 decline (coded reason)."""
    return _concept(config.DECLINE_REASON_SYSTEM, config.DECLINE_REASONS, code)


def noshow_reason_concept(code: str | None) -> dict | None:
    return _concept(config.NOSHOW_REASON_SYSTEM, config.NOSHOW_REASONS, code)


def practice_reference(name: str, oid: str) -> dict | None:
    """The practice that accepted, for Task.owner. 360X does not name the clinician."""
    ref: dict = {}
    if name:
        ref["display"] = name
    if oid:
        ref["identifier"] = {"system": "urn:ietf:rfc:3986", "value": f"urn:oid:{oid}"}
    return ref or None


def interim_observation(referral_id: str, patient_ref: str | None,
                        finding: str, value: str | None = None) -> dict:
    """A single interim finding Observation for PCC-59 (in addition to the note)."""
    obs = {"resourceType": "Observation", "_fullUrl": _urn(),
           "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral_id}],
           "status": "preliminary",
           "code": {"text": finding or "Interim finding"}}
    if patient_ref:
        obs["subject"] = {"reference": patient_ref}
    if value:
        obs["valueString"] = value
    return obs


def outcome_observation(referral_id: str, patient_ref: str | None, words: str) -> dict:
    """The sender's own words about the outcome (PCC-57), as text. Never coded here."""
    obs = {"resourceType": "Observation", "_fullUrl": _urn(),
           "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral_id}],
           "status": "final", "code": {"text": "Referral outcome"}, "valueString": words}
    if patient_ref:
        obs["subject"] = {"reference": patient_ref}
    return obs


def build_cancellation_task(referral_id: str, *, task_ref: str | None,
                            patient_name: str = "", requester: str = "",
                            reason: str | None = None) -> dict:
    """The guide's cancellation Task: the sender *asks* to stop the referral. The
    receiver accepts or rejects it on this Task; the referral's own Task is unchanged."""
    task = {"resourceType": "Task", "_fullUrl": _urn(),
            "meta": {"profile": [config.PROFILE_ODE_CANCELLATION_TASK]},
            "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral_id}],
            "status": "requested", "intent": "order",
            "code": {"coding": [{"system": "http://hl7.org/fhir/CodeSystem/task-code",
                                 "code": "abort"}]}}
    # A referral that is not known here has no address. Its number says which one is meant.
    task["focus"] = {"reference": task_ref} if task_ref else {
        "type": "Task", "identifier": {"system": config.SYS_REFERRAL_ID, "value": referral_id}}
    if patient_name:
        task["for"] = {"display": patient_name}
    if requester:
        task["requester"] = {"display": requester}
    if reason:
        task["statusReason"] = {"text": reason}
    return task


def build_medication_list(referral_id: str, patient_ref: str | None,
                          med_urls: list[str]) -> dict:
    """The ODEMedicationList (`List`) aggregating the patient's current medications.

    Per the ODE contract this is a base-FHIR `List` (status=current, mode=snapshot,
    code=LOINC 10160-0) whose entries reference the US Core MedicationRequests. It
    travels inside the referral Bundle and is referenced from ServiceRequest.supportingInfo.
    """
    lst = {"resourceType": "List", "_fullUrl": _urn(),
           "meta": {"profile": [config.PROFILE_ODE_MEDICATION_LIST]},
           "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral_id}],
           "status": "current", "mode": "snapshot",
           "title": "Medication List",
           "code": {"coding": [{"system": config.SYS_LOINC,
                                "code": config.MED_LIST_LOINC,
                                "display": "History of Medication use Narrative"}],
                    "text": "Medication List"},
           "entry": [{"item": {"reference": u}} for u in med_urls]}
    if patient_ref:
        lst["subject"] = {"reference": patient_ref}
    return lst


def token(system: str, value: str) -> str:
    """`system|value` for a FHIR search. Unescaped, a comma in a number means "or": it would find others too."""
    return "|".join(re.sub(r"([\\,|$])", r"\\\1", part) for part in (system, value))


def task_output(resources: list[dict]) -> list[dict]:
    """Wrap result resources as Task.output entries (reference by fullUrl/id)."""
    out: list[dict] = []
    for res in resources or []:
        ref = res.get("_fullUrl") or (
            f"{res['resourceType']}/{res['id']}" if res.get("id") else None)
        if not ref:
            continue
        out.append({
            "type": {"text": res["resourceType"]},
            "valueReference": {"reference": ref},
        })
    return out


def build_appointment(referral_id: str, *, status: str,
                      appointment_id: tuple[str, str] | None = None,
                      service_request_ref: str | None = None,
                      start: str | None = None, end: str | None = None,
                      patient_name: str = "", provider: dict | None = None,
                      comment: str | None = None) -> dict:
    """The appointment a PCC-60 message is about. The same appointment id in a later
    message is the same appointment. 360X often gives no end time, and none is made up.
    FHIR asks for both times or neither, and for both on a visit that is booked. So a time
    that is not known says so (data-absent-reason)."""
    appt = {"resourceType": "Appointment", "_fullUrl": _urn(),
            "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral_id}],
            "status": status}
    if appointment_id:
        value, authority = appointment_id
        oid = authority.replace(".", "").isdigit()
        appt["identifier"].append(
            {"system": f"urn:oid:{authority}" if oid else authority, "value": value}
            if authority else {"value": value})
    comments = [comment] if comment else []
    for name, value in (("start", start), ("end", end)):
        if not value:
            continue
        if re.search(r"T.*(Z|[+-]\d\d:\d\d)$", value):
            appt[name] = value
        else:                           # an instant needs a zone; keep what was said
            comments.append(f"Appointment {name} as sent, without a time zone: {value}")
    if status != "cancelled" or "start" in appt or "end" in appt:
        for name in ("start", "end"):
            if name not in appt:
                appt[f"_{name}"] = {"extension": [{"url": config.EXT_ABSENT, "valueCode": "unknown"}]}
    if comments:
        appt["comment"] = "\n".join(comments)
    if service_request_ref:
        appt["basedOn"] = [{"reference": service_request_ref}]
    actors = []
    if patient_name:
        actors.append({"display": patient_name})
    if provider:
        actor = {"display": provider.get("name") or provider.get("npi")}
        if provider.get("npi"):
            actor["identifier"] = {"system": config.SYS_NPI, "value": provider["npi"]}
        actors.append(actor)
    if actors:
        appt["participant"] = [{"actor": a, "status": "accepted"} for a in actors]
    return appt


def build_communication(referral_id: str, patient_ref: str | None,
                        task_ref: str | None, *, reason: str,
                        reason_code: str | None = None,
                        reschedule: str | None = None,
                        order_ref: str | None = None) -> dict:
    """COW reply resource for PCC-61 No-Show Notification.

    `reason_code` (optional) is a coded no-show reason; `reschedule` is a free-text
    reschedule instruction carried in the payload.
    """
    payloads = [{"contentString": reason}]
    if reschedule:
        payloads.append({"contentString": f"Reschedule: {reschedule}"})
    comm = {"resourceType": "Communication", "_fullUrl": _urn(),
            "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral_id}],
            "status": "completed",
            "reasonCode": [noshow_reason_concept(reason_code) or {"text": reason}],
            "payload": payloads}
    if patient_ref:
        comm["subject"] = {"reference": patient_ref}
    if task_ref:
        comm["partOf"] = [{"reference": task_ref}]
    if order_ref:
        comm["basedOn"] = [{"reference": order_ref}]
    return comm


def task_snapshot(referral_id: str, task_id: str | None, status: str,
                  business_status: str, *, focus_ref: str | None = None,
                  patient_ref: str | None = None,
                  outputs: list[dict] | None = None,
                  owner: str | dict | None = None,
                  status_reason: dict | None = None,
                  note: str | None = None,
                  period_end: str | None = None) -> dict:
    """A COW Task resource snapshot for the harness inbox / export (what the PMS
    would read from the FHIR server after the bridge applied a reply). Carries the
    reply content (owner/statusReason/note/restriction) when supplied."""
    task = {"resourceType": "Task",
            "meta": {"profile": [config.PROFILE_COW_TASK]},
            "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral_id}],
            "status": status, "intent": "order",
            "businessStatus": business_status_concept(business_status),
            "code": {"coding": [{
                "system": "http://hl7.org/fhir/CodeSystem/task-code",
                "code": "fulfill"}]}}
    if task_id:
        task["id"] = task_id
    if focus_ref:
        task["focus"] = {"reference": focus_ref}
    if patient_ref:
        task["for"] = {"reference": patient_ref}
    if owner:
        task["owner"] = {"reference": owner} if isinstance(owner, str) else owner
    if status_reason:
        task["statusReason"] = status_reason
    if note:
        task["note"] = [{"text": note}]
    if period_end:
        task["restriction"] = {"period": {"end": period_end}}
    if outputs:
        task["output"] = outputs
    return task
