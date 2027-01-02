"""C-CDA -> FHIR: what the two directions share, and the Consultation Note.

The referral request itself is read in request_to_fhir.py; the Consultation Note that answers
it (interim result, outcome) here. Dental content degrades on the way out, not in: see
fhir_to_ccda.py.
"""
from __future__ import annotations

import base64
import re
import uuid
from datetime import date, datetime
import xml.parsers.expat as expat
import xml.etree.ElementTree as ET

from . import config
from .hl7_maps import table
from .hl7v2 import read_date, to_iso
from .attachments import EmbeddedMedia

NS = {"v3": "urn:hl7-org:v3"}
XSI = "{http://www.w3.org/2001/XMLSchema-instance}"
SSN_OID = "2.16.840.1.113883.4.1"
SEX = table("CF-AdministrativeGender")
PHONE, PHONE_USE, ADDRESS_USE, NAME_USE = (table(f"CF-{t}") for t in ("TelecomType", "TelecomUse", "AddressUse", "NameUse"))
PROCEDURE_STATUS, RESULT_STATUS = table("CF-ProcedureStatus"), table("CF-ResultStatus")
# It happened, or it is over, and the sender does not say when.
UNKNOWN_TIME = {"extension": [{"url": "http://hl7.org/fhir/StructureDefinition/data-absent-reason", "valueCode": "unknown"}]}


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
    """Without the keys that start with "_": working data of the bridge, not FHIR. (FHIR's own, such as `_abatementDateTime`, hold an extension.)"""
    if isinstance(value, dict):
        return {k: _public(v) for k, v in value.items() if not k.startswith("_") or isinstance(v, dict) and "extension" in v}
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
                                interim: bool = False, loss_notes: list[str] | None = None) -> dict:
    """Parse a 360X Consultation Note C-CDA (PCC-57 outcome or PCC-59 interim) into a
    FHIR transaction Bundle of outcome resources.

    This is the mirror of fhir_to_ccda.build_consultation_note: the receiving side
    of the loop. It decomposes the note into Patient, a ClinicalImpression
    (assessment), any structured Procedure/Observation entries, a CarePlan (plan),
    and a DocumentReference wrapping the whole note so the original document is
    retained. Dental narrative carried only as text (the loss profile) is preserved
    in the DocumentReference. What of a coded entry could not be carried goes to `loss_notes`.
    """
    from .request_to_fhir import _Narrative         # the reader of both kinds of note
    loss = loss_notes if loss_notes is not None else []
    root = parse_cda(cda_xml)
    keep_confidential([root], loss)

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
                p = _build_procedure(proc, patient_url, _Narrative(section), loss)
                if p:
                    entries.append(_entry("POST", "Procedure", p))
                    outcome_urls.append(p["_fullUrl"])
        elif loinc == "30954-2":        # Results (structured, if present)
            for obs in section.findall(".//v3:observation", NS):
                o = _build_result_observation(obs, patient_url, _Narrative(section), loss)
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


def identifiers(el) -> list[dict]:
    """CDA id -> FHIR identifier. An id that is only a root is itself the number."""
    return [{"system": oid_system(i.get("root")), "value": i.get("extension")} if i.get("extension") else
            {"system": "urn:ietf:rfc:3986", "value": oid_system(i.get("root"))}
            for i in el.findall("v3:id", NS) if i.get("root") and not i.get("nullFlavor")]


def is_confidential(el) -> bool:
    """An address that the patient wants kept private. HL7's table has no place in FHIR for that mark, and without it the address must not travel."""
    return "CONF" in re.split(r"[\s,;]+", (el.get("use") or "").upper())


SHORT = {"n": "north", "s": "south", "e": "east", "w": "west", "ne": "northeast", "nw": "northwest", "se": "southeast", "sw": "southwest"}
LAST_WORDS = set("rd road st street ave av avenue blvd boulevard dr drive ln lane ct court pl place way ter terrace cir circle pkwy parkway hwy highway".split())

INSIDE = {"apt", "apartment", "unit", "suite", "ste", "fl", "floor", "room", "rm", "bldg"}


