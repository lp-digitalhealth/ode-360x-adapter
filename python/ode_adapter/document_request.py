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
from .request_to_fhir import _read_person, main_note
from .xdm import InboundEnvelope, XdmDocument

REFERRAL_ACT = "2.16.840.1.113883.10.20.22.4.140"       # C-CDA: Patient Referral Act


def is_document(raw) -> bool:
    """A file that is XML, and so neither a package nor JSON. `parse_cda` says whether it is a C-CDA."""
    return isinstance(raw, bytes) and raw.removeprefix(b"\xef\xbb\xbf").lstrip()[:1] == b"<"


def envelope(raw: bytes) -> InboundEnvelope:
    return InboundEnvelope(direct_message_id="", submission_set_id="", sender_direct_address="", recipient_direct_address="",
                           transaction="", hl7v2="", documents=[XdmDocument("DOC00001.XML", "text/xml", raw)])


class DocumentRequest:
    """What the engine asks of an order, read from the documents. `told`: what a person should know about that."""

    event, control_id = "request", ""

    def __init__(self, documents: list[XdmDocument]):
        trees = [parse_cda(d.content) if "xml" in d.mime_type else None for d in documents]
        if not any(t is not None for t in trees):
            raise ValueError("there is no HL7 v2 message and no C-CDA: the bridge can not tell whose referral this is")
        root = trees[main_note(trees)]
        acts = [a for a in root.iterfind(".//v3:act", NS)
                if any(t.get("root") == REFERRAL_ACT for t in a.findall("v3:templateId", NS))]
        code = root.find("v3:code", NS)
        if not acts and (code is None or code.get("code") != config.DOC_REFERRAL_NOTE):
            kind = (code.get("displayName") or code.get("code")) if code is not None else None
            raise ValueError(f"the document came without an HL7 v2 message, and does not ask for a referral ({kind or 'no document code'}). "
                             "A referral is a Referral Note, or has a Patient Referral Act. The answer to a referral needs its message")
        self.told = ["This referral came as a document alone, without an HL7 v2 order. Who asks, who is asked and the referral's number are "
                     "read from the document."]
        self.referral_id, self.referral_authority = self._number(root, acts)
        find = lambda path: root.find(path, NS)
        author = _read_person(find("v3:author/v3:assignedAuthor"), "assignedPerson", "representedOrganization")
        reader = _read_person(find("v3:informationRecipient/v3:intendedRecipient"), "informationRecipient", "receivedOrganization")
        self.sender = Party(author["org"]["name"], author["org"]["oid"])
        self.receiver = Party(reader["org"]["name"], reader["org"]["oid"])
        name = author["name"]
        self.orderer = Provider(author["npi"], name.get("family") or name.get("text", ""), " ".join(name.get("given", [])),
                                " ".join(name.get("prefix", []))) if author["npi"] or name else None
        self.patient = _pid(root)
        self.raw = "\n".join(fingerprint(d.data) for d in documents)

    def _number(self, root, acts) -> tuple[str, str | None]:
        """The number of the referral that the document asks for; else the document's own, the same when it is sent again."""
        given = {pair for a in acts if (pair := next(filter(None, map(_id, a.findall("v3:id", NS))), None))}
        if len(given) > 1:
            raise ValueError("the document asks for more than one referral; the bridge takes one at a time")
        if given:
            return given.pop()
        own = next(filter(None, (_id(root.find(f"v3:{tag}", NS)) for tag in ("setId", "id"))), None)
        if not own:
            raise ValueError("the document gives no referral number, and has no number of its own")
        self.told.append(f"The document gives no referral number. The bridge uses the document's own number, {own[0]}.")
        return own

    def context(self) -> ReferralContext:
        placer = hl7v2.entity(self.referral_id, self.referral_authority) if self.referral_authority else hl7v2.escape(self.referral_id)
        return ReferralContext(referral_id=self.referral_id, authority=self.referral_authority or "", placer_id=placer,
                               patient=self.patient, orderer=self.orderer, initiator=self.sender, recipient=self.receiver)


def _id(el) -> tuple[str, str | None] | None:
    """(number, who gave it). An id that is one word, such as a UUID, was given by nobody else."""
    if el is None or not (el.get("root") or "").strip():
        return None
    root, extension = el.get("root").strip(), (el.get("extension") or "").strip()
    return (extension, root) if extension else (root, None)


def _pid(root) -> str:
    """The patient as a PID segment, which every later message about the referral repeats."""
    patient = patient_of(root)
    name = (patient.get("name") or [{}])[0]
    ids = [(i.get("extension").strip(), i.get("root")) for i in root.iterfind("v3:recordTarget/v3:patientRole/v3:id", NS)
           if (i.get("extension") or "").strip() and i.get("root") and i.get("root") != SSN_OID]
    if not ids or not (name.get("family") or name.get("text")):
        raise ValueError("the document does not say who the patient is: a name and a patient number are needed, because no HL7 v2 order gives them")
    return hl7v2.patient_segment(ids, family=name.get("family") or name["text"], given=(name.get("given") or [""])[0],
                                 birth_date=patient.get("birthDate", ""), gender=patient.get("gender", ""))
