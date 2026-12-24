"""A 360X referral request (PCC-55) -> one FHIR transaction Bundle for the ODE guide.

Reads the HL7 v2 order together with the documents that came with it, in any of the forms a
practice really sends:

  a C-CDA with coded entries      -> coded resources, each with the sender's own words
  a C-CDA with text sections      -> the same resources as text, marked as not coded
  a C-CDA around a PDF or a text  -> accepted, and recorded as not standard 360X
  a plain letter or a PDF         -> the same

Three rules hold for all of them. The original document is always attached, unchanged. A code
is written only when the sender sent it (one exception: HL7's own C-CDA to FHIR map for "no known
allergies"). Whatever the bridge could not carry in a structured field is listed, in the
result and on the Task. Mapping: spec/mapping/content.md.
"""
from __future__ import annotations

import base64
import hashlib
import re

from . import config, cow
from .attachments import InboundAttachmentHandler
from .ccda_to_fhir import (NS, _build_patient, _build_provenance, _entry, _q, _text, _urn,
                           extract_observation_media, oid_system, parse_cda)
from .hl7v2 import NPI_OID, Party, Provider, V2Message, _component, to_iso
from .xdm import XdmDocument

US_CORE = "http://hl7.org/fhir/us/core/StructureDefinition/us-core-"
TERMS = "http://terminology.hl7.org/CodeSystem/"
CDA_PRIORITY = {"R": "routine", "UR": "urgent", "A": "asap", "S": "stat", "EM": "stat"}
V2_PRIORITY = {"R": "routine", "A": "asap", "S": "stat"}
RELATIONSHIP = {"SEL": "self", "SPO": "spouse", "CHD": "child", "PAR": "parent"}
# HL7, C-CDA on FHIR, ConceptMap CF-NoKnownAllergies: a negated allergy with no substance.
NO_KNOWN_ALLERGY = {"414285001": ("429625007", "No known food allergy"),
                    "416098002": ("409137002", "No known drug allergy"),
                    "419199007": ("716186003", "No known allergy")}
NOTHING = re.compile(r"(no|none|not|nil|nkda|nka|denies|negative|unknown|n/a)\b", re.I)
NOT_CODED = "Text as the sender wrote it. The sender gave no code, and the bridge added none."


def transform_request(documents: list[XdmDocument], *, referral_id: str,
                      v2: V2Message | None = None, media_handler=None,
                      loss_notes: list[str] | None = None) -> dict:
    """The Bundle. What could not be carried is appended to `loss_notes`, and written on the Task.

    `media_handler(media, ctx)` delivers images embedded in the document (default: inline)."""
    if not documents:
        raise ValueError("PCC-55 came with no document: a referral needs a note or a letter")
    trees = [parse_cda(d.content) if "xml" in d.mime_type else None for d in documents]
    main = next((i for i, t in enumerate(trees) if t is not None), 0)
    request = _Request(referral_id, v2, trees[main], documents[main])
    for i, doc in enumerate(documents):
        request.attach(doc, trees[i], main=i == main)
    bundle = request.bundle(media_handler or InboundAttachmentHandler(config.settings))
    if loss_notes is not None:
        loss_notes.extend(request.loss)
    return bundle


