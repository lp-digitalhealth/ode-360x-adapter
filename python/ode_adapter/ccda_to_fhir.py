"""C-CDA -> FHIR: what the two directions share, and the Consultation Note.

The referral request itself is read in request_to_fhir.py; the Consultation Note that answers
it (interim result, outcome) here. Dental content degrades on the way out, not in: see
fhir_to_ccda.py.
"""
from __future__ import annotations

import base64
import re
import uuid
import xml.parsers.expat as expat
import xml.etree.ElementTree as ET

from . import config
from .hl7v2 import read_date
from .attachments import EmbeddedMedia

NS = {"v3": "urn:hl7-org:v3"}
SSN_OID = "2.16.840.1.113883.4.1"


def _q(tag: str) -> str:
    return f"{{urn:hl7-org:v3}}{tag}"


def _text(el) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def _narrative(el) -> str:
    """The words of a section. A space stands where an item, paragraph or cell begins or ends, so that two sentences do not run together."""
    def words(node) -> str:
        inner = (node.text or "") + "".join(words(child) + (child.tail or "") for child in node)
        return f" {inner} " if node.tag in _BLOCKS else inner
    return re.sub(r"[ \t]+", " ", words(el)).strip() if el is not None else ""


def _urn() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


_BLOCKS = {_q(t) for t in ("paragraph", "item", "caption", "list", "td", "th", "tr", "br")}


def parse_cda(content: str | bytes):
    """The document's root element. Refuses anything that is not a CDA, and any DTD: a CDA has
    none, and one could make the parser expand it without limit."""
    def refuse(*_):
        raise ValueError("the document declares a DTD, which a C-CDA never does")

    look = expat.ParserCreate()              # the parser finds it in any encoding, and before it expands anything
    look.StartDoctypeDeclHandler = refuse
    try:
        look.Parse(content, True)
        root = ET.fromstring(content)
    except RecursionError as exc:
        raise ValueError("the document is nested too deeply") from exc
    except (ET.ParseError, expat.ExpatError, LookupError, ValueError) as exc:
        raise ValueError(f"the document is not readable XML: {exc}") from exc
    if root.tag != _q("ClinicalDocument"):
        raise ValueError(f"the XML document is not a C-CDA: its root is {root.tag}")
    return root


def oid_system(root: str) -> str:
    """The FHIR system for an OID or UUID: its registered address, or the number as a URN."""
    if root in config.OID_TO_SYSTEM:
        return config.OID_TO_SYSTEM[root]
    if re.fullmatch(r"[0-2](\.\d+)+", root):
        return f"urn:oid:{root}"
    return f"urn:uuid:{root.lower()}" if re.fullmatch(r"[0-9A-Fa-f-]{36}", root) else root


def _coding(code_el) -> dict | None:
    if code_el is None:
        return None
    code = code_el.get("code")
    if not code or not code_el.get("codeSystem"):
        return None
    coding = {"system": oid_system(code_el.get("codeSystem")), "code": code}
    # The sender's name is text. `display` is for the code system's own name, not checked here.
    return {"coding": [coding]} | ({"text": code_el.get("displayName")} if code_el.get("displayName") else {})


def _public(value):
    """Without the keys that start with "_": working data of the bridge, not FHIR."""
    if isinstance(value, dict):
        return {k: _public(v) for k, v in value.items() if not k.startswith("_")}
    return [_public(v) for v in value] if isinstance(value, list) else value


def _entry(method: str, url: str, resource: dict) -> dict:
    return {
        "fullUrl": resource["_fullUrl"],
        "resource": _public(resource),
        "request": {"method": method, "url": url},
    }


