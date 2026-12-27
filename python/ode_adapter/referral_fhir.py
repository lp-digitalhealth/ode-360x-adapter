"""Structured referral -> rich FHIR transaction Bundle.

A referral has to carry enough for the receiver to **diagnose, treat, and bill**.
This module turns the harness's structured referral intake (patient, coverage,
referring + rendering providers, coded diagnoses, requested service, the date
to be seen by, clinical justification) into the FHIR resources that express all of that:

    Patient, Coverage (+ payer Organization), Practitioner/PractitionerRole/
    Organization for BOTH the referring (requester) and rendering (performer)
    providers, Condition(s) with ICD-10-CM/SNOMED, a ServiceRequest that ties them
    together (code = requested service, reasonCode/reasonReference =
    diagnoses, requester, performer, insurance = Coverage, note = justification),
    a COW Task, and a Provenance.

A profile is named only where what it requires was given. Nothing is made up to fit one: what is
missing for it is told in the loss notes. The build checks the result with HL7's validator
(tools/validate_output.py).

This is the modern ODE Native representation; the degraded 360X C-CDA form of the same
referral is built in fhir_to_ccda.build_referral_note. Both consume the same input
dict shape (see `_get`), so the two directions stay in step.
"""
from __future__ import annotations

import re
import uuid

from . import config, cow
from .hl7v2 import is_npi

US_CORE = "http://hl7.org/fhir/us/core/StructureDefinition/us-core-"
RELATIONSHIPS = {"self", "spouse", "child", "parent", "common", "other", "injured"}
CREDENTIALS = {"DDS", "DMD", "BDS", "MD", "DO", "MBBS", "PhD", "DNP", "NP", "FNP", "APRN", "RN", "PA", "PA-C", "RDH", "MS", "MSc", "MMSc",
               "MSD", "MPH", "FACS", "FACP", "FACD", "FAGD", "FAAPD", "Jr", "Sr", "II", "III", "IV"}
# The first word of a family name of several words, and words that name a place and not a person.
_PARTICLE = re.compile(r"(van|von|der|den|de|del|della|di|da|dos|du|la|le|el|al|bin|ibn|ben|st\.?|san|santa|mac|o)", re.I)
_NO_PERSON = re.compile(r"\b(unknown|clinic|dental|dentistry|hospital|cent(er|re)|group|practice|department|dept|team|office|provider|"
                        r"services?|care|health|medical|surgery|desk)\b", re.I)


def _urn() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


def _entry(resource: dict, rtype: str | None = None) -> dict:
    rtype = rtype or resource["resourceType"]
    return {"fullUrl": resource["_fullUrl"],
            "resource": {k: v for k, v in resource.items() if not k.startswith("_")},
            "request": {"method": "POST", "url": rtype}}


def _codeable(code: str | None, system: str | None, display: str | None) -> dict | None:
    if not code and not display:
        return None
    cc: dict = {}
    if code and system:                         # without a known system it is no code, only words
        cc["coding"] = [{"system": system, "code": code}]       # `display` is the system's own name: nobody checked it here
    cc["text"] = display or code
    return cc