class _Request:
    def __init__(self, referral_id: str, v2: V2Message | None, root, document: XdmDocument):
        self.referral_id, self.v2, self.root = referral_id, v2, root
        self.entries: list[dict] = []
        self.loss: list[str] = []           # for people: what is not in a structured field
        self.notes: list[str] = []          # ServiceRequest.note: the sender's own text
        self.reasons: list[dict] = []
        self.support: list[dict] = []
        self.conditions: list[dict] = []
        self.insurance: list[dict] = []
        self.medications: list[str] = []
        self.documents: list[str] = []
        self.service: dict | None = None
        self.priority: str | None = V2_PRIORITY.get(v2.get("TQ1", 9, 1)) if v2 else None
        self.written = (_time(root.find("v3:effectiveTime", NS)) if root is not None else None
                        ) or _stamp(v2.get("MSH", 7) if v2 else "")
        self.sr_url = _urn()                # known now, so that the rest can point to it
        self.patient = self.add(self._patient())
        self._people()
        self._coverage()
        if root is not None:
            self._sections()
        if self.medications:
            self.support.append(_ref(self.add(cow.build_medication_list(
                referral_id, self.patient, self.medications))))

    def add(self, resource: dict) -> str:
        self.entries.append(_entry("POST", resource["resourceType"], resource))
        return resource["_fullUrl"]

    # ------------------------------------------------------------------ people
    def _patient(self) -> dict:
        role = self.root.find(".//v3:recordTarget/v3:patientRole", NS) if self.root is not None else None
        patient = _build_patient(role)
        if self.v2 and "PID" in self.v2.segments:
            order = _patient_from_pid(self.v2)
            _same_patient(patient, order)
            known = {i["system"] for i in patient.get("identifier", [])}
            patient.setdefault("identifier", []).extend(
                i for i in order.pop("identifier", []) if i["system"] not in known)
            for key, value in order.items():
                patient.setdefault(key, value)
        if not patient.get("name"):
            raise ValueError("neither the order nor the document names the patient")
        if role is not None and any(role.find(f".//v3:{t}[@code]", NS) is not None
                                    for t in ("raceCode", "ethnicGroupCode")):
            self.loss.append("Race and ethnicity are in the original document only.")
        return patient

    def _people(self) -> None:
        find = lambda path: self.root.find(path, NS) if self.root is not None else None
        orderer = self.v2.orderer if self.v2 else None
        sender, receiver = (self.v2.sender, self.v2.receiver) if self.v2 else (Party(), Party())
        author = _read_person(find(".//v3:author/v3:assignedAuthor"), "assignedPerson",
                              "representedOrganization")
        # The author wrote the note; who orders the referral is in the order (ORC-12).
        same = not orderer or not author["npi"] or author["npi"] == orderer.npi
        self.author, org = self._person(author, orderer if same else None, sender)
        self.requester, self.practice = (self.author, org) if same else self._person(
            _read_person(None, "", ""), orderer, sender)
        reader = _read_person(find(".//v3:informationRecipient/v3:intendedRecipient"),
                              "informationRecipient", "receivedOrganization")
        self.performer, _ = self._person(reader, None, receiver)

    def _person(self, who: dict, xcn: Provider | None, party: Party) -> tuple[str | None, str | None]:
        """(PractitionerRole or Organization, Organization). US Core profiles are named only
        where what US Core requires was sent."""
        org = who["org"]
        if party.name and (not org["name"] or org["name"] == party.name):
            org["name"], org["oid"] = party.name, org["oid"] or party.oid
        org_url = None
        if org["name"]:
            res = {"resourceType": "Organization", "_fullUrl": _urn(),
                   "meta": {"profile": [US_CORE + "organization"]}, "active": True, "name": org["name"]}
            if org["oid"]:
                res["identifier"] = [{"system": "urn:ietf:rfc:3986", "value": oid_system(org["oid"])}]
            org_url = self.add(res | org["contact"])
        npi, name = who["npi"] or (xcn.npi if xcn else ""), who["name"]
        if not name and xcn and xcn.family:
            name = {"family": xcn.family} | ({"given": [xcn.given]} if xcn.given else {})
            name |= {"prefix": [xcn.prefix]} if xcn.prefix else {}
        if not npi and not name:
            return org_url, org_url
        person = {"resourceType": "Practitioner", "_fullUrl": _urn()}
        if npi and name.get("family"):
            person["meta"] = {"profile": [US_CORE + "practitioner"]}
        if npi:
            person["identifier"] = [{"system": config.SYS_NPI, "value": npi}]
        if name:
            person["name"] = [name]
        contact = who["contact"].get("telecom") or org["contact"].get("telecom")
        role = {"resourceType": "PractitionerRole", "_fullUrl": _urn(),
                "practitioner": _ref(self.add(person))}
        if org_url:
            role["organization"] = _ref(org_url)
        if who["specialty"]:
            role["specialty"] = [who["specialty"]]
        if contact:
            role["telecom"] = contact
            role["meta"] = {"profile": [US_CORE + "practitionerrole"]}
        return self.add(role), org_url

    def _writer(self, url: str) -> str:
        """US Core wants a US Core resource as a document's author, and a US Core role needs a
        phone or an address. Without one, name the person, or else the practice."""
        by_url = {e["fullUrl"]: e["resource"] for e in self.entries}
        role = by_url[url]
        for u in (url, role.get("practitioner", {}).get("reference"), role.get("organization", {}).get("reference")):
            if u and by_url[u].get("meta"):
                return u
        return url

    # --------------------------------------------------------------- insurance
    def _coverage(self) -> None:
        """From the order (IN1), where it is structured. The note's own text is a fallback."""
        for n, row in enumerate(self.v2.segments.get("IN1", []) if self.v2 else [], 1):
            get = lambda f, c=1: _part(row, f, c)
            payer_id = {}
            if get(3):
                authority = get(3, 4).split("&")
                payer_id = {"value": get(3)}
                if len(authority) > 1 and authority[1]:
                    payer_id["system"] = oid_system(authority[1])
                if get(3, 5):
                    payer_id["type"] = {"coding": [{"system": TERMS + "v2-0203", "code": get(3, 5)}]}
            relation = get(17)
            self._add_coverage(n, payer=get(4), payer_id=payer_id, plan=get(2, 2) or get(2),
                               member=get(36) or get(49), group=get(8), start=to_iso(get(12)),
                               end=to_iso(get(13)), relationship=RELATIONSHIP.get(relation),
                               relationship_text=get(17, 2) or relation)

    def _add_coverage(self, n: int, *, payer="", payer_id=None, plan="", member="", group="", start=None,
                      end=None, relationship=None, relationship_text="") -> None:
        if not payer or not member:
            self.loss.append(f"Insurance {n} names no {'member number' if payer else 'payer'}: "
                             "not carried as a Coverage; see the original document.")
            return
        org = {"resourceType": "Organization", "_fullUrl": _urn(),
               "meta": {"profile": [US_CORE + "organization"]}, "active": True, "name": payer,
               "type": [{"coding": [{"system": TERMS + "organization-type", "code": "pay", "display": "Payer"}]}]}
        if payer_id:
            org["identifier"] = [payer_id]
        cov = {"resourceType": "Coverage", "_fullUrl": _urn(), "status": "active",
               "identifier": [{"type": {"coding": [{"system": TERMS + "v2-0203", "code": "MB"}]}, "value": member}],
               "subscriberId": member, "beneficiary": _ref(self.patient), "payor": [_ref(self.add(org))]}
        if relationship:
            cov["meta"] = {"profile": [US_CORE + "coverage"]}
            cov["relationship"] = {"coding": [{"system": TERMS + "subscriber-relationship", "code": relationship}]}
        elif relationship_text:
            cov["meta"] = {"profile": [US_CORE + "coverage"]}
            cov["relationship"] = {"text": relationship_text}
        if relationship == "self":
            cov["subscriber"] = _ref(self.patient)
        period = {k: v for k, v in (("start", start), ("end", end)) if v}
        if period:
            cov["period"] = period
        classes = [{"type": {"coding": [{"system": TERMS + "coverage-class", "code": kind}]},
                    "value": value, "name": value} for kind, value in (("group", group), ("plan", plan)) if value]
        if classes:
            cov["class"] = classes
        self.insurance.append(_ref(self.add(cov)))

    # ------------------------------------------------------------ the document
    def _sections(self) -> None:
        for section in self.root.findall(".//v3:structuredBody/v3:component/v3:section", NS):
            code = section.find("v3:code", NS)
            kind = config.SECTION_LOINC.get(code.get("code") if code is not None else None)
            title = _text(section.find("v3:title", NS)) or (code.get("displayName") if code is not None else "") or "Section"
            words = _Narrative(section)
            if kind == "problems":
                self._clinical("problems", title, words, _outer(section, "observation"), self._condition)
            elif kind == "medications":
                self._clinical("medications", title, words, _outer(section, "substanceAdministration"), self._medication)
            elif kind == "allergies":
                self._clinical("allergies", title, words, _outer(section, "observation"), self._allergy)
            elif kind == "reason_for_referral":
                self._reason(section, words)
            else:
                if kind == "plan_of_treatment":
                    self.service = _concept(section.find(".//v3:procedure/v3:code", NS), words) or self.service
                elif kind == "payers" and not self.insurance:
                    self._coverage_from_text(words.text)
                elif kind != "payers" and section.find("v3:entry", NS) is not None:
                    self.loss.append(f"Section '{title}' has structured entries; its text is carried as a "
                                     "note, and the entries are in the original document only.")
                self._note(title, words.text)

    def _note(self, title: str, text: str) -> None:
        if text:
            self.notes.append(f"{title}\n{text}")

    def _reason(self, section, words: "_Narrative") -> None:
        lines = words.text.splitlines()
        stated = [m for m in (re.match(r"priority:\s*(routine|urgent|asap|stat)\b", x.strip(), re.I) for x in lines) if m]
        coded = section.find(".//v3:priorityCode", NS)
        self.priority = (CDA_PRIORITY.get(coded.get("code")) if coded is not None else None) or (
            stated[0][1].lower() if stated else None) or self.priority
        text = "\n".join(x for x in lines if not x.strip().lower().startswith("priority:")).strip() or words.text
        if text:
            self.reasons.append({"text": text})

    def _clinical(self, what: str, title: str, words: "_Narrative", found: list, build) -> None:
        """One resource for each entry; without entries, one for each line of the text."""
        lines = [line for _, line in words.lines]
        if found:
            uncoded = [b["text"] for b in (build(e, words) for e in found) if b and not b.get("coding")]
            # Anything in the text that no entry accounts for is kept as text.
            if any(key not in words.used for key, _ in words.lines):
                self._note(title, words.text)
        else:
            # "None" or "denies ..." is not a problem or a medication. An allergy record can say it.
            said = [x for x in lines if what == "allergies" or not NOTHING.match(x)]
            uncoded = [build(None, words, line)["text"] for line in said]
            if len(said) < len(lines):
                self._note(title, words.text)
        if uncoded:
            self.loss.append(f"Not coded by the sender, carried as text: {what} ({'; '.join(uncoded)}).")

    def _condition(self, obs, words: "_Narrative", line: str = "") -> dict | None:
        code = {"text": line} if obs is None else _concept(obs.find("v3:value", NS), words, obs)
        if not code:
            return None
        status, verified, dates = "active", "confirmed", {}
        if obs is not None:
            low, high = (_date(obs.find(f"v3:effectiveTime/v3:{t}", NS)) for t in ("low", "high"))
            dates = {k: v for k, v in (("onsetDateTime", low), ("abatementDateTime", high)) if v}
            status = "resolved" if high else "active"
            verified = "refuted" if obs.get("negationInd") == "true" else "confirmed"
        res = {"resourceType": "Condition", "_fullUrl": _urn(),
               "meta": {"profile": [US_CORE + "condition-problems-health-concerns"]},
               "clinicalStatus": _code(TERMS + "condition-clinical", status),
               "verificationStatus": _code(TERMS + "condition-ver-status", verified),
               "category": [_code(TERMS + "condition-category", "problem-list-item")],
               "code": code, "subject": _ref(self.patient), **dates}
        self.conditions.append(_ref(self.add(_mark(res, code))))
        return code

    def _medication(self, sa, words: "_Narrative", line: str = "") -> dict | None:
        code = {"text": line} if sa is None else _concept(
            sa.find(".//v3:manufacturedMaterial/v3:code", NS), words, sa)
        if not code:
            return None
        if sa is not None and sa.get("negationInd") == "true":
            self.loss.append(f"The sender states that this is not taken: {code['text']}. Not listed as a medication.")
            return code
        state = sa.find("v3:statusCode", NS) if sa is not None else None
        res = {"resourceType": "MedicationRequest", "_fullUrl": _urn(),
               "meta": {"profile": [US_CORE + "medicationrequest"]},
               "status": {"completed": "completed", "aborted": "stopped", "suspended": "on-hold"}.get(
                   state.get("code") if state is not None else "", "active"),
               # What the patient takes, as listed by the sender. Not an order placed here.
               "intent": "plan", "reportedBoolean": True,
               "medicationCodeableConcept": code, "subject": _ref(self.patient)}
        dose = sa.find("v3:doseQuantity[@value]", NS) if sa is not None else None
        if dose is not None:
            quantity = {"value": float(dose.get("value"))} | ({"unit": dose.get("unit")} if dose.get("unit") else {})
            res["dosageInstruction"] = [{"text": code["text"], "doseAndRate": [{"doseQuantity": quantity}]}]
        self.medications.append(self.add(_mark(res, code)))
        return code

    def _allergy(self, obs, words: "_Narrative", line: str = "") -> dict | None:
        reactions = []
        if obs is None:
            code = {"text": line}
        else:
            kind = obs.find("v3:value", NS)
            substance = _concept(obs.find("v3:participant/v3:participantRole/v3:playingEntity/v3:code", NS), words)
            text = words.of(obs)
            if obs.get("negationInd") == "true":
                # Never the code of the allergy itself: the sender says that there is none.
                none = NO_KNOWN_ALLERGY.get(kind.get("code", "") if kind is not None else "")
                if substance and substance.get("coding") or not none:
                    named = (substance or _concept(kind, words) or {"text": "a substance"})["text"]
                    code = {"text": text or f"No allergy to {named}"}
                else:
                    code = {"coding": [{"system": config.SYS_SNOMED, "code": none[0], "display": none[1]}],
                            "text": text or none[1]}
            else:
                code = substance or _concept(kind, words, obs)
                reactions = [r for r in (_concept(o.find("v3:value", NS), words, o) for o in
                             obs.findall("v3:entryRelationship[@typeCode='MFST']/v3:observation", NS)) if r]
        if not code:
            return None
        res = {"resourceType": "AllergyIntolerance", "_fullUrl": _urn(),
               "meta": {"profile": [US_CORE + "allergyintolerance"]},
               "clinicalStatus": _code(TERMS + "allergyintolerance-clinical", "active"),
               "verificationStatus": _code(TERMS + "allergyintolerance-verification", "confirmed"),
               "code": code, "patient": _ref(self.patient)}
        if reactions:
            res["reaction"] = [{"manifestation": reactions}]
        self.support.append(_ref(self.add(_mark(res, code))))
        return code

    def _coverage_from_text(self, text: str) -> None:
        """'Payer: X', 'Member ID: Y' lines, as this bridge writes them in its own notes."""
        said = {k.strip().lower(): v.strip() for k, _, v in
                (x.partition(":") for x in text.replace(";", "\n").splitlines()) if v.strip()}
        relation = said.get("relationship", "").lower()
        if said.get("payer") or said.get("member id"):
            self._add_coverage(1, payer=said.get("payer", ""), plan=said.get("plan", ""),
                               member=said.get("member id", ""), group=said.get("group", ""),
                               relationship=relation if relation in RELATIONSHIP.values() else None,
                               relationship_text=relation)

    # ------------------------------------------------------- the original note
    def attach(self, doc: XdmDocument, tree, *, main: bool) -> None:
        """The document as it came, and beside it the file it only wraps, if it does."""
        contents, odd = [(doc.mime_type if tree is None else "application/xml", doc.data)], ""
        title = code = None
        if tree is not None:
            title, code = _text(tree.find("v3:title", NS)), _concept(tree.find("v3:code", NS), None)
            body = tree.find("v3:component/v3:nonXMLBody/v3:text", NS)
            if body is not None:
                odd = "the C-CDA holds one unstructured file instead of sections"
                inner = _unwrap(body)
                if inner:
                    contents.append(inner)
                else:
                    self.loss.append("The document only points to a file. The bridge does not fetch it.")
        elif main:
            odd = "a plain document came with the order, not a C-CDA"
        if odd:
            self.loss.append(f"Not standard 360X: {odd}. Nothing in it is structured or coded.")
        for kind, data in contents:
            if kind.startswith("text/plain"):
                self._note(title or "Letter", _decode(data).strip())
            elif kind == "application/pdf":
                self.loss.append("The PDF is attached as sent. The bridge did not read its text.")
        if not code and main:
            code = {"coding": [{"system": config.SYS_LOINC, "code": config.DOC_REFERRAL_NOTE, "display": "Referral note"}]}
        res = {"resourceType": "DocumentReference", "_fullUrl": _urn(),
               "meta": {"profile": [US_CORE + "documentreference", config.PROFILE_ODE_DOCUMENT]},
               "identifier": [{"system": config.SYS_REFERRAL_ID, "value": self.referral_id}],
               "status": "current",
               "type": code or {"coding": [{"system": TERMS + "v3-NullFlavor", "code": "UNK"}], "text": doc.id},
               "category": [_code("http://hl7.org/fhir/us/core/CodeSystem/us-core-documentreference-category", "clinical-note")],
               "subject": _ref(self.patient),
               "description": (title or "Document sent with the referral") + (f". Not standard 360X: {odd}" if odd else ""),
               "content": [{"attachment": {
                   "contentType": kind, "title": title or doc.id, "size": len(data),
                   "hash": base64.b64encode(hashlib.sha1(data).digest()).decode(),
                   "data": base64.b64encode(data).decode()}} for kind, data in contents],
               "context": {"related": [_ref(self.sr_url)]}}
        if self.written:
            res["date"] = self.written
        if self.author:
            res["author"] = [_ref(self._writer(self.author))]
        visit = tree.find("v3:componentOf/v3:encompassingEncounter/v3:effectiveTime/v3:low", NS) if tree is not None else None
        if _time(visit):
            res["context"]["period"] = {"start": _time(visit)}
        self.documents.append(self.add(res))

    # ----------------------------------------------------- the referral itself
    def bundle(self, media_handler) -> dict:
        v2 = self.v2
        order = v2.order_text if v2 else ""
        if not self.reasons and order:
            self.reasons.append({"text": order})
        service = self._service(order)
        sr = {"resourceType": "ServiceRequest", "_fullUrl": self.sr_url,
              "meta": {"profile": [config.PROFILE_ODE_MED_TO_DENTAL]},
              "identifier": self._identifiers(), "status": "active", "intent": "order",
              "category": [{"coding": [{"system": config.SYS_SNOMED, "code": "103696004",
                                        "display": "Patient referral to specialist"}]}],
              "code": service, "subject": _ref(self.patient)}
        task = {"resourceType": "Task", "_fullUrl": _urn(),
                "meta": {"profile": [config.PROFILE_ODE_REFERRAL_TASK]},
                "identifier": self._identifiers(), "status": "requested", "intent": "order",
                "businessStatus": cow.business_status_concept("referral-sent"),
                "code": {"coding": [{"system": "http://hl7.org/fhir/CodeSystem/task-code", "code": "fulfill"}]},
                "focus": _ref(self.sr_url), "for": _ref(self.patient)}
        if self.priority:
            sr["priority"] = task["priority"] = self.priority
        else:
            self.loss.append("The sender gave no priority in a structured field: none is stated. Read the note.")
        seen_by = v2.seen_by if v2 else None
        if seen_by:
            sr["occurrencePeriod"], task["restriction"] = {"end": seen_by}, {"period": {"end": seen_by}}
        if self.written:
            sr["authoredOn"] = task["authoredOn"] = self.written
        if self.requester:
            sr["requester"] = _ref(self.requester)
        if self.practice or self.requester:
            task["requester"] = _ref(self.practice or self.requester)
        if self.performer:
            sr["performer"] = [_ref(self.performer)]
        if self.reasons:
            sr["reasonCode"] = self.reasons
        if self.conditions:
            sr["reasonReference"] = self.conditions
        if self.insurance:
            sr["insurance"] = self.insurance
        sr["supportingInfo"] = [_ref(u) for u in self.documents] + self.support
        task["input"] = [{"type": {"text": "Referral document"}, "valueReference": _ref(u)} for u in self.documents]
        if self.notes:
            sr["note"] = [{"text": n} for n in self.notes]
        media = extract_observation_media(self.root) if self.root is not None else []
        if media:
            self.loss += media_handler(media, {
                "referral_id": self.referral_id, "patient_url": self.patient, "service_request_url": self.sr_url,
                "service_request": sr, "task": task, "entries": self.entries})
        self.loss.append("360X has no place for the billing rail or the inextricable linkage: neither is stated here.")
        task["note"] = [{"authorString": "360X bridge", "text": "How the bridge read this referral:\n"
                         + "\n".join(f"- {x}" for x in self.loss)}]
        self.add(sr)
        self.add(task)
        self.add(_build_provenance([sr["_fullUrl"], task["_fullUrl"]]))
        return {"resourceType": "Bundle", "type": "transaction", "entry": self.entries}

    def _service(self, order: str) -> dict:
        service = self.service
        if service and service.get("coding"):
            # The guide's medical-to-dental referral carries no CDT: the words stay, the code goes.
            kept = [c for c in service["coding"] if c["system"] != config.SYS_CDT]
            if len(kept) < len(service["coding"]):
                self.loss.append("The sender's CDT code for the service is in the original document only.")
            if service.get("_names"):
                self.loss.append("The sender's names for the service codes: " + "; ".join(service["_names"]) + ".")
            service = ({"coding": kept} if kept else {}) | {"text": service["text"]}
        text = order or (self.reasons[0]["text"] if self.reasons else "") or "Referral"
        return service or {"text": text}

    def _identifiers(self) -> list[dict]:
        ids = [{"system": config.SYS_REFERRAL_ID, "value": self.referral_id}]
        authority = self.v2.referral_authority if self.v2 else None
        if authority and re.fullmatch(r"[0-2](\.\d+)+", authority):
            ids.append({"system": oid_system(authority), "value": self.referral_id})
        return ids