def extract_observation_media(root) -> list[EmbeddedMedia]:
    """Every `observationMedia` in the document: id, caption, declared media type and
    the base64 bytes. Media that is not embedded (a `reference` link, or a
    representation other than B64) is returned with `problem` set so the caller can
    record a loss note — this bridge never pulls a link inbound (no inbound mirror of
    case 3)."""
    captions: dict[str, str] = {}
    for rm in root.iter(_q("renderMultiMedia")):
        ref = rm.get("referencedObject")
        cap = _text(rm.find("v3:caption", NS))
        if ref and cap:
            captions.setdefault(ref, cap)
    out: list[EmbeddedMedia] = []
    for n, om in enumerate(root.iter(_q("observationMedia")), 1):
        mid = om.get("ID") or f"media-{n}"
        title = captions.get(mid) or mid
        value = om.find("v3:value", NS)
        declared = value.get("mediaType") if value is not None else None
        if value is None:
            out.append(EmbeddedMedia(mid, title, declared, None, "no value element"))
        elif value.get("representation", "TXT").upper() != "B64":
            ref = om.find(".//v3:reference", NS)
            out.append(EmbeddedMedia(mid, title, declared, None,
                                     "linked media is not pulled inbound"
                                     if ref is not None or value.find("v3:reference", NS)
                                     is not None else "representation is not B64"))
        else:
            try:
                raw = base64.b64decode("".join((value.text or "").split()), validate=True)
            except Exception:
                out.append(EmbeddedMedia(mid, title, declared, None, "invalid base64"))
                continue
            out.append(EmbeddedMedia(mid, title, declared, raw))
    return out


def transform_consultation_note(cda_xml: str | bytes, *, referral_id: str,
                                interim: bool = False) -> dict:
    """Parse a 360X Consultation Note C-CDA (PCC-57 outcome or PCC-59 interim) into a
    FHIR transaction Bundle of outcome resources.

    This is the mirror of fhir_to_ccda.build_consultation_note: the receiving side
    of the loop. It decomposes the note into Patient, a ClinicalImpression
    (assessment), any structured Procedure/Observation entries, a CarePlan (plan),
    and a DocumentReference wrapping the whole note so the original document is
    retained. Dental narrative carried only as text (the loss profile) is preserved
    in the DocumentReference.
    """
    root = parse_cda(cda_xml)

    patient = patient_of(root)
    patient_url = patient["_fullUrl"]

    entries: list[dict] = [_entry("POST", "Patient", patient)]
    outcome_urls: list[str] = []

    for section in root.findall(".//v3:component/v3:structuredBody/"
                                "v3:component/v3:section", NS):
        code_el = section.find("v3:code", NS)
        loinc = code_el.get("code") if code_el is not None else None
        narrative = _narrative(section.find("v3:text", NS))

        if loinc == "51847-2":          # Assessment and Plan
            ci = _build_clinical_impression(narrative, patient_url)
            entries.append(_entry("POST", "ClinicalImpression", ci))
            outcome_urls.append(ci["_fullUrl"])
            cp = _build_care_plan(narrative, patient_url)
            if cp:
                entries.append(_entry("POST", "CarePlan", cp))
                outcome_urls.append(cp["_fullUrl"])
        elif loinc == "47519-4":        # Procedures (structured, if present)
            for proc in section.findall(".//v3:procedure", NS):
                p = _build_procedure(proc, patient_url)
                if p:
                    entries.append(_entry("POST", "Procedure", p))
                    outcome_urls.append(p["_fullUrl"])
        elif loinc == "30954-2":        # Results (structured, if present)
            for obs in section.findall(".//v3:observation", NS):
                o = _build_result_observation(obs, patient_url)
                if o:
                    entries.append(_entry("POST", "Observation", o))
                    outcome_urls.append(o["_fullUrl"])

    docref = _build_document_reference(cda_xml, patient_url, referral_id,
                                       interim=interim)
    entries.append(_entry("POST", "DocumentReference", docref))
    outcome_urls.append(docref["_fullUrl"])

    prov = _build_provenance(outcome_urls)
    entries.append(_entry("POST", "Provenance", prov))

    return {"resourceType": "Bundle", "type": "transaction", "entry": entries}


