"""What the dental side found and did, in words, for the document that goes back to the doctor.

The doctor reads this text and nothing else. So three rules hold for every resource:
what was not done or is not true never reads as if it was; nothing is left out without a loss note;
and what was entered in error is not sent.
"""
from __future__ import annotations

import re

from . import arex_common, config

# Part of a FHIR resource that is no news for the reader, or that is said elsewhere in the document.
TECHNICAL = {"resourceType", "id", "meta", "identifier", "text", "language", "implicitRules", "contained", "extension",
             "subject", "patient", "encounter", "status", "code", "category", "issued", "intent", "priority", "basedOn", "partOf",
             "medicationCodeableConcept", "medicationReference", "vaccineCode", "clinicalStatus", "verificationStatus", "bodySite",
             "doNotPerform", "presentedForm", "instantiatesCanonical", "instantiatesUri", "userSelected", "system", "version", "div", "reference"}
# Resources that say who, where or how, not what was found: named in one loss note.
AROUND = {"Practitioner", "PractitionerRole", "Organization", "Location", "Encounter", "Device", "Endpoint", "RelatedPerson", "Coverage",
          "Provenance", "List", "OperationOutcome", "Medication", "Group", "Specimen", "Substance"}
# Carried in another way, or only for machines.
ELSEWHERE = {"Patient", "Task", "Provenance", "DocumentReference", "Media", "Binary"}

DONE = {"completed", "final", "amended", "corrected", "active", "current", "finished"}
STATUS = {
    ("Procedure", "not-done"): "NOT DONE", ("Procedure", "preparation"): "PLANNED, NOT DONE YET", ("Procedure", "in-progress"): "STARTED, NOT FINISHED",
    ("Procedure", "stopped"): "STOPPED BEFORE THE END", ("Observation", "cancelled"): "NOT DONE", ("DiagnosticReport", "cancelled"): "NOT DONE",
    ("Observation", "registered"): "NO RESULT YET", ("DiagnosticReport", "registered"): "NO RESULT YET",
    ("MedicationRequest", "completed"): "NO LONGER TAKEN", ("MedicationRequest", "stopped"): "STOPPED", ("MedicationStatement", "completed"): "NO LONGER TAKEN",
    ("MedicationStatement", "not-taken"): "NOT TAKEN", ("CarePlan", "completed"): "PLAN CARRIED OUT", ("CarePlan", "revoked"): "PLAN WITHDRAWN",
    ("ServiceRequest", "revoked"): "WITHDRAWN",
}
# What a problem's or an allergy's status can say, the weightiest first: whoever sends two, the first of these counts.
KNOWN = ("entered-in-error", "refuted", "differential", "provisional", "unconfirmed", "confirmed",
         "resolved", "remission", "inactive", "recurrence", "relapse", "active")
VERIFICATION = {"refuted": "RULED OUT", "unconfirmed": "NOT CONFIRMED", "provisional": "NOT CONFIRMED", "differential": "NOT CONFIRMED, ONE OF SEVERAL"}
NAMES = {"Procedure": "Procedure", "Condition": "Problem", "MedicationRequest": "Medication", "MedicationStatement": "Medication",
         "MedicationAdministration": "Medication given", "AllergyIntolerance": "Allergy or intolerance", "Observation": "Finding",
         "DiagnosticReport": "Report", "ServiceRequest": "Ordered or advised", "ClinicalImpression": "Assessment", "CarePlan": "Plan"}