# --------------------------------------------------------------------------- #
# Small readers
# --------------------------------------------------------------------------- #
class _Narrative:
    """The text of one section, as lines: a list item, a table row or a paragraph each."""

    def __init__(self, section):
        self.lines: list[tuple[str, str]] = []      # (key, text)
        self.used: set[str] = set()                  # keys that an entry points to
        self._ids: dict[str, tuple[str, str]] = {}  # ID -> (text, key of its line)
        root = section.find("v3:text", NS)
        if root is not None:
            self._walk(root)
        self.text = "\n".join(line for _, line in self.lines)

    def _line(self, el, text: str) -> None:
        key = str(len(self.lines))
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            self.lines.append((key, text))
        for child in el.iter() if el is not None else ():
            if child.get("ID"):
                self._ids[child.get("ID")] = (re.sub(r"\s+", " ", _text(child)), key)

    def _walk(self, el) -> None:
        tag = el.tag.split("}")[-1]
        if tag == "tr":
            cells = [re.sub(r"\s+", " ", _text(c)) for c in el]
            self._line(el, " | ".join(c for c in cells if c))
        elif tag in ("paragraph", "caption") or tag == "item" and not any(
                el.find(f".//v3:{t}", NS) is not None for t in ("item", "tr")):
            self._line(el, _text(el))
        else:
            loose = [el.text or ""]
            for child in el:
                name = child.tag.split("}")[-1]
                if name in ("list", "item", "table", "thead", "tbody", "tfoot", "tr", "paragraph", "caption", "br"):
                    self._flush(loose)
                    self._walk(child)
                else:
                    loose.append("".join(child.itertext()))
                    if child.get("ID"):
                        self._ids[child.get("ID")] = (re.sub(r"\s+", " ", _text(child)), str(len(self.lines)))
                loose.append(child.tail or "")
            self._flush(loose)

    def _flush(self, loose: list[str]) -> None:
        for part in re.split(r"\n\s*\n", "".join(loose)) if "".join(loose).strip() else ():
            if part.strip():
                self.lines.append((str(len(self.lines)), re.sub(r"\s+", " ", part).strip()))
        loose.clear()

    def of(self, el) -> str:
        """The words an entry points to: <text> or <originalText>, by reference or inline."""
        for holder in (el.find("v3:text", NS), el.find("v3:originalText", NS)):
            if holder is None:
                continue
            ref = holder.find("v3:reference", NS)
            if ref is not None and (ref.get("value") or "").lstrip("#") in self._ids:
                text, key = self._ids[ref.get("value").lstrip("#")]
                self.used.add(key)
                if text:
                    return text
            if _text(holder):
                return re.sub(r"\s+", " ", _text(holder))
        return ""


