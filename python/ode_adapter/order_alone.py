"""A 360X message that is an HL7 v2 message alone: the file itself, with no package and no document.

Some practices send only the order. It says who asks, for whom, why, by when, and the insurance. It has no lists of
medications, allergies or problems, and the dentist has to know that nobody sent them.
"""
from __future__ import annotations

from .xdm import InboundEnvelope

TOLD = ("This referral came as an HL7 v2 order alone, without a document. No list of medications, allergies or health problems was sent. "
        "That does not mean that the patient has none: ask the practice.")


def is_message(raw) -> bool:
    """A file that starts as HL7 v2 does, also in the frame of a network connection (MLLP). A batch is one too: `hl7v2.parse` refuses it."""
    return isinstance(raw, bytes) and raw.removeprefix(b"\xef\xbb\xbf").lstrip(b"\x0b\r\n\t ")[:4] in (b"MSH|", b"FHS|", b"BHS|")


def envelope(raw: bytes) -> InboundEnvelope:
    raw = raw.removeprefix(b"\xef\xbb\xbf").lstrip(b"\x0b\r\n\t ").rstrip(b"\x1c\r\n\t ") + b"\r"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    return InboundEnvelope(direct_message_id="", submission_set_id="", sender_direct_address="", recipient_direct_address="",
                           transaction="", hl7v2=text, documents=[], message_alone=True)
