"""What the dental side found and did, in words, for the document that goes back to the doctor.

The doctor reads this text and nothing else. So three rules hold for every resource:
what was not done or is not true never reads as if it was; nothing is left out without a loss note;
and what was entered in error is not sent.
"""
from __future__ import annotations

import re

from . import config

# Part of a FHIR resource that is no news for the reader, or that is said elsewhere in the document.
TECHNICAL = {"resourceType", "id", "meta", "identifier", "text", "language", "implicitRules", "contained", "extension",
             "subject", "patient", "encounter", "status", "code", "category", "issued", "intent", "priority", "basedOn", "partOf",
             "medicationCodeableConcept", "medicationReference", "vaccineCode", "clinicalStatus", "verificationStatus", "bodySite",
             "doNotPerform", "instantiatesCanonical", "instantiatesUri", "userSelected", "system", "version", "div", "reference"}
# Resources that say who, where or how, not what was found: named in one loss note.
AROUND = {"Practitioner", "PractitionerRole", "Organization", "Location", "Encounter", "Device", "Endpoint", "RelatedPerson", "Coverage"}
# Carried in another way, or only for machines.
ELSEWHERE = {"Patient", "Task", "Provenance", "DocumentReference", "Media", "Binary", "List", "OperationOutcome"}

DONE = {"completed", "final", "amended", "corrected", "active", "current", "finished"}
STATUS = {
    ("Procedure", "not-done"): "NOT DONE", ("Procedure", "preparation"): "PLANNED, NOT DONE YET", ("Procedure", "in-progress"): "STARTED, NOT FINISHED",
    ("Procedure", "stopped"): "STOPPED BEFORE THE END", ("Observation", "cancelled"): "NOT DONE", ("DiagnosticReport", "cancelled"): "NOT DONE",
    ("MedicationRequest", "completed"): "NO LONGER TAKEN", ("MedicationRequest", "stopped"): "STOPPED", ("MedicationStatement", "completed"): "NO LONGER TAKEN",
    ("MedicationStatement", "not-taken"): "NOT TAKEN", ("CarePlan", "completed"): "PLAN CARRIED OUT", ("CarePlan", "revoked"): "PLAN WITHDRAWN",
    ("ServiceRequest", "revoked"): "WITHDRAWN",
}
VERIFICATION = {"refuted": "RULED OUT", "unconfirmed": "NOT CONFIRMED", "provisional": "NOT CONFIRMED", "differential": "NOT CONFIRMED, ONE OF SEVERAL"}
NAMES = {"Procedure": "Procedure", "Condition": "Problem", "MedicationRequest": "Medication", "MedicationStatement": "Medication",
         "MedicationAdministration": "Medication given", "AllergyIntolerance": "Allergy or intolerance", "Observation": "Finding",
         "DiagnosticReport": "Report", "ServiceRequest": "Ordered or advised", "ClinicalImpression": "Assessment", "CarePlan": "Plan"}
LABELS = {"note": "note", "statusReason": "reason", "reasonCode": "reason", "performedDateTime": "date", "performedPeriod": "date", "effectiveDateTime": "date",
          "effectivePeriod": "date", "onsetDateTime": "since", "abatementDateTime": "until", "authoredOn": "written on", "recordedDate": "recorded on",
          "occurrenceDateTime": "date", "dosageInstruction": "dose", "dosage": "dose", "conclusionCode": "conclusion", "performer": "by", "requester": "by",
          "component": "details"}


