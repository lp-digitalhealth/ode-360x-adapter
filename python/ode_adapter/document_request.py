"""A referral that is a C-CDA alone, with no HL7 v2 order.

Not every practice sends the order of 360X: some send only the document, as a file or by secure email. What the
order would say (the number, the patient, who asks and who is asked) is read from the document. What only an order
says, first of all the date to be seen by, is not made up.
"""
from __future__ import annotations

import re

from . import config, hl7v2
from .audit import fingerprint
from .ccda_to_fhir import NS, SSN_OID, parse_cda, patient_of
from .hl7v2 import Party, Provider, ReferralContext
from .request_to_fhir import _read_person, main_note, who_asks_whom
from .xdm import InboundEnvelope, XdmDocument

REFERRAL_ACT = "2.16.840.1.113883.10.20.22.4.140"       # C-CDA: Patient Referral Act
REASON_FOR_REFERRAL = "42349-1"
# (template, LOINC code). A practice may use the code of its specialty instead, such as 57134-9, so the template counts too.
REFERRAL_NOTE = "2.16.840.1.113883.10.20.22.1.14", config.DOC_REFERRAL_NOTE
CONSULTATION_NOTE = "2.16.840.1.113883.10.20.22.1.4", config.DOC_CONSULTATION_NOTE      # what a consultant writes back


def is_document(raw) -> bool:
    """A file that is XML, and so neither a package nor JSON. `parse_cda` says whether it is a C-CDA."""
    if not isinstance(raw, bytes):
        return False
    start = raw[:200].decode("utf-16", "replace") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw[:200].removeprefix(b"\xef\xbb\xbf").decode("latin-1")
    return start.lstrip()[:1] == "<"


def envelope(raw: bytes) -> InboundEnvelope:
    return InboundEnvelope(direct_message_id="", submission_set_id="", sender_direct_address="", recipient_direct_address="",
                           transaction="", hl7v2="", documents=[XdmDocument("DOC00001.XML", "text/xml", raw)], documents_alone=True)


def fingerprint_of(documents: list[XdmDocument]) -> str:
    return fingerprint("\n".join(sorted(fingerprint(d.data) for d in documents)))


class DocumentRequest:
    """What the engine asks of an order, read from the documents. `told`: what a person should know about that.
    `main`: which of the documents asks for the referral."""

    event, control_id = "request", ""

    def __init__(self, documents: list[XdmDocument]):
        trees = [parse_cda(d.content) if "xml" in d.mime_type else None for d in documents]
        if not any(t is not None for t in trees):
            raise ValueError("there is no HL7 v2 message and no C-CDA: the bridge can not tell whose referral this is")
        numbers = {i: _asked(t) for i, t in enumerate(trees) if t is not None}
        asks = [i for i in numbers if _is(trees[i], REFERRAL_NOTE)] or [
            i for i in numbers if numbers[i] is not None and not _is(trees[i], CONSULTATION_NOTE)]
        if not asks:
            kinds = ", ".join(_kind(t) for t in trees if t is not None)
            raise ValueError(f"the document came without an HL7 v2 message, and does not ask for a referral ({kinds}). "
                             "A referral is a Referral Note, or has a Patient Referral Act. The answer to a referral needs its message")
        self.main = main_note([t if i in asks else None for i, t in enumerate(trees)])
        root = trees[self.main]
        self.told = ["This referral came as a document alone, without an HL7 v2 order. Who asks, who is asked and the referral's number are "
                     "read from the document."]
        self.referral_id, self.referral_authority = self._number(root, {n for i in asks for n in numbers[i] or ()})
        author, reader = (_read_person(el, person, organization) for el, person, organization in zip(
            who_asks_whom(root), ("assignedPerson", "informationRecipient"), ("representedOrganization", "receivedOrganization")))
        self.sender = Party(author["org"]["name"], author["org"]["oid"])
        self.receiver = Party(reader["org"]["name"], reader["org"]["oid"])
        name = author["name"]
        self.orderer = Provider(author["npi"], name.get("family") or name.get("text", ""), " ".join(name.get("given", [])),
                                " ".join(name.get("prefix", []))) if author["npi"] or name else None
        self.patient = _pid(root)
        self.raw = "documents alone\n" + fingerprint_of(documents)

    def _number(self, root, given: set) -> tuple[str, str | None]:
        """The number of the referral that is asked for; else the document's own, the same when it is sent again."""
        if len(given) > 1:
            raise ValueError("more than one referral is asked for; the bridge takes one at a time")
        if given:
            return given.pop()
        own = next(filter(None, (_id(root.find(f"v3:{tag}", NS)) for tag in ("setId", "id"))), None)
        if not own:
            raise ValueError("the document gives no referral number, and has no number of its own")
        self.told.append(f"The document gives no referral number. The bridge uses the document's own number, {own[0]}. If the practice sends the "
                         "referral again in another document, it can come in as a second one.")
        return own

    def context(self) -> ReferralContext:
        placer = hl7v2.entity(self.referral_id, self.referral_authority) if self.referral_authority else hl7v2.escape(self.referral_id)
        return ReferralContext(referral_id=self.referral_id, authority=self.referral_authority or "", placer_id=placer,
                               patient=self.patient, orderer=self.orderer, initiator=self.sender, recipient=self.receiver)


