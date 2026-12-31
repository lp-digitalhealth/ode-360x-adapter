"""XDM ZIP codec: the package 360X really sends (IHE ITI-32, 360X Rev. 1.2 section X.1).

    README.TXT, INDEX.HTM           for people
    IHE_XDM/SUBSET01/METADATA.XML   one submission set, and one entry for each file
    IHE_XDM/SUBSET01/DOC00001.HL7   the HL7 v2 message
    IHE_XDM/SUBSET01/DOC00002.XML   the clinical document, where there is one

Reading: METADATA.XML decides which files belong, and each must have the size and hash stated
there. Writing: always for the dental
side; the ids, the patient and the two practices come from the v2 message itself.
Standard library only.
"""
from __future__ import annotations

import hashlib
import io
import posixpath
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
import zlib
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from ... import config, hl7v2
from ...ccda_to_fhir import NS as CDA
from ...ccda_to_fhir import parse_cda
from ...ports import IheCodec
from ...registry import register
from ...xdm import InboundEnvelope, OutboundEnvelope, XdmDocument

RIM = {"rim": "urn:oasis:names:tc:ebxml-regrep:xsd:rim:3.0"}
V2_MIME = "x-application/hl7-v2+er7"
SUBSET = "IHE_XDM/SUBSET01/"
MAX_FILES = 200
LOINC, SNOMED = "2.16.840.1.113883.6.1", "2.16.840.1.113883.6.96"
FORMATS = "1.3.6.1.4.1.19376.1.2.3"
# HL7 v2 type -> (text, event and structure used in the metadata)
V2_KINDS = {"OMG": ("General clinical order", "O19", "OMG_O19"),
            "OSU": ("Order status update", "O51", "OSU_O51"),
            "SIU": ("Schedule information", "S12", "SIU_S12")}