def _outer(section, tag: str) -> list:
    """The entries of this kind, without those nested inside another of them."""
    out: list = []

    def walk(el):
        for child in el:
            if child.tag == _q(tag):
                out.append(child)
            else:
                walk(child)
    for entry in section.findall("v3:entry", NS):
        walk(entry)
    return out


def _concept(el, words: _Narrative | None, entry=None) -> dict | None:
    """The codes the sender gave, in every system it gave them, with the sender's words.

    The sender's name for a code goes in `text`, never in `coding.display`: that element holds the
    code system's own name, and the bridge has no terminology to check it against. A name that
    the text does not already say is kept under `_names`, for a note (see `_mark`).
    """
    if el is None:
        return None
    codings, names = [], []
    for c in (el, *el.findall("v3:translation", NS)):
        if c.get("code") and c.get("codeSystem"):
            codings.append({"system": oid_system(c.get("codeSystem")), "code": c.get("code")})
            if c.get("displayName"):
                names.append((c.get("code"), c.get("displayName")))
    text = ""
    if words is not None:
        text = words.of(el) or (words.of(entry) if entry is not None else "")
        if entry is not None:
            words.of(entry)
    text = text or el.get("displayName") or (names[0][1] if names else "")
    if not text and not codings:
        return None
    names = [f"{code}: {name}" for code, name in names if name.lower() not in text.lower()]
    return ({"coding": codings} if codings else {}) | {"text": text or codings[0]["code"]} \
        | ({"_names": names} if names else {})