def _streets(addr) -> set[str]:
    """The streets of an address, in one spelling: "5 N. Shelter Rd" and "05 North Shelter Road" are one. Not "Apt 4"."""
    of = lambda *tags: [_text(x) for x in addr.iter() if x.tag.split("}")[-1] in tags]
    found = set()
    for line in (*of("streetAddressLine"), " ".join(of("houseNumber", "houseNumberNumeric", "direction", "streetName", "streetNameBase", "streetNameType")), addr.text or ""):
        words = [SHORT.get(w, w).lstrip("0") or "0" for w in re.findall(r"\w+", line.replace(".", "").casefold())]
        inside = next((n for n, w in enumerate(words) if n > 1 and w in INSIDE), len(words))       # "5 Shelter Rd Apt 4"
        words = words[:inside]
        if len(words) > 2 and words[-1] in LAST_WORDS:
            words.pop()
        if words and words[0] not in INSIDE:
            found.add(" ".join(words))
    return found


def _number(tel) -> str:
    """A phone by its last ten digits, without an extension. Anything else, such as an email, as it is."""
    said = re.split(r"[;?]|(?<=\d)\s*(?:ext\.?|x)\s*(?=\d+$)", (tel.get("value") or "").casefold())[0]
    digits = re.sub(r"\D", "", said)
    return digits[-10:] if len(digits) >= 7 and "@" not in said else said.rpartition(":")[2].strip()


def keep_confidential(roots: list, loss: list[str]) -> set[str]:
    """Before anything is read: what one document marks as confidential for the patient is so in all of them, with or without the mark.
    A document without the mark may just not know. So its addresses of the patient count only if the one with the mark has them too, unmarked.
    Gives back what the patient has marked: "addr", "telecom"."""
    hers = {root: [x for role in root.findall(".//v3:recordTarget/v3:patientRole", NS) for x in role] for root in roots}
    everywhere = lambda tag: [x for root in roots for x in root.iter("{urn:hl7-org:v3}" + tag)]
    kinds = set()
    for kind, read in (("addr", _streets), ("telecom", lambda x: {_number(x)} - {""})):
        mine = {root: [x for x in hers[root] if x.tag == "{urn:hl7-org:v3}" + kind] for root in roots}
        marking = [root for root in roots if any(map(is_confidential, mine[root]))]
        if not marking:
            continue
        kinds.add(kind)
        hidden = {k for root in marking for x in mine[root] if is_confidential(x) for k in read(x)}
        known = {k for root in marking for x in mine[root] if not is_confidential(x) for k in read(x)} - hidden
        doubtful = [x for root in roots if root not in marking for x in mine[root] if not read(x) & known]
        for x in (*doubtful, *(y for y in everywhere(kind) if read(y) & hidden)):
            if not is_confidential(x):
                x.set("use", f"{x.get('use') or ''} CONF".strip())
    if kinds:
        loss.append("An address or a phone of the patient is marked as confidential. It is not carried in the patient's data, and neither is one that could be the same. "
                    "It still stands in the original document: take care who sees that.")
    patients = {x for found in hers.values() for x in found}
    if any(is_confidential(x) and x not in patients for tag in ("addr", "telecom") for x in everywhere(tag)):
        loss.append("An address or a phone of another person or of an organization is marked as confidential, or is the patient's confidential one. It is not carried.")
    return kinds


def _use(el, uses: dict[str, str]) -> dict:
    """`use` can hold several codes: the first one that HL7's table knows. But one that is no longer good (BAD) is never shown as good."""
    said = (el.get("use") or "").split()
    found = next((uses[u] for u in sorted(said, key=lambda u: u != "BAD") if u in uses), None)
    return {"use": found} if found else {}


def _named_period(time) -> dict:
    """From when to when a name or an address is used."""
    return {"period": _period(time)} if _period(time) else {}


def _phone(tel) -> dict | None:
    said = (tel.get("value") or "").strip()
    scheme, colon, value = said.partition(":")
    system = PHONE.get(scheme.lower()) if colon else "email" if "@" in said else "url" if said.lower().startswith("www.") else "phone"     # L-3
    if system == "phone" and "PG" in (tel.get("use") or "").split():
        system = "pager"
    value = said if system == "url" or not colon else value
    return {"system": system, "value": value} | _use(tel, PHONE_USE) if system and value else None


def _address(addr) -> dict | None:
    found = {}
    lines = [t for t in (_text(x) for x in addr.findall("v3:streetAddressLine", NS)) if t]
    if lines:
        found["line"] = lines
    for tag in ("city", "state", "postalCode", "country"):
        if _text(addr.find(f"v3:{tag}", NS)):
            found[tag] = _text(addr.find(f"v3:{tag}", NS))
    return _use(addr, ADDRESS_USE) | found | _named_period(addr.find("v3:useablePeriod", NS)) if found else None