@register("codec", "xdm-zip")
class XdmZipCodec(IheCodec):
    # ---------------------------------------------------------------- reading
    def unpack(self, raw: bytes | str | dict) -> InboundEnvelope:
        if not isinstance(raw, bytes):
            raise ValueError("an XDM package is a ZIP file")
        limit = config.settings.inbound_max_bytes
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                infos = [i for i in z.infolist() if not i.is_dir()]
                if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > limit:
                    raise ValueError("the package is too large")
                files = {i.filename: z.read(i) for i in infos}
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, zlib.error) as exc:
            raise ValueError(f"the package cannot be opened: {exc}") from exc
        indexes = [n for n in files if re.fullmatch(r"IHE_XDM/[^/]+/METADATA\.XML", n, re.I)]
        if len(indexes) != 1:
            raise ValueError(f"an XDM package has one METADATA.XML; this one has {len(indexes)}")
        folder, index = posixpath.dirname(indexes[0]), files[indexes[0]]
        if b"<!DOCTYPE" in index or b"<!ENTITY" in index:
            raise ValueError("METADATA.XML declares a DTD")
        try:
            meta = ET.fromstring(index)
        except ET.ParseError as exc:
            raise ValueError(f"METADATA.XML is not readable: {exc}") from exc

        messages, documents = [], []
        for entry in meta.iter(f"{{{RIM['rim']}}}ExtrinsicObject"):
            uri = _slot(entry, "URI")
            name = posixpath.normpath(posixpath.join(folder, uri))
            if not uri or name not in files:
                raise ValueError(f"METADATA.XML names a file that is not in the package: {uri!r}")
            data = files[name]
            size, digest = _slot(entry, "size"), _slot(entry, "hash")
            if size and size != str(len(data)) or digest and digest.lower() != hashlib.sha1(data).hexdigest():
                raise ValueError(f"{uri} is not the file that METADATA.XML describes: size or hash differs")
            mime = entry.get("mimeType") or ""
            if "hl7-v2" in mime.lower():
                messages.append(data)
            else:
                documents.append(XdmDocument(uri, mime, data))
        if len(messages) > 1:
            raise ValueError(f"a 360X package has one HL7 v2 message; this one has {len(messages)}")
        lost = [n for n, data in files.items() if data.lstrip(b"\xef\xbb\xbf\x0b\t\r\n ").startswith((b"MSH|", b"FHS|", b"BHS|")) or n.upper().endswith(".HL7")]
        if messages and not messages[0].strip() or not messages and lost:
            raise ValueError(f"a 360X package has one HL7 v2 message; this one has a file for it ({posixpath.basename((lost or ['?'])[0])}) that is empty, "
                             f"or that METADATA.XML does not call {V2_MIME}")
        package = meta.find(".//rim:RegistryPackage", RIM)
        return InboundEnvelope(
            direct_message_id="", transaction="", hl7v2=_v2_text(messages[0]) if messages else "", documents=documents, documents_alone=not messages,
            submission_set_id=_external(package, "XDSSubmissionSet.uniqueId"),
            sender_direct_address=_address(_slot(package, "authorTelecommunication", deep=True)),
            recipient_direct_address=_address(_slot(package, "intendedRecipient")))

    # ---------------------------------------------------------------- writing
    def pack(self, envelope: OutboundEnvelope) -> bytes:
        v2 = hl7v2.parse(envelope.hl7v2)
        files = [("DOC00001.HL7", envelope.hl7v2.encode("utf-8"), None)]
        files += [(f"DOC{n:05d}.XML", d.data, parse_cda(d.content))
                  for n, d in enumerate(envelope.documents, 2)]
        metadata = _Metadata(v2, envelope).write(files)
        number, sender = escape(v2.referral_id or ""), escape(v2.sender.name)
        links = "".join(f'<li><a href="{SUBSET}{f}">{f}</a></li>' for f, _, _ in files)
        index = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML Basic 1.1//EN" '
                 '"http://www.w3.org/TR/xhtml-basic/xhtml-basic11.dtd">\n<html xmlns="http://www.w3.org/1999/xhtml">'
                 f"<head><title>Referral {number}</title></head><body><h1>Referral {number}</h1><p>From {sender}.</p>"
                 f'<ul>{links}</ul><p><a href="README.TXT">README.TXT</a></p></body></html>\n')
        readme = (f"Created for: {v2.sender.name}\r\nCreated by: {config.settings.adapter_id}\r\n\r\n"
                  f"{SUBSET}METADATA.XML describes the files beside it.\r\nINDEX.HTM lists them.\r\n")
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in [("README.TXT", readme), ("INDEX.HTM", index), (SUBSET + "METADATA.XML", metadata),
                               *((SUBSET + f, data) for f, data, _ in files)]:
                z.writestr(name, data)
        return out.getvalue()