def _mark(resource: dict, code: dict) -> dict:
    if not code.get("coding"):
        return resource | {"note": [{"text": NOT_CODED}]}
    names = code.pop("_names", None)
    return resource | {"note": [{"text": "The sender's names for these codes: " + "; ".join(names) + "."}]} if names else resource


def _read_person(el, person: str, organization: str) -> dict:
    out = {"npi": "", "name": {}, "specialty": None, "contact": {},
           "org": {"name": "", "oid": "", "contact": {}}}
    if el is None:
        return out
    for i in el.findall("v3:id", NS):
        if i.get("root") == NPI_OID and i.get("extension"):
            out["npi"] = i.get("extension")
    name = el.find(f"v3:{person}/v3:name", NS)
    if name is not None:
        parts = {t: [_text(x) for x in name.findall(f"v3:{t}", NS) if _text(x)]
                 for t in ("given", "prefix", "suffix")}
        family = _text(name.find("v3:family", NS))
        out["name"] = ({"family": family} if family else {"text": re.sub(r"\s+", " ", _text(name))}
                       ) | {k: v for k, v in parts.items() if v}
    out["specialty"] = _concept(el.find("v3:code", NS), None)
    out["contact"] = _contact(el)
    org = el.find(f"v3:{organization}", NS)
    if org is not None:
        number = next((i.get("root") for i in org.findall("v3:id", NS) if i.get("root") and not i.get("extension")), "")
        out["org"] = {"name": _text(org.find("v3:name", NS)), "oid": number, "contact": _contact(org)}
    return out