LABELS = {"note": "note", "statusReason": "reason", "reasonCode": "reason", "reasonReference": "reason", "performedDateTime": "date", "performedPeriod": "date", "effectiveDateTime": "date",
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
        start, end = value.get("start"), value.get("end")
        return f"{start} to {end}" if start and end else f"until {end}" if end else f"from {start}"
    if {"low", "high"} & set(value) and not set(value) - {"low", "high", "extension", "id", "text", "type"}:
        low, high = words(value.get("low")), words(value.get("high"))
        return f"{low} to {high}" if low and high else f"up to {high}" if high else f"{low} or more"
    if "contentType" in value and {"data", "url"} & set(value) or "data" in value and len(str(value["data"])) > 500:
        return f"a file that is not in this document ({value.get('title') or value.get('contentType') or 'without a name'})"
    if "reference" in value or set(value) <= {"display", "type", "identifier"}:
        return words(value.get("display"))
    if isinstance(value.get("code"), dict) and any(k.startswith("value") or k == "dataAbsentReason" for k in value):    # component
        said = f"{words(value['code'])} = {result(value) or 'no value given'}"
        beside = {k: v for k, v in value.items() if k not in ("code", "dataAbsentReason") and not k.startswith("value")}
        return ", ".join(x for x in (said, words({"item": 0} | beside).removeprefix("0").removeprefix(", ")) if x)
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


def everything(results: list[dict]) -> tuple[list[dict], dict[str, dict]]:
    """(all resources, also those in a Bundle or inside another one; the address of each -> the resource)"""
    found, book = [], {}

    def take(res: dict, address: str = "") -> None:
        if res.get("resourceType") == "Bundle":
            for e in res.get("entry", []):
                if e.get("resource"):
                    take(e["resource"], e.get("fullUrl", ""))
            return
        inside = {f"#{c.get('id')}": c for c in res.get("contained", [])}
        if inside:                              # "#1" is another resource in every resource: make the addresses one of a kind
            mark = f"#{len(book)}-"
            res = _renamed({k: v for k, v in res.items() if k != "contained"}, set(inside), mark)
            for local, c in inside.items():
                c = _renamed(c, set(inside), mark)
                book[mark + local[1:]] = c
                found.append(c)
        found.append(res)
        for a in (address, res.get("_fullUrl"), f"{res['resourceType']}/{res['id']}" if res.get("id") else ""):
            if a:
                book[address_of(a)] = res
    for r in results:
        take(r)
    return found, book


def address_of(reference: str) -> str:
    """Without the version, and without the server: "Patient/1"."""
    reference = str(reference).split("/_history/")[0]
    return reference if reference.startswith(("#", "urn:")) else "/".join(reference.rsplit("/", 2)[-2:])


def _renamed(value, local: set, mark: str):
    if isinstance(value, list):
        return [_renamed(v, local, mark) for v in value]
    if not isinstance(value, dict):
        return value
    return {k: mark + v[1:] if k == "reference" and v in local else _renamed(v, local, mark) for k, v in value.items()}


def named(value, book: dict[str, dict]):
    """The same resource, where each reference has the name of what it points to."""
    if isinstance(value, list):
        return [named(v, book) for v in value]
    if not isinstance(value, dict):
        return value
    value = {k: named(v, book) for k, v in value.items()}
    if isinstance(value.get("reference"), str):
        target = book.get(address_of(value["reference"]))
        own = _name(target, book) if target else ""
        if own:                                 # what the resource says comes before what the reference says about it
            value["display"] = own
    return value


def _name(res: dict, book: dict[str, dict]) -> str:
    kind = res["resourceType"]
    if kind == "PractitionerRole":
        res = book.get(address_of((res.get("practitioner") or {}).get("reference", "")), {})
        return (_name(res, {}) if res else "")
    if isinstance(res.get("name"), str):
        return res["name"]
    if isinstance(res.get("name"), list) and res["name"]:
        n = res["name"][0]
        return n.get("text") or " ".join([*n.get("prefix", []), *n.get("given", []), *filter(None, [n.get("family")]), *n.get("suffix", [])])
    what = words(res.get("code") or res.get("medicationCodeableConcept") or res.get("vaccineCode") or res.get("summary") or res.get("description") or res.get("title"))
    return ": ".join(x for x in (*marks_of(res), what) if x) if what else ""


def state(concept: dict | None) -> str:
    """The status in a CodeableConcept: a code of FHIR's wherever it stands, else the sender's own words."""
    if not concept:
        return ""
    said = [w for c in concept.get("coding", []) for w in (c.get("code"), c.get("display")) if w] + [concept.get("text") or ""]
    plain = {re.sub(r"[\s_-]+", "-", w.strip().lower()) for w in said}
    return next((k for k in KNOWN if k in plain), "") or words(concept)


def about(subject) -> str:
    """The kind of thing that a result is about, if the reference says it: "Patient", "Device"."""
    subject = subject if isinstance(subject, dict) else {}
    address = address_of(subject.get("reference") or "")
    return subject.get("type") or (address.split("/")[0] if "/" in address else "")


def marks_of(res: dict) -> list[str]:
    """What has to stand in front of the name, so that nobody takes it for a fact of today."""
    kind, status = res.get("resourceType", ""), str(res.get("status") or "").strip().lower()
    verified, clinical = state(res.get("verificationStatus")), state(res.get("clinicalStatus"))
    if "entered-in-error" in (status, verified, clinical):
        return ["ENTERED IN ERROR"]
    other = about(res.get("subject"))
    marks = [f"NOT ABOUT THE PATIENT, BUT A {label(other).upper()}" if other not in ("", "Patient") else "",
             VERIFICATION.get(verified) or ("" if verified in ("", "confirmed") else f"STATUS {verified.upper()}"),
             "" if clinical in ("", "active") else clinical.upper(), "DO NOT GIVE OR DO" if res.get("doNotPerform") else "",
             STATUS.get((kind, status)) or ("" if status in DONE or not status else status.replace("-", " ").upper())]
    return [m for m in marks if m]


def unsaid(value, key: str = "") -> set[str]:
    """Where a reference points to something that has no name here."""
    if isinstance(value, list):
        return {k for v in value for k in unsaid(v, key)}
    if not isinstance(value, dict):
        return set()
    here = {key} if value.get("reference") and not value.get("display") else set()
    return here | {k for name, v in value.items() if name not in TECHNICAL - {"code", "bodySite", "medicationReference"} for k in unsaid(v, name)}


def has_modifier(value) -> bool:
    if isinstance(value, list):
        return any(map(has_modifier, value))
    return isinstance(value, dict) and (bool(value.get("modifierExtension")) or any(has_modifier(v) for k, v in value.items() if k != "contained"))


def is_held_back(res: dict) -> bool:
    return marks_of(res) == ["ENTERED IN ERROR"] or has_modifier(res)


MEDICINES = {"MedicationRequest", "MedicationStatement", "Medication", "MedicationAdministration", "MedicationDispense"}


def is_medication_list(res: dict) -> bool:
    if res.get("resourceType") != "List" or arex_common.is_manifest(res):
        return False
    codes = {(c.get("system"), c.get("code")) for c in (res.get("code") or {}).get("coding", [])}
    return (("http://loinc.org", config.MED_LIST_LOINC) in codes or arex_common.has_profile(res, "medication-list")
            or any(address_of(_item(e).get("reference") or "").split("/")[0] in MEDICINES or _item(e).get("type") in MEDICINES
                   for e in res.get("entry") or []))


def _item(entry: dict) -> dict:
    return entry.get("item") or {}


def listed(res: dict) -> list[str]:
    """What a medication list in use points to: not what was taken off it."""
    if is_held_back({**res, "entry": []}) or res.get("status") not in (None, "current"):
        return []
    return [_item(e)["reference"] for e in res.get("entry") or [] if _item(e).get("reference") and not e.get("deleted") and not has_modifier(e)]


def with_listed(results: list[dict], read, server: str = "") -> list[dict]:
    """The results, and the medicines that a medication list among them points to and that did not come with it.
    `read` gives the resource at "Type/id" of `server`. What can not be read is left to `describe_list`."""
    found, book = everything(results)
    more, no_answer = [], False

    def get(reference: str) -> dict:
        nonlocal no_answer
        address = address_of(reference)
        own = reference.split("/_history/")[0].removeprefix(f"{server}/" if server else "")
        if address in book or no_answer or address.split("/")[0] not in MEDICINES or not re.fullmatch(r"[A-Za-z]+/[A-Za-z0-9\-.]{1,64}", own):
            return {}                           # here already, no medicine, or on another server
        try:
            res = read(address)
        except Exception as exc:
            status = getattr(exc, "status", None) or getattr(getattr(exc, "response", None), "status_code", None) or 0
            no_answer = not (400 <= status < 500 and status != 401)     # the server fails: do not wait for it once per medicine
            return {}
        if not isinstance(res, dict) or f"{res.get('resourceType')}/{res.get('id')}" != address:
            return {}
        book[address] = res
        more.append(res)
        return res

    for reference in [r for res in found if is_medication_list(res) for r in listed(res)]:
        get((get(reference).get("medicationReference") or {}).get("reference") or "")
    return [*results, *more]


def describe_list(res: dict, book: dict[str, dict]) -> tuple[list[str], list[str]]:
    """(what the doctor must read about a medication list, beside the medicines, which have their own lines; the loss notes)"""
    head, entries = {**res, "entry": []}, res.get("entry") or []
    if is_held_back(head):
        return [], describe(head)[1]
    if res.get("status") not in (None, "current"):
        return [f"Medication list: {res['status'].upper()}, NO LONGER IN USE"], ["A medication list that is no longer in use: what it points to is not read."]
    said = [f"{label(k)}: {words(res[k])}" for k in ("date", "note", "emptyReason") if words(res.get(k))]
    if res.get("mode") == "changes":
        said.insert(0, "ONLY WHAT CHANGED, not all medication")
    if not entries:
        said.insert(0, "sent without any medication. This alone does not say that the patient takes none")
    lines, loss, unread = ["Medication list: " + " | ".join(said)] if said else [], [], 0
    for entry in entries:
        item = _item(entry)
        there = book.get(address_of(item.get("reference") or ""))
        name = (words(there.get("code") or there.get("medicationCodeableConcept") or named(there.get("medicationReference"), book)) if there else "") or words(item)
        flag = words(entry.get("flag"))
        beside = f" | {flag}" if flag else ""
        if has_modifier(entry):
            loss.append(f"Medication list: '{name or 'an entry without a name'}' has an extension that changes its meaning, and the bridge does not know it: not sent.")
        elif there and is_held_back(there):
            continue                            # not sent, and a loss note says so
        elif entry.get("deleted"):
            lines.append(f"Medication: REMOVED FROM THE LIST: {name or 'no name given'}{beside}")
        elif there and there["resourceType"] == "Medication":
            lines.append(f"Medication: {name or 'no name given'}{beside}")
        elif there:                             # it has its own line
            lines += [f"Medication list: {name or 'no name given'}{beside}"] if flag else []
        elif name:
            lines.append(f"Medication: {name}{beside} | only the name on the list was received")
            loss.append(f"Medication list: only the name of '{name}' is carried, the medication itself could not be read.")
        else:
            unread += 1
            loss.append(f"Medication list: {item.get('reference') or 'an entry without a reference'} could not be read: not carried.")
    if unread:
        lines.append(f"Medication list: {unread} MORE ON THE LIST COULD NOT BE READ. Ask the dental office.")
    return lines, loss


def describe(res: dict) -> tuple[str, list[str]]:
    """(the line for the doctor, or "" if none is sent; the loss notes)."""
    kind, loss, used = res.get("resourceType", ""), [], set()
    what = words(res.get("code") or res.get("medicationCodeableConcept") or res.get("medicationReference") or res.get("vaccineCode"))
    marks, status = marks_of(res), res.get("status")
    name = f"{kind} '{what or words(res.get('summary') or res.get('description') or res.get('title')) or 'without a name'}'"
    if marks == ["ENTERED IN ERROR"]:
        return "", [f"{name} was entered in error: not sent."]
    if has_modifier(res):
        return "", [f"{name} has an extension that changes its meaning, and the bridge does not know it: not sent. Tell the doctor in another way."]

    if kind == "ClinicalImpression":
        what, used = words(res.get("summary")) or what, {"summary"}
    elif kind == "CarePlan":
        key = "description" if res.get("description") else "title"
        what, used = words(res.get(key)) or what, {key}
    if not what:
        loss.append(f"{name}: the dental side gave no words for it.")
    head = "Dental procedure (CDT)" if kind == "Procedure" and is_cdt(res) else "Periodontal finding" if is_perio(res) else NAMES.get(kind) or kind
    if kind == "Procedure" and not status:
        loss.append(f"{name}: the dental side does not say whether it was done.")
    line = ", ".join(marks)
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
    silent += sorted((unsaid(res) - set(silent)) | {url.rsplit("/", 1)[-1] for url in extensions(res)})
    if silent:
        loss.append(f"{name}: not carried: {', '.join(silent)}.")
    if kind == "Procedure" and is_cdt(res):
        loss.append(f"CDT procedure '{what}' -> narrative only")
    elif is_perio(res):
        loss.append(f"Periodontal observation '{what}' -> narrative only")
    elif kind not in ("Procedure", "ClinicalImpression", "CarePlan"):
        loss.append(f"{name} -> narrative only")
    return line, loss


def extensions(value) -> list[str]:
    """The addresses of all extensions, at any depth."""
    if isinstance(value, list):
        return [u for v in value for u in extensions(v)]
    if not isinstance(value, dict):
        return []
    return [x.get("url", "extension") for x in value.get("extension") or []] + [
        u for k, v in value.items() if k not in ("extension", "contained", "text", "meta") for u in extensions(v)]