class _Metadata:
    """METADATA.XML: what is in the package, for whom, and about which referral."""

    def __init__(self, v2: hl7v2.V2Message, envelope: OutboundEnvelope):
        self.v2, self.envelope = v2, envelope
        if not v2.sender.oid or not v2.receiver.oid or not v2.referral_authority:
            missing = [what for what, oid in ((f"{v2.sender.name or 'the sender'} (the sender)", v2.sender.oid),
                                              (f"{v2.receiver.name or 'the receiver'} (the receiver)", v2.receiver.oid),
                                              ("who gave the referral number", v2.referral_authority)) if not oid]
            raise ValueError("an XDM package needs the OID of both practices and of the referral number. "
                             f"Missing: {', '.join(missing)}." + (" The doctor's practice has its OID in rendering_provider."
                                                                  "organization_oid" if v2.event == "request" else ""))
        self.from_initiator = v2.event in ("request", "cancel-request")
        numbers = []
        for cx in v2.get("PID", 3).split("~"):
            parts = (cx.split("^") + [""] * 4)[:4]
            numbers.append(f"{parts[0]}^^^{parts[3]}")
        # The referring practice's number comes first; the dentist's own may follow it.
        self.known = numbers[0]
        self.source = numbers[0] if self.from_initiator else numbers[-1]
        self.referral = _slots("urn:ihe:iti:xds:2013:referenceIdList",
                               f"{v2.referral_id}^^^&{v2.referral_authority}&ISO^urn:ihe:iti:xds:2013:referral")
        self.author = (_slots("authorInstitution", f"{v2.sender.name}^^^^^^^^^{v2.sender.oid}")
                       + _slots("authorTelecommunication", f"^^Internet^{envelope.sender_direct_address}"))
        writer = v2.orderer if self.from_initiator else v2.appointment_provider
        if writer and writer.npi:
            self.author = _slots("authorPerson", f"{writer.npi}^{writer.family}^{writer.given}^^^{writer.prefix}^^^"
                                 f"&{hl7v2.NPI_OID}&ISO") + self.author

    def write(self, files: list[tuple]) -> str:
        subset = _uuid()
        entries = [(_uuid(), *f) for f in files]
        body = [self._entry(*e) for e in entries] + [self._submission(subset)]
        body += [f'<rim:Association id="{_uuid()}" associationType="urn:oasis:names:tc:ebxml-regrep:AssociationType:HasMember" '
                 f'sourceObject="{subset}" targetObject="{e[0]}">{_slots("SubmissionSetStatus", "Original")}</rim:Association>'
                 for e in entries]
        return ('<?xml version="1.0" encoding="UTF-8"?>\n<lcm:SubmitObjectsRequest xmlns:lcm="urn:oasis:names:tc:ebxml-regrep:xsd:lcm:3.0" '
                f'xmlns:rim="{RIM["rim"]}"><rim:RegistryObjectList>\n' + "\n".join(body)
                + "\n</rim:RegistryObjectList></lcm:SubmitObjectsRequest>\n")

    def _entry(self, key: str, name: str, data: bytes, tree) -> str:
        if tree is None:
            kind = self.v2.message_type.split("^")[0]
            title, event, structure = V2_KINDS[kind]
            mime, created = V2_MIME, self.v2.get("MSH", 7)[:14]
            classes = [(kind, title, "2.16.840.1.113883.18.30"), (structure, f"{title} message structure", "2.16.840.1.113883.18.214"),
                       (f"urn:ihe:pcc:360x:hl7:{kind}:{event}:2017", title, FORMATS)]
        else:
            code = tree.find("v3:code", CDA)
            title, mime = code.get("displayName") or "Clinical document", "text/xml"
            when = tree.find("v3:effectiveTime", CDA)
            created = _utc(when.get("value") if when is not None else "")
            body = "nonXMLBody" if tree.find("v3:component/v3:nonXMLBody", CDA) is not None else "structuredBody"
            classes = [(code.get("code"), title, LOINC)] * 2 + [(f"urn:hl7-org:sdwg:ccda-{body}:2.1", "C-CDA R2.1", FORMATS)]
        pid = lambda n: hl7v2.unescape(self.v2.get("PID", n))
        info = [f"PID-3|{self.source}"] + [f"PID-{n}|{pid(n)}" for n in (5, 7, 8, 11) if pid(n)]
        class_, type_, format_ = classes
        return (f'<rim:ExtrinsicObject id="{key}" objectType="urn:uuid:7edca82f-054d-47f2-a032-9b2a5b5186c1" mimeType="{mime}" '
                'status="urn:oasis:names:tc:ebxml-regrep:StatusType:Approved">'
                + _slots("creationTime", created) + _slots("hash", hashlib.sha1(data).hexdigest()) + _slots("languageCode", "en-US")
                + _slots("size", str(len(data))) + _slots("sourcePatientId", self.source) + _slots("sourcePatientInfo", *info)
                + _slots("URI", name) + self.referral + _label(title)
                + _class("93606bcf-9494-43ec-9b4e-a7748d1a838d", key, slots=self.author)
                + _class("41a5887f-8865-4c09-adf7-e362475b143a", key, *class_)
                + _class("f4f85eac-e6cb-4883-b524-f2705394840f", key, "N", "Normal", "2.16.840.1.113883.5.25")
                + _class("a09d5840-386c-46f2-b5ad-9c3699a4309d", key, *format_)
                + _class("f33fb8ac-18af-42cc-ae0e-ed0b0bdb91e1", key, "35971002", "Ambulatory care site", SNOMED)
                + _class("cccf5598-8b07-4b77-a05e-ae952c785ead", key, "394812008", "Dental medicine specialties", SNOMED)
                + _class("f0306f51-975f-434e-a61c-c59651d33983", key, *type_)
                + ("" if self.from_initiator else _id("58a6f841-87b3-4a3e-92fd-a8ffeff98427", key, self.known, "XDSDocumentEntry.patientId"))
                + _id("2e82c1f6-a085-4c72-9da3-8640a32e42ab", key, _oid(), "XDSDocumentEntry.uniqueId")
                + "</rim:ExtrinsicObject>")

    def _submission(self, key: str) -> str:
        to = self.v2.receiver
        return (f'<rim:RegistryPackage id="{key}" status="urn:oasis:names:tc:ebxml-regrep:StatusType:Approved">'
                + _slots("submissionTime", self.v2.get("MSH", 7)[:14])
                + _slots("intendedRecipient", f"{to.name}^^^^^^^^^{to.oid}||^^Internet^{self.envelope.recipient_direct_address}")
                + self.referral + _label(f"Referral {self.v2.referral_id} XDM/1.0/DDM+360x")
                + _class("a7058bb9-b4e4-4307-ba5b-e3f0ab85e12d", key, slots=self.author)
                + _class("aa543740-bdda-424e-8c96-df4873be8500", key, "57133-1", "Referral note", LOINC)
                + ("" if self.from_initiator else _id("6b5aea1a-874d-4603-a4bc-96a0a7b38446", key, self.known, "XDSSubmissionSet.patientId"))
                + _id("554ac39e-e3fe-47fe-b233-965d2a147832", key, self.v2.sender.oid, "XDSSubmissionSet.sourceId")
                + _id("96fdda7c-d067-4183-912e-bf5ee74998a8", key, _oid(), "XDSSubmissionSet.uniqueId")
                + f'</rim:RegistryPackage><rim:Classification id="{_uuid()}" classifiedObject="{key}" '
                'classificationNode="urn:uuid:a54d6aa5-d40d-43f9-88c5-b4633d873bdd"/>')