def words(value) -> str:
    """Any FHIR value as a person would write it."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return "; ".join(dict.fromkeys(w for w in map(words, value) if w))
    if not isinstance(value, dict):
        return "" if value is None else str(value).strip()
    if "coding" in value:
        return words(value.get("text")) or words(value["coding"])
    if "code" in value and isinstance(value["code"], str) and "value" not in value:         # Coding
        return words(value.get("display")) or (f"code {value['code']}" + (f" of {value['system']}" if value.get("system") else ""))
    if "value" in value and isinstance(value["value"], (int, float)):                       # Quantity
        return " ".join(x for x in (value.get("comparator", ""), str(value["value"]), words(value.get("unit") or value.get("code"))) if x)
    if "numerator" in value or "denominator" in value:
        return f"{words(value.get('numerator'))} / {words(value.get('denominator'))}"
    if {"start", "end"} & set(value) and not set(value) - {"start", "end", "extension", "id"}:
        return f"{value.get('start', '')} to {value.get('end', '')}".strip() if value.get("end") else f"from {value['start']}"
    if {"low", "high"} & set(value) and not set(value) - {"low", "high", "extension", "id", "text", "type"}:
        return " to ".join(w for w in (words(value.get("low")), words(value.get("high"))) if w)
    if "reference" in value or set(value) <= {"display", "type", "identifier"}:
        return words(value.get("display"))
    if isinstance(value.get("code"), dict) and any(k.startswith("value") or k == "dataAbsentReason" for k in value):    # component
        return f"{words(value['code'])} = {result(value) or 'no value given'}"
    said = []
    for key, inner in value.items():
        text = "" if key in TECHNICAL - {"text", "code", "status", "bodySite", "doNotPerform"} else words(inner)
        if text:
            said.append(text if key in ("text", "code") or key.startswith("item") else f"{label(key)}: {text}")
    return ", ".join(said)


def label(key: str) -> str:
    return LABELS.get(key) or re.sub(r"(?<=[a-z])([A-Z])", lambda m: " " + m.group(1).lower(), re.sub(r"(CodeableConcept|DateTime|Period|String|Quantity|Reference)$", "", key))


def result(res: dict) -> str:
    """The value of an observation: a "no" or "absent" is a result too."""
    for key, value in res.items():
        if key.startswith("value"):
            return words(value)
    return f"not known ({words(res['dataAbsentReason'])})" if res.get("dataAbsentReason") else ""


def is_cdt(res: dict) -> bool:
    return any(c.get("system") == config.SYS_CDT for c in (res.get("code") or {}).get("coding", []))


def is_perio(res: dict) -> bool:
    return any("perio" in p.lower() for p in (res.get("meta") or {}).get("profile", [])) or res.get("_dental_perio") is True


def teeth(res: dict) -> str:
    sites = res.get("bodySite") or []
    named = [words(s) for s in (sites if isinstance(sites, list) else [sites])]
    named = ", ".join(n for n in named if n)
    if not named:
        return ""
    dental = is_cdt(res) or is_perio(res)
    return f" (tooth {named})" if dental and not named.lower().startswith(("tooth", "teeth")) else f" ({named})"


def describe(res: dict) -> tuple[str, list[str]]:
    """(the line for the doctor, or "" if none is sent; the loss notes)."""
    kind, loss, used = res.get("resourceType", ""), [], set()
    what = words(res.get("code") or res.get("medicationCodeableConcept") or res.get("medicationReference") or res.get("vaccineCode"))
    verified, clinical = (words_of_code(res.get(k)) for k in ("verificationStatus", "clinicalStatus"))
    status = res.get("status") or ""
    name = f"{kind} '{what or words(res.get('summary') or res.get('description') or res.get('title')) or 'without a name'}'"
    if "entered-in-error" in (status, verified):
        return "", [f"{name} was entered in error: not sent."]
    if res.get("modifierExtension"):
        return "", [f"{name} has an extension that changes its meaning, and the bridge does not know it: not sent. Tell the doctor in another way."]

    if kind == "ClinicalImpression":
        what, used = words(res.get("summary")) or what, {"summary"}
    elif kind == "CarePlan":
        key = "description" if res.get("description") else "title"
        what, used = words(res.get(key)) or what, {key}
    if not what:
        loss.append(f"{name}: the dental side gave no words for it.")
    head = "Dental procedure (CDT)" if kind == "Procedure" and is_cdt(res) else "Periodontal finding" if is_perio(res) else NAMES.get(kind) or kind
    marks = [VERIFICATION.get(verified, ""), "" if clinical in ("", "active") else clinical.upper(), "DO NOT GIVE OR DO" if res.get("doNotPerform") else ""]
    marks.append(STATUS.get((kind, status)) or ("" if status in DONE or not status else status.replace("-", " ").upper()))
    if kind == "Procedure" and not status:
        loss.append(f"{name}: the dental side does not say whether it was done.")
    line = ", ".join(m for m in marks if m)
    line = f"{head}: " + (f"{line}: " if line else "") + (what or "no name given") + teeth(res)
    if kind == "Observation":
        value = result(res)
        used |= {k for k in res if k.startswith("value")} | {"dataAbsentReason"}
        if value or not res.get("component"):
            line += f" = {value or 'no value given'}"
        if not value and not res.get("component"):
            loss.append(f"{name}: the dental side gave no value.")

    more, silent = [], []
    for key, value in res.items():
        if key in TECHNICAL or key in used or key.startswith("_"):
            continue
        text = words(value)
        if text and text != what:
            more.append(f"{label(key)}: {text}")
        elif not text and value:
            silent.append(key)
    if more:
        line += " | " + " | ".join(more)
    silent += sorted({url.rsplit("/", 1)[-1] for url in extensions(res)})
    if silent:
        loss.append(f"{name}: not carried: {', '.join(silent)}.")
    if kind == "Procedure" and is_cdt(res):
        loss.append(f"CDT procedure '{what}' -> narrative only")
    elif is_perio(res):
        loss.append(f"Periodontal observation '{what}' -> narrative only")
    elif kind not in ("Procedure", "ClinicalImpression", "CarePlan"):
        loss.append(f"{name} -> narrative only")
    return line, loss


def words_of_code(concept: dict | None) -> str:
    return next((c["code"] for c in (concept or {}).get("coding", []) if c.get("code")), "")


def extensions(value) -> list[str]:
    """The addresses of all extensions, at any depth."""
    if isinstance(value, list):
        return [u for v in value for u in extensions(v)]
    if not isinstance(value, dict):
        return []
    return [x.get("url", "extension") for x in value.get("extension") or []] + [
        u for k, v in value.items() if k not in ("extension", "contained", "text", "meta") for u in extensions(v)]