def build_referral_bundle(rich: dict, loss_notes: list[str] | None = None) -> dict:
    """Return a FHIR transaction Bundle for a structured referral intake. What it could not carry, or not as
    a profile asks, is appended to `loss_notes`."""
    loss = loss_notes if loss_notes is not None else []
    referral_id = rich.get("referral_id") or "REF-UNKNOWN"
    direction = (rich.get("direction") or config.DEFAULT_DIRECTION).lower()
    entries: list[dict] = []

    patient = _build_patient(rich.get("patient") or {}, config.patient_numbers_oid(rich))
    entries.append(_entry(patient))

    # Referring (requester) and rendering (performer) providers.
    ref_role = ref_pract = ref_org = None
    referring = rich.get("referring_provider") or {}
    if referring:
        ref_pract, ref_org, ref_role = _build_provider_role(referring, loss)
        for r in (ref_pract, ref_org, ref_role):
            if r:
                entries.append(_entry(r))

    rnd_role = rnd_pract = rnd_org = None
    rendering = rich.get("rendering_provider") or {}
    if rendering:
        rnd_pract, rnd_org, rnd_role = _build_provider_role(rendering, loss)
        for r in (rnd_pract, rnd_org, rnd_role):
            if r:
                entries.append(_entry(r))

    # Coverage (billing).
    coverage = None
    cov_in = rich.get("coverage") or {}
    if cov_in.get("member_id") and not cov_in.get("payer"):
        loss.append("The insurance names no payer: it is not in the FHIR as a Coverage.")
    if cov_in.get("payer"):
        payer_org = _build_payer_org(cov_in)
        entries.append(_entry(payer_org))
        coverage = _build_coverage(cov_in, patient["_fullUrl"], payer_org["_fullUrl"])
        entries.append(_entry(coverage))

    # Diagnoses.
    conditions: list[dict] = []
    for dx in (rich.get("diagnoses") or []):
        cond = _build_condition(dx, patient["_fullUrl"])
        if cond:
            conditions.append(cond)
            entries.append(_entry(cond))

    # Current medication list (supporting clinical context for the order).
    medications: list[dict] = []
    for med in (rich.get("medications") or []):
        mr = _build_medication(med, patient["_fullUrl"])
        if mr:
            medications.append(mr)
            entries.append(_entry(mr))

    # Aggregate the meds into the ODEMedicationList (List) the contract expects; the
    # ServiceRequest references the List (not each MedicationRequest) in supportingInfo.
    support_urls: list[str] = []
    if medications:
        med_list = cow.build_medication_list(
            referral_id, patient["_fullUrl"], [m["_fullUrl"] for m in medications])
        entries.append(_entry(med_list))
        support_urls.append(med_list["_fullUrl"])

    # The referral order itself.
    service_request = _build_service_request(
        rich, direction, patient["_fullUrl"],
        ref_role["_fullUrl"] if ref_role else None,
        rnd_role["_fullUrl"] if rnd_role else None,
        [c["_fullUrl"] for c in conditions],
        [c.get("code") for c in conditions if c.get("code")],
        coverage["_fullUrl"] if coverage else None,
        support_urls, loss)
    entries.append(_entry(service_request))

    task = _build_task(referral_id, patient["_fullUrl"], service_request["_fullUrl"], rich.get("needed_by"))
    entries.append(_entry(task))

    prov = _build_provenance([service_request["_fullUrl"], task["_fullUrl"]])
    entries.append(_entry(prov))

    return {"resourceType": "Bundle", "type": "transaction", "entry": entries}


# --------------------------------------------------------------------------- #
def _build_patient(p: dict, numbers_oid: str) -> dict:
    res = {"resourceType": "Patient", "_fullUrl": _urn(),
           "meta": {"profile": [US_CORE + "patient"]},
           "identifier": [{"system": f"urn:oid:{numbers_oid}",
                           "value": p.get("mrn") or "MRN-UNKNOWN"}]}
    name = {k: v for k, v in (("family", p.get("family")), ("given", [p["given"]] if p.get("given") else None)) if v}
    if name:
        res["name"] = [name]
    res["gender"] = p.get("gender") or "unknown"
    if p.get("birthDate"):
        res["birthDate"] = p["birthDate"]
    tel = []
    if p.get("phone"):
        tel.append({"system": "phone", "value": p["phone"], "use": "home"})
    if tel:
        res["telecom"] = tel
    addr = p.get("address") or {}
    if any(addr.get(k) for k in ("line", "city", "state", "postalCode")):
        a = {}
        if addr.get("line"):
            a["line"] = [addr["line"]]
        for k in ("city", "state", "postalCode"):
            if addr.get(k):
                a[k] = addr[k]
        res["address"] = [a]
    return res


def _person_name(pr: dict) -> dict:
    """The name as written, and its parts: `family` and `given` if the intake gives them, else only where there is one
    way to read it. "First Last" and "First M. Last" are; "Dr. Nadia" and "Maria Garcia Lopez" are not."""
    said, family, given = (str(pr.get(k) or "").strip() for k in ("name", "family", "given"))
    if family:
        return {"text": said or f"{given} {family}".strip(), "family": family} | ({"given": given.split()} if given else {})
    if not said:
        return {}
    title = re.match(r"((dr|doctor|prof|professor|mr|mrs|ms|mx|miss)\b\.?\s+)*", said, re.I)[0]
    known = lambda word: word.replace(".", "") in CREDENTIALS
    name, *after = said[len(title):].split(",")
    words, suffix = name.split(), " ".join(after).split()
    while len(words) > 2 and known(words[-1]) and name != name.upper():
        suffix.insert(0, words.pop())
    first, middle, last = words[0] if words else "", words[1:-1], words[-1] if words else ""
    if (len(words) < 2 or not all(map(known, suffix)) or any(map(known, words)) or _NO_PERSON.search(name) or _PARTICLE.fullmatch(first)
            or not all(re.fullmatch(r"([^\W\d_]|['\u2019.-])+", w) for w in words)
            or not all(re.fullmatch(r"[^\W\d_]\.?", w) for w in middle) or len(last.strip(".")) < 2):
        return {"text": said}
    return {"text": said, "family": last, "given": [first, *middle]} | (
        {"prefix": title.split()} if title else {}) | ({"suffix": suffix} if suffix else {})