# --------------------------------------------------------------------------- #
def _slot(element, name: str, *, deep: bool = False) -> str:
    if element is None:
        return ""
    value = element.find(f"{'.//' if deep else ''}rim:Slot[@name='{name}']/rim:ValueList/rim:Value", RIM)
    return (value.text or "").strip() if value is not None else ""


def _external(element, name: str) -> str:
    for found in element.findall("rim:ExternalIdentifier", RIM) if element is not None else ():
        label = found.find("rim:Name/rim:LocalizedString", RIM)
        if label is not None and label.get("value") == name:
            return found.get("value") or ""
    return ""


def _address(xtn: str) -> str:
    """The email address in `...||^^Internet^someone@example.org`."""
    found = re.search(r"\^Internet\^([^\^|]+)", xtn)
    return found[1] if found else ""


def _v2_text(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


_uuid = lambda: f"urn:uuid:{uuid.uuid4()}"
_oid = lambda: f"2.25.{uuid.uuid4().int}"
_quoted = lambda text: escape(text, {'"': "&quot;"})
_label = lambda text: f'<rim:Name><rim:LocalizedString value="{_quoted(text)}"/></rim:Name>'


def _utc(value: str) -> str:
    try:
        return hl7v2.to_utc(value)[:14]
    except hl7v2.V2Error:        # no zone, or a date only: as it was sent
        return re.sub(r"\D.*", "", value) or datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")


def _slots(name: str, *values: str) -> str:
    return (f'<rim:Slot name="{name}"><rim:ValueList>'
            + "".join(f"<rim:Value>{escape(v)}</rim:Value>" for v in values) + "</rim:ValueList></rim:Slot>")


def _class(scheme: str, target: str, value: str = "", display: str = "", system: str = "", slots: str = "") -> str:
    return (f'<rim:Classification id="{_uuid()}" classificationScheme="urn:uuid:{scheme}" classifiedObject="{target}" '
            f'nodeRepresentation="{_quoted(value)}">{slots or _slots("codingScheme", system) + _label(display)}</rim:Classification>')


def _id(scheme: str, target: str, value: str, name: str) -> str:
    return (f'<rim:ExternalIdentifier id="{_uuid()}" identificationScheme="urn:uuid:{scheme}" registryObject="{target}" '
            f'value="{_quoted(value)}">{_label(name)}</rim:ExternalIdentifier>')