def _contact(el) -> dict:
    found = _build_patient(el, demographics=False)
    return {k: found[k] for k in ("telecom", "address") if k in found}


def _part(row: list[str], field: int, component: int) -> str:
    return _component(row[field], component) if field < len(row) else ""


def _patient_from_pid(v2: V2Message) -> dict:
    out: dict = {"identifier": []}
    for cx in v2.get("PID", 3).split("~"):
        value, authority = (_part([cx], 0, n) for n in (1, 4))
        oid = (authority.split("&") + ["", ""])[1]
        if value and oid:
            out["identifier"].append({"system": oid_system(oid), "value": value})
    family, given = v2.get("PID", 5, 1), v2.get("PID", 5, 2)
    if family:
        out["name"] = [{"family": family} | ({"given": [given]} if given else {})]
    birth = to_iso(v2.get("PID", 7)[:8])
    if birth:
        out["birthDate"] = birth
    sex = {"M": "male", "F": "female", "O": "other", "U": "unknown"}.get(v2.get("PID", 8))
    if sex:
        out["gender"] = sex
    address = {k: v2.get("PID", 11, n) for k, n in (("city", 3), ("state", 4), ("postalCode", 5)) if v2.get("PID", 11, n)}
    if v2.get("PID", 11, 1):
        address["line"] = [v2.get("PID", 11, 1)]
    if address:
        out["address"] = [address]
    number = "-".join(x for x in (v2.get("PID", 13, 6), v2.get("PID", 13, 7)) if x) or v2.get("PID", 13, 1)
    if number:
        out["telecom"] = [{"system": "phone", "value": number}]
    return out