# --------------------------------------------------------------------------- #
# Resource builders
# --------------------------------------------------------------------------- #
def patient_of(root) -> dict:
    """The patient that a document names. A birth date that can not be read is left out."""
    patient = _build_patient(root.find(".//v3:recordTarget/v3:patientRole", NS))
    patient.pop("birthDate", None)
    day = read_date(birth_as_sent(root), partial=True, birth=True)
    return patient | ({"birthDate": day.iso} if day else {})


def birth_as_sent(root) -> str:
    el = root.find(".//v3:recordTarget/v3:patientRole/v3:patient/v3:birthTime", NS)
    return (el.get("value") or "").strip() if el is not None else ""


def _build_patient(role, *, demographics: bool = True) -> dict:
    """The patient (patientRole). `demographics=False` reads contact details only, which
    every person and organization in a C-CDA writes the same way."""
    res = {"resourceType": "Patient", "_fullUrl": _urn(),
           "meta": {"profile": [
               "http://hl7.org/fhir/us/core/StructureDefinition/us-core-patient"]}}
    if role is None:
        return res
    phones = []
    for tel in role.findall("v3:telecom", NS):
        kind, _, value = (tel.get("value") or "").rpartition(":")
        system = {"tel": "phone", "": "phone", "fax": "fax", "mailto": "email"}.get(kind.lower())
        if value and system:
            phones.append({"system": system, "value": value} | (
                {"use": "home"} if (tel.get("use") or "").startswith("H") else
                {"use": "work"} if tel.get("use") == "WP" else
                {"use": "mobile"} if tel.get("use") == "MC" else {}))
    if phones:
        res["telecom"] = phones
    addr = role.find("v3:addr", NS)
    if addr is not None:
        a = {}
        lines = [t for t in (_text(x) for x in addr.findall("v3:streetAddressLine", NS)) if t]
        if lines:
            a["line"] = lines
        for tag in ("city", "state", "postalCode", "country"):
            if _text(addr.find(f"v3:{tag}", NS)):
                a[tag] = _text(addr.find(f"v3:{tag}", NS))
        if a:
            res["address"] = [a]
    if not demographics:
        return res
    # Social security numbers are not needed to treat a referral: they stay in the document.
    ids = [i for i in role.findall("v3:id", NS)
           if i.get("extension") and i.get("root") and i.get("root") != SSN_OID and not i.get("nullFlavor")]
    if ids:
        res["identifier"] = [{"system": oid_system(i.get("root")), "value": i.get("extension")}
                             for i in ids]
    name = role.find("v3:patient/v3:name", NS)
    if name is not None:
        parts = {t: [_text(x) for x in name.findall(f"v3:{t}", NS) if _text(x)] for t in ("given", "prefix", "suffix")}
        family = _text(name.find("v3:family", NS))
        human = ({"family": family} if family else {}) | {k: v for k, v in parts.items() if v}
        if not human and _text(name):
            human = {"text": re.sub(r"\s+", " ", _text(name))}
        if human:
            res["name"] = [human]
    gender = role.find("v3:patient/v3:administrativeGenderCode", NS)
    if gender is not None and gender.get("code"):
        res["gender"] = {"M": "male", "F": "female"}.get(gender.get("code"), "unknown")
    birth = role.find("v3:patient/v3:birthTime", NS)
    v = (birth.get("value") or "") if birth is not None else ""
    if re.match(r"\d{4}-\d\d-\d\d", v):               # not C-CDA's form, and clear all the same
        v = v[:10].replace("-", "")
    if v:
        res["birthDate"] = "-".join(x for x in (v[:4], v[4:6], v[6:8]) if x)
    languages = [{"language": {"coding": [{"system": "urn:ietf:bcp:47", "code": c.get("code")}]}}
                 for c in role.findall("v3:patient/v3:languageCommunication/v3:languageCode", NS)
                 if c.get("code")]
    if languages:
        res["communication"] = languages
    return res