def _human(name) -> dict | None:
    parts = {t: [_text(x) for x in name.findall(f"v3:{t}", NS) if _text(x)] for t in ("given", "prefix", "suffix")}
    family = _text(name.find("v3:family", NS))
    human = ({"family": family} if family else {}) | {k: v for k, v in parts.items() if v}
    if not human and _text(name):
        human = {"text": re.sub(r"\s+", " ", _text(name))}
    use = _use(name, NAME_USE)
    if "P" in (name.get("use") or "").split() and use == {"use": "nickname"} and not any(
            "CL" in (x.get("qualifier") or "").split() for x in name):
        use = {"use": "anonymous"}          # HL7: a pseudonym is a nickname only if a part of it is what the person is called (CL)
    return use | human | _named_period(name.find("v3:validTime", NS)) if human else None


def _build_patient(role, *, demographics: bool = True) -> dict:
    """The patient (patientRole). `demographics=False` reads contact details only, which
    every person and organization in a C-CDA writes the same way."""
    res = {"resourceType": "Patient", "_fullUrl": _urn(),
           "meta": {"profile": [
               "http://hl7.org/fhir/us/core/StructureDefinition/us-core-patient"]}}
    if role is None:
        return res
    for key, tag, read in (("telecom", "telecom", _phone), ("address", "addr", _address)):
        found = [x for x in map(read, [e for e in role.findall(f"v3:{tag}", NS) if not is_confidential(e)]) if x]
        if found:
            res[key] = found
    if not demographics:
        return res
    # Social security numbers are not needed to treat a referral: they stay in the document.
    ids = [i for i in role.findall("v3:id", NS)
           if i.get("extension") and i.get("root") and i.get("root") != SSN_OID and not i.get("nullFlavor")]
    if ids:
        res["identifier"] = [{"system": oid_system(i.get("root")), "value": i.get("extension")}
                             for i in ids]
    people = [x for x in map(_human, role.findall("v3:patient/v3:name", NS)) if x]
    if people:
        res["name"] = people
    gender = role.find("v3:patient/v3:administrativeGenderCode", NS)
    if gender is not None and gender.get("code"):
        res["gender"] = SEX.get(gender.get("code"), "unknown")          # HL7: anything else is unknown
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


def _stamp(value: str) -> str | None:
    """A time with a zone as ISO-8601, or None: FHIR takes no time of day without a zone."""
    iso = to_iso(value) or ""
    m = re.search(r"T(\d\d):(\d\d):(\d\d)(?:Z|[+-](\d\d):(\d\d))$", iso)
    if not m or not _real(iso[:10]):
        return None
    hour, minute, second, zone, zone_minute = (int(x or 0) for x in m.groups())
    return iso if hour < 24 and minute < 60 and second < 60 and zone * 60 + zone_minute <= 14 * 60 and zone_minute < 60 else None


def _date(el) -> str | None:
    """A date as precise as it was sent: 2025, 2025-12 or 2025-12-01."""
    digits = re.match(r"\d{4}(\d\d(\d\d)?)?", (el.get("value") or "") if el is not None else "")
    d = digits.group() if digits else ""
    when = "-".join(x for x in (d[:4], d[4:6], d[6:8]) if x)
    return when if _real(when) else None


def _real(when: str) -> bool:
    """A date that exists, as precise as it was sent."""
    m = re.match(r"(\d{4})(?:-(\d\d))?(?:-(\d\d))?(?:T|$)", when or "")
    try:
        return bool(m and date(int(m[1]), int(m[2] or 1), int(m[3] or 1)))
    except ValueError:
        return False


def _moment(el) -> str | None:
    """A CDA time as precise as it was sent. FHIR wants a zone beside an hour: without one, only the day is carried."""
    said = (el.get("value") or "").strip() if el is not None else ""
    if re.match(r"\d{4}-\d\d(-\d\d)?", said):            # not C-CDA's form, and clear all the same
        said = re.match(r"[\d-]{7,10}", said)[0].replace("-", "")
    return _stamp(said) or _date({"value": said}) if said else None