def _same_patient(document: dict, order: dict) -> None:
    """The order and the document must be about one person: anything else is refused."""
    numbers = {i["system"]: i["value"] for i in document.get("identifier", [])}
    differs = [f"patient number under {i['system']}" for i in order.get("identifier", [])
               if numbers.get(i["system"], i["value"]) != i["value"]]
    if document.get("birthDate") and order.get("birthDate") and document["birthDate"] != order["birthDate"]:
        differs.append("birth date")
    if differs:
        raise ValueError("the order and the document are about different patients: " + ", ".join(differs) + " differ")


def _unwrap(body) -> tuple[str, bytes] | None:
    if not _text(body):
        return None
    kind = body.get("mediaType") or "text/plain"
    if (body.get("representation") or "TXT").upper() != "B64":
        return kind, _text(body).encode("utf-8")
    try:
        return kind, base64.b64decode("".join(_text(body).split()), validate=True)
    except ValueError as exc:
        raise ValueError("the file inside the C-CDA is damaged: it is not valid base64") from exc


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _stamp(value: str) -> str | None:
    """A time with a zone as ISO-8601, or None: FHIR takes no time of day without a zone."""
    iso = to_iso(value) or ""
    return iso if re.search(r"T.*(Z|[+-]\d\d:\d\d)$", iso) else None


def _time(el) -> str | None:
    return _stamp(el.get("value") or "") if el is not None else None


def _date(el) -> str | None:
    """A date as precise as it was sent: 2025, 2025-12 or 2025-12-01."""
    digits = re.match(r"\d{4}(\d\d(\d\d)?)?", (el.get("value") or "") if el is not None else "")
    d = digits.group() if digits else ""
    return "-".join(x for x in (d[:4], d[4:6], d[6:8]) if x) or None


def _ref(url: str) -> dict:
    return {"reference": url}


def _code(system: str, code: str) -> dict:
    return {"coding": [{"system": system, "code": code}]}


__all__ = ["transform_request"]