def _code(root) -> str | None:
    code = root.find("v3:code", NS)
    return code.get("code") if code is not None else None


def _is(root, kind: tuple[str, str]) -> bool:
    return _code(root) == kind[1] or any(t.get("root") == kind[0] for t in root.findall("v3:templateId", NS))


def _kind(root) -> str:
    code = root.find("v3:code", NS)
    return (code.get("displayName") or code.get("code") if code is not None else None) or "no document code"


def _asked(root) -> set | None:
    """The numbers of the referrals that the document asks for: an empty set if they have none, None if it asks for none.
    It asks under Reason for Referral. A referral in a plan or a history can be to somebody else; one that is over or not wanted does not count."""
    found = [a for s in root.iterfind(".//v3:section", NS) if _code(s) == REASON_FOR_REFERRAL
             for a in s.iterfind(".//v3:act", NS) if any(t.get("root") == REFERRAL_ACT for t in a.findall("v3:templateId", NS))
                and a.get("moodCode") in ("INT", "RQO") and a.get("negationInd") not in ("true", "1")
             and (a.find("v3:statusCode", NS) is None or a.find("v3:statusCode", NS).get("code") in (None, "active", "new", "held"))]
    return {n for a in found if (n := next(filter(None, map(_id, a.findall("v3:id", NS))), None))} if found else None


def _id(el) -> tuple[str, str | None] | None:
    """(number, who gave it). An id that is one word, such as a UUID, was given by nobody else. Not one that says it is unknown."""
    if el is None or el.get("nullFlavor") or not (el.get("root") or "").strip():
        return None
    root, extension = el.get("root").strip(), (el.get("extension") or "").strip()
    root = root.lower() if re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", root) else root
    return (extension, root) if extension else (root, None)


def _pid(root) -> str:
    """The patient as a PID segment, which every later message about the referral repeats."""
    if len(root.findall("v3:recordTarget", NS)) > 1:
        raise ValueError("the document names more than one patient; a referral is about one")
    patient = patient_of(root)
    name = (patient.get("name") or [{}])[0]
    ids = [number for i in root.iterfind("v3:recordTarget/v3:patientRole/v3:id", NS)
           if i.get("root") != SSN_OID and (i.get("extension") or "").strip() and (number := _id(i))]
    if not ids or not (name.get("family") or name.get("text")):
        raise ValueError("the document does not say who the patient is: without an HL7 v2 order, the document must give a family name and a patient number")
    return hl7v2.patient_segment(ids, family=name.get("family") or name["text"], given=(name.get("given") or [""])[0],
                                 birth_date=patient.get("birthDate", ""), gender=patient.get("gender", ""))