def _period(time) -> dict:
    """low and high of a time. FHIR refuses an end before its start: then neither is carried."""
    ends = {k: _moment(time.find(f"v3:{t}", NS)) for k, t in (("start", "low"), ("end", "high"))} if time is not None else {}
    ends = {k: v for k, v in ends.items() if v}
    if len(ends) < 2:
        return ends
    start, end = ends["start"], ends["end"]
    if "T" in start and "T" in end:
        whole = lambda x: datetime.fromisoformat(x.replace("Z", "+00:00"))
        return ends if whole(start) <= whole(end) else {}
    same = min(len(start), len(end), 10)            # as far as both go
    if start[:same] == end[:same] and len(start) != len(end):       # FHIR can not tell which is first: as exact as the shorter one
        return {k: v[:same] for k, v in ends.items()}
    return ends if start[:same] <= end[:same] else {}


def _when(el, name: str) -> dict:
    """CDA effectiveTime -> FHIR `performed[x]` or `effective[x]`."""
    time = el.find("v3:effectiveTime", NS)
    if time is None:
        return {}
    if _moment(time):
        return {f"{name}DateTime": _moment(time)}
    period = _period(time)
    if name == "effective" and len(period) == 2 and period["start"] == period["end"]:
        return {"effectiveDateTime": period["start"]}
    return {f"{name}Period": period} if period else {}


def _happened(el, words, loss: list[str]) -> tuple[dict, str] | None:
    """The code and the status of a procedure or a result. None for one that is planned, or that the sender withdrew: the document has it."""
    from .request_to_fhir import _concept
    code = _concept(el.find("v3:code", NS), words)
    state = el.find("v3:statusCode", NS)
    state = state.get("code") or "" if state is not None else ""
    if not code:
        loss.append("The note has a procedure or a result without a code or a name. Read it in the note.")
        return None
    if state == "nullified":
        loss.append(f"{code['text']}: the sender marked this record as a mistake (nullified). Not carried.")
        return None
    if el.get("moodCode", "EVN") != "EVN":
        loss.append(f"{code['text']}: planned, not done. It is not carried as done: read the note.")
        return None
    return code, state


def _coded(el, words) -> dict | None:
    from .request_to_fhir import _concept
    found = _concept(el, words)
    if found or el is None:
        return {k: v for k, v in found.items() if k != "_names"} if found else None
    code = next((c.get("code") for c in (el, *el.findall("v3:translation", NS)) if c.get("code")), "")
    return {"text": code} if code else None         # a code of nobody knows which system


def _build_procedure(proc, patient_url: str, words=None, loss: list[str] | None = None) -> dict | None:
    """HL7, C-CDA on FHIR, page CF-procedures."""
    from .request_to_fhir import _mark
    found = _happened(proc, words, [] if loss is None else loss)
    if not found:
        return None
    code, state = found
    res = {"resourceType": "Procedure", "_fullUrl": _urn(),
           "status": "not-done" if (proc.get("negationInd") or "").strip() in ("true", "1") else PROCEDURE_STATUS.get(state, "unknown"),
           "code": code, "subject": {"reference": patient_url}}
    sites = [x for x in (_coded(s, words) for s in proc.findall("v3:targetSiteCode", NS)) if x]
    if loss is not None:
        _wrong_time(proc, code, loss)
    return _mark(res | ({"identifier": identifiers(proc)} if identifiers(proc) else {}) | ({"bodySite": sites} if sites else {}) | (
        _when(proc, "performed") or {"_performedDateTime": UNKNOWN_TIME}), code)


def _wrong_time(el, code: dict, loss: list[str]) -> None:
    time = el.find("v3:effectiveTime", NS)
    if time is not None and not _when(el, "performed") and any(x.get("value") for x in time.iter()):
        loss.append(f"{code['text']}: its time could not be read, or ends before it starts. Read it in the note.")