def _build_provider_role(pr: dict, loss: list[str]) -> tuple[dict | None, dict | None, dict]:
    npi, name = str(pr.get("npi") or "").strip(), _person_name(pr)
    if npi and not is_npi(npi):
        loss.append(f"{npi} is not a valid NPI (its check digit is wrong). It is not in the FHIR. The message to the doctor still has it: "
                    "correct it.")
        npi = ""
    if name and "family" not in name:
        loss.append(f"\"{name['text']}\": it is not clear which part is the family name. The FHIR has the name as written. To give the "
                    "parts, add `family` and `given` beside `name`.")
    pract = None
    if npi or name:
        pract = {"resourceType": "Practitioner", "_fullUrl": _urn()}
        if npi and "family" in name:
            pract["meta"] = {"profile": [US_CORE + "practitioner"]}
        if npi:
            pract["identifier"] = [{"system": config.SYS_NPI, "value": npi}]
        if name:
            pract["name"] = [name]

    org = None
    if pr.get("organization"):
        org = {"resourceType": "Organization", "_fullUrl": _urn(), "active": True,
               "name": pr["organization"], "meta": {"profile": [US_CORE + "organization"]}}
        if pr.get("organization_oid"):
            org["identifier"] = [{"system": "urn:ietf:rfc:3986",
                                  "value": "urn:oid:" + pr["organization_oid"].strip().removeprefix("urn:oid:")}]

    role = {"resourceType": "PractitionerRole", "_fullUrl": _urn()}
    if pract or not org:
        role["practitioner"] = {"reference": pract["_fullUrl"]} if pract else {"display": "Unknown Provider"}
    if org:
        role["organization"] = {"reference": org["_fullUrl"]}
    if pr.get("specialty"):
        role["specialty"] = [{"text": pr["specialty"]}]         # the intake has no code for it
    if pr.get("phone"):
        role["telecom"] = [{"system": "phone", "value": pr["phone"]}]
    return pract, org, role


def _build_payer_org(cov: dict) -> dict:
    return {"resourceType": "Organization", "_fullUrl": _urn(), "active": True,
            "meta": {"profile": [US_CORE + "organization"]},
            "type": [{"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/organization-type",
                "code": "pay", "display": "Payer"}]}],
            "name": cov["payer"]}


def _build_coverage(cov: dict, patient_url: str, payer_url: str) -> dict:
    res = {"resourceType": "Coverage", "_fullUrl": _urn(),
           "status": "active",
           "beneficiary": {"reference": patient_url},
           "payor": [{"reference": payer_url}]}
    if cov.get("member_id"):
        res["subscriberId"] = cov["member_id"]
        # As in a referral that comes in: who gave the number is not known, so it has no system.
        res["identifier"] = [{"type": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/v2-0203", "code": "MB"}]},
                              "value": cov["member_id"]}]
    rel = str(cov.get("relationship") or "").strip()
    if rel:
        res["relationship"] = ({"coding": [{
            "system": "http://terminology.hl7.org/CodeSystem/subscriber-relationship",
            "code": rel.lower()}]} if rel.lower() in RELATIONSHIPS else {}) | {"text": rel}
    if rel.lower() == "self":
        res["subscriber"] = {"reference": patient_url}
    if rel and cov.get("member_id"):            # US Core requires both
        res["meta"] = {"profile": [US_CORE + "coverage"]}
    if cov.get("group"):
        res["class"] = [{"type": {"coding": [{
            "system": "http://terminology.hl7.org/CodeSystem/coverage-class",
            "code": "group"}]}, "value": cov["group"]}]
    if cov.get("plan"):
        res.setdefault("class", []).append({"type": {"coding": [{
            "system": "http://terminology.hl7.org/CodeSystem/coverage-class",
            "code": "plan"}]}, "value": cov["plan"]})
    return res


def _build_condition(dx: dict, patient_url: str) -> dict | None:
    code = _codeable(dx.get("code"), config.system_of(dx, config.SYS_ICD10), dx.get("display"))
    if not code:
        return None
    return {"resourceType": "Condition", "_fullUrl": _urn(),
            "meta": {"profile": [US_CORE + "condition-problems-health-concerns"]},
            "clinicalStatus": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                "code": "active"}]},
            "category": [{"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/condition-category",
                "code": "problem-list-item"}]}],
            "code": code, "subject": {"reference": patient_url}}


def _build_medication(med: dict, patient_url: str) -> dict | None:
    """A current-medication-list entry -> MedicationRequest (RxNorm), mirroring the
    inbound ccda_to_fhir._build_medication so the two directions round-trip."""
    code = _codeable(med.get("code"), config.system_of(med, config.SYS_RXNORM), med.get("display"))
    if not code:
        return None
    return {"resourceType": "MedicationRequest", "_fullUrl": _urn(),
            "meta": {"profile": [US_CORE + "medicationrequest"]},
            # What the patient takes, as listed. Not an order placed here, and nobody said who prescribed it.
            "status": "active", "intent": "plan", "reportedBoolean": True,
            "medicationCodeableConcept": code,
            "subject": {"reference": patient_url}}