def _build_provenance(target_urls: list[str]) -> dict:
    return {"resourceType": "Provenance", "_fullUrl": _urn(),
            "target": [{"reference": u} for u in target_urls],
            "recorded": "1970-01-01T00:00:00Z",  # set at runtime in engine
            "activity": {"coding": [{
                "system":
                "http://terminology.hl7.org/CodeSystem/v3-DataOperation",
                "code": "CREATE"}]},
            "agent": [{"who": {"display": config.settings.adapter_id},
                       "type": {"coding": [{
                           "system": "http://terminology.hl7.org/CodeSystem/"
                           "provenance-participant-type",
                           "code": "assembler"}]}}]}


# --------------------------------------------------------------------------- #
# Consultation-note (reply) builders
# --------------------------------------------------------------------------- #
def _build_clinical_impression(narrative: str, patient_url: str) -> dict:
    summary = _assessment_text(narrative) or narrative or "Referral outcome."
    return {"resourceType": "ClinicalImpression", "_fullUrl": _urn(),
            "status": "completed", "subject": {"reference": patient_url},
            "summary": summary[:1000]}


def _build_care_plan(narrative: str, patient_url: str) -> dict | None:
    plan = _plan_text(narrative)
    if not plan:
        return None
    return {"resourceType": "CarePlan", "_fullUrl": _urn(),
            "status": "active", "intent": "plan",
            "subject": {"reference": patient_url}, "description": plan[:1000]}


def _build_procedure(proc, patient_url: str) -> dict | None:
    code = _coding(proc.find("v3:code", NS))
    if not code:
        return None
    return {"resourceType": "Procedure", "_fullUrl": _urn(),
            "status": "completed", "code": code,
            "subject": {"reference": patient_url}}


def _build_result_observation(obs, patient_url: str) -> dict | None:
    code = _coding(obs.find("v3:code", NS))
    if not code:
        return None
    res = {"resourceType": "Observation", "_fullUrl": _urn(),
           "status": "final", "code": code, "subject": {"reference": patient_url}}
    val = obs.find("v3:value", NS)
    if val is not None:
        if val.get("value"):
            res["valueQuantity"] = {"value": _num(val.get("value")),
                                    "unit": val.get("unit", "")}
        elif _text(val):
            res["valueString"] = _text(val)
    return res


def _build_document_reference(cda_xml: str | bytes, patient_url: str, referral_id: str,
                              *, interim: bool) -> dict:
    code = config.DOC_CONSULTATION_NOTE
    raw = cda_xml.encode("utf-8") if isinstance(cda_xml, str) else cda_xml
    data = base64.b64encode(raw).decode("ascii")
    return {"resourceType": "DocumentReference", "_fullUrl": _urn(),
            "identifier": [{"system": config.SYS_REFERRAL_ID, "value": referral_id}],
            "status": "current",
            "type": {"coding": [{"system": config.SYS_LOINC, "code": code,
                                 "display": "Consult note"}], "text": "Consultation Note"},
            "subject": {"reference": patient_url},
            "description": ("Interim consultation note" if interim
                            else "Referral outcome consultation note"),
            "content": [{"attachment": {"contentType": "application/xml",
                                        "data": data}}]}


def _assessment_text(narrative: str) -> str:
    # Our outbound note prefixes assessment lines with "Assessment:"; keep the gist.
    for line in narrative.replace(".", ".\n").splitlines():
        if "assessment" in line.lower():
            return line.strip()
    return narrative.strip()


def _plan_text(narrative: str) -> str:
    for line in narrative.replace(".", ".\n").splitlines():
        if line.lower().strip().startswith("plan"):
            return line.split(":", 1)[-1].strip()
    return ""


def _num(value: str):
    try:
        return float(value) if "." in value else int(value)
    except (TypeError, ValueError):
        return value