def _build_result_observation(obs, patient_url: str, words=None, loss: list[str] | None = None) -> dict | None:
    """HL7, C-CDA on FHIR, page CF-results."""
    from .request_to_fhir import _mark
    loss = [] if loss is None else loss
    found = _happened(obs, words, loss)
    if not found:
        return None
    code, state = found
    if (obs.get("negationInd") or "").strip() in ("true", "1"):
        loss.append(f"{code['text']}: the sender denies this result. Not carried: read the note.")
        return None
    res = {"resourceType": "Observation", "_fullUrl": _urn(),
           "status": RESULT_STATUS.get(state, "unknown"), "code": code, "subject": {"reference": patient_url}}
    told = obs.find("v3:value", NS)
    value = _value(told, words)
    if told is not None and not value:
        loss.append(f"{code['text']}: the value of this result could not be read. Read it in the note.")
    if "valueRange" in value and any(x.get("inclusive") == "false" for x in told):
        loss.append(f"{code['text']}: an end of this range is itself not part of it. FHIR's range can not say that.")
    _wrong_time(obs, code, loss)
    res |= ({"identifier": identifiers(obs)} if identifiers(obs) else {}) | _when(obs, "effective") | value
    meaning = [x for x in (_coded(i, words) for i in obs.findall("v3:interpretationCode", NS)) if x]
    for key, tag in (("method", "methodCode"), ("bodySite", "targetSiteCode")):
        said = _coded(obs.find(f"v3:{tag}", NS), words)
        res |= {key: said} if said else {}
    return _mark(res | ({"interpretation": meaning} if meaning else {}), code)


def _value(el, words=None) -> dict:
    """The value of a result, by its type. What the bridge can not read as that type stays the sender's words."""
    if el is None:
        return {}
    kind = (el.get(f"{XSI}type") or "").rsplit(":", 1)[-1]
    if not el.get("nullFlavor"):
        low, high = (el.find(f"v3:{t}", NS) for t in ("low", "high"))
        if kind.startswith("IVL_TS"):
            return {"valuePeriod": _period(el)} if _period(el) else {}
        if any(x is not None and x.get("value") and not _quantity(x) for x in (low, high)):
            return {"valueString": "; ".join(f"{k} {x.get('value')} {x.get('unit') or ''}".strip()
                                             for k, x in (("low", low), ("high", high)) if x is not None and x.get("value"))}
        least, most = _quantity(low), _quantity(high)
        if least and most and least["value"]:
            return {"valueRange": {"low": least, "high": most}}
        if least or most:                           # HL7: with one end, or from 0 up, it is a quantity with "less than" or "more than"
            end, sign, mark = (high, "<", most) if most else (low, ">", least)
            return {"valueQuantity": mark | {"comparator": sign + ("" if end.get("inclusive") == "false" else "=")}}
        above, below = (_quantity(el.find(f"v3:{t}", NS)) for t in ("numerator", "denominator"))
        if above and below:
            return {"valueRatio": {"numerator": above, "denominator": below}}
        if kind == "TS" and _moment(el):
            return {"valueDateTime": _moment(el)}
        if kind == "INT" and re.fullmatch(r"[+-]?\d{1,9}", el.get("value") or ""):
            return {"valueInteger": int(el.get("value"))}
        if kind != "TS" and _quantity(el):
            return {"valueQuantity": _quantity(el)}
    other = el.find("v3:translation[@value]", NS) if kind == "PQ" else None     # HL7: a unit that UCUM does not have
    if other is not None and re.fullmatch(r"[+-]?\d+(\.\d+)?", other.get("value").strip()):
        unit = re.sub(r"\s+", " ", _text(other)).strip() or other.get("displayName") or other.get("code") or ""
        if not re.search(r"\d", unit):
            return {"valueQuantity": {"value": _num(other.get("value").strip())} | ({"unit": unit} if unit else {})}
    if kind not in ("PQ", "INT", "REAL") and _coded(el, words) and (el.get("code") or el.find("v3:translation[@code]", NS) is not None):
        return {"valueCodeableConcept": _coded(el, words)}
    if kind == "ED" and el.get("representation") == "B64":
        return {}                                   # a file: the document has it
    said = (words.of(el) if words is not None else "") or re.sub(r"\s+", " ", _text(el)) or " ".join(
        x for x in (el.get("value"), el.get("unit")) if x) or el.get("displayName") or ""
    return {"valueString": said} if said else {}


def _quantity(el) -> dict | None:
    """A number with its unit, which C-CDA takes from UCUM. What is no number stays the sender's words."""
    if el is None or el.get("nullFlavor") or not re.fullmatch(r"[+-]?(\d+(\.\d+)?|\.\d+)", (el.get("value") or "").strip()):
        return None
    unit = el.get("unit") or ""
    return {"value": _num(el.get("value").strip())} | ({"unit": unit, "system": "http://unitsofmeasure.org", "code": unit} if unit and unit != "1" else {})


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
