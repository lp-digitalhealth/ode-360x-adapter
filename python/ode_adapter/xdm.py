"""The 360X package, unpacked: one HL7 v2 message and the documents sent with it. Or documents alone (document_request.py).

A codec (plugins/ihe) produces and consumes these. `xdm-zip` reads and writes the real IHE XDM
ZIP file; `json-envelope` takes the same content as JSON, from a front end that has already
unpacked it. Secure email (Direct) is outside this bridge.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field


@dataclass
class XdmDocument:
    id: str
    mime_type: str            # "text/xml" for a C-CDA
    content: str | bytes      # bytes when it came from a file

    @property
    def data(self) -> bytes:
        return self.content.encode("utf-8") if isinstance(self.content, str) else self.content

    @classmethod
    def from_dict(cls, d: dict) -> "XdmDocument":
        """`encoding: base64` marks a document that is not text, such as a PDF."""
        content = d["content"]
        if d.get("encoding") == "base64":
            content = base64.b64decode(content, validate=True)
        return cls(d["id"], d["mime_type"], content)

    def to_dict(self) -> dict:
        out = {"id": self.id, "mime_type": self.mime_type, "content": self.content}
        if isinstance(self.content, bytes):
            out |= {"content": base64.b64encode(self.content).decode("ascii"), "encoding": "base64"}
        return out


@dataclass
class InboundEnvelope:
    """Result of unpacking an inbound XDM package from a Direct message."""
    direct_message_id: str
    submission_set_id: str
    sender_direct_address: str
    recipient_direct_address: str
    transaction: str                       # as the sender labels it; may be empty
    hl7v2: str                             # the workflow v2 message: this decides
    documents: list[XdmDocument] = field(default_factory=list)
    documents_alone: bool = False          # sent without a v2 message, on purpose: a message that got lost is not that
    message_alone: bool = False            # a v2 message sent as a file of its own: a package whose document got lost is not that
    encoding_guessed: bool = False         # the v2 message is not UTF-8 and does not say what it is

    @classmethod
    def from_dict(cls, d: dict) -> "InboundEnvelope":
        docs = [XdmDocument.from_dict(doc) for doc in d.get("documents", [])]
        return cls(
            direct_message_id=d["direct_message_id"],
            submission_set_id=d["submission_set_id"],
            sender_direct_address=d["sender_direct_address"],
            recipient_direct_address=d["recipient_direct_address"],
            transaction=d.get("transaction") or "",
            hl7v2=d.get("hl7v2", ""),
            documents=docs,
        )

    def primary_cda(self) -> str | bytes | None:
        for doc in self.documents:
            if "xml" in doc.mime_type:
                return doc.content
        return None


@dataclass
class OutboundEnvelope:
    """An outbound 360X package the adapter hands back to the Direct sender."""
    transaction: str
    sender_direct_address: str
    recipient_direct_address: str
    hl7v2: str
    documents: list[XdmDocument] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "transaction": self.transaction,
            "sender_direct_address": self.sender_direct_address,
            "recipient_direct_address": self.recipient_direct_address,
            "hl7v2": self.hl7v2,
            "documents": [doc.to_dict() for doc in self.documents],
        }