def _drop_cdt_coding(code: dict) -> dict:
    """Strip CDT codings from a CodeableConcept (kept text) for medical-side receivers."""
    codings = [c for c in code.get("coding", []) if c.get("system") != config.SYS_CDT]
    out = {k: v for k, v in code.items() if k != "coding"}
    if codings:
        out["coding"] = codings
    return out


def _build_service_request(rich, direction, patient_url, requester_url, performer_url,
                           condition_urls, dx_codes, coverage_url,
                           support_urls, loss) -> dict:
    svc = rich.get("service") or {}
    code = (_codeable(svc.get("code"), config.system_of(svc, config.SYS_CPT), svc.get("display"))
            or {"coding": [{"system": config.SYS_SNOMED, "code": "306206005",
                            "display": "Referral to service"}], "text": "Referral"})
    # Must-support: where the receiving clinician bills medically (medical-to-dental,
    # dental-to-medical), CDT is not carried. Drop any CDT coding but keep the text so
    # the requested service is still legible.
    if direction in config.MEDICAL_SIDE_DIRECTIONS:
        code = _drop_cdt_coding(code)
    reason_codes = []
    if rich.get("reason_text"):
        reason_codes.append({"text": rich["reason_text"]})
    reason_codes.extend([c for c in dx_codes if c])

    profile = config.REFERRAL_PROFILE_BY_DIRECTION.get(
        direction, config.PROFILE_ODE_MED_TO_DENTAL)
    support = [{"reference": u} for u in support_urls]
    missing = None
    if profile == config.PROFILE_ODE_DENTAL_TO_MEDICAL:         # it wants the finding that led to the referral
        said = rich.get("supporting_info") or rich.get("reason_text")
        support = ([{"reference": u} for u in condition_urls] or ([{"display": said}] if said else [])) + support
        missing = None if support else "a finding or a reason"
    elif profile == config.PROFILE_ODE_DENTAL_TO_DENTAL:
        cdt = any(c["system"] == config.SYS_CDT for c in code.get("coding", []))
        missing = "the tooth, for which this intake has no field" + ("" if cdt else ", and a CDT code")
    if missing:
        profile = US_CORE + "servicerequest"
        loss.append(
            f"The ODE guide requires {missing} for this kind of referral. The FHIR does not claim the guide's profile for it.")
    sr = {"resourceType": "ServiceRequest", "_fullUrl": _urn(),
          "meta": {"profile": [profile]},
          "identifier": [{"system": config.SYS_REFERRAL_ID,
                          "value": rich.get("referral_id")}],
          "status": "active", "intent": "order",
          "category": [{"coding": [{"system": config.SYS_SNOMED, "code": "103696004",
                                    "display": "Patient referral to specialist"}]}],
          "code": code, "subject": {"reference": patient_url}}
    if rich.get("needed_by"):                   # in 360X the date says how soon. There is no priority
        sr["occurrencePeriod"] = {"end": rich["needed_by"]}
    if reason_codes:
        sr["reasonCode"] = reason_codes
    if condition_urls:
        sr["reasonReference"] = [{"reference": u} for u in condition_urls]
    if requester_url:
        sr["requester"] = {"reference": requester_url}
    if performer_url:
        sr["performer"] = [{"reference": performer_url}]
    if coverage_url:
        sr["insurance"] = [{"reference": coverage_url}]
    if support:
        sr["supportingInfo"] = support
    if rich.get("supporting_info"):
        sr["note"] = [{"text": rich["supporting_info"]}]
    return sr


def _build_task(referral_id, patient_url, service_request_url, needed_by=None) -> dict:
    task = {"resourceType": "Task", "_fullUrl": _urn(),
            "meta": {"profile": [config.PROFILE_ODE_REFERRAL_TASK]},
            "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral_id}],
            "status": "requested", "intent": "order",
            "businessStatus": cow.business_status_concept("received"),
            "code": {"coding": [{
                "system": "http://hl7.org/fhir/CodeSystem/task-code",
                "code": "fulfill"}]},
            "focus": {"reference": service_request_url},
            "for": {"reference": patient_url}}
    if needed_by:
        task["restriction"] = {"period": {"end": needed_by}}
    return task


def _build_provenance(target_urls: list[str]) -> dict:
    return {"resourceType": "Provenance", "_fullUrl": _urn(),
            "target": [{"reference": u} for u in target_urls],
            "recorded": "1970-01-01T00:00:00Z",  # stamped at runtime in engine
            "activity": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/v3-DataOperation",
                "code": "CREATE"}]},
            "agent": [{"who": {"display": config.settings.adapter_id},
                       "type": {"coding": [{
                           "system": "http://terminology.hl7.org/CodeSystem/"
                           "provenance-participant-type",
                           "code": "assembler"}]}}]}
