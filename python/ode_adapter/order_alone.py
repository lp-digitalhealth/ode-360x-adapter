"""A 360X message that is an HL7 v2 message alone: the file itself, with no package and no document.

Some practices send only the order. It says who asks, for whom, why, by when, and the insurance. It has no lists of
medications, allergies or problems, and the dentist has to know that nobody sent them.
"""
from __future__ import annotations

from . import hl7v2
from .xdm import InboundEnvelope


def _plain(raw: bytes) -> bytes:
    """Without what some programs put around a message: a byte order mark, UTF-16, blank lines, the frame of a network connection (MLLP)."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raw = raw.decode("utf-16", "replace").encode("utf-8")
    return raw.removeprefix(b"\xef\xbb\xbf").lstrip(b"\x0b\r\n\t ").rstrip(b"\x1c\r\n\t ")


def is_message(raw) -> bool:
    """A file that starts as HL7 v2 does. A batch is one too: `hl7v2.parse` refuses it."""
    return isinstance(raw, bytes) and _plain(raw[:200])[:4] in (b"MSH|", b"FHS|", b"BHS|")


def envelope(raw: bytes) -> InboundEnvelope:
    text, guessed = hl7v2.decode(_plain(raw) + b"\r")
    return InboundEnvelope(direct_message_id="", submission_set_id="", sender_direct_address="", recipient_direct_address="",
                           transaction="", hl7v2=text, documents=[], message_alone=True, encoding_guessed=guessed)


def told(says_more: bool) -> str:
    """`says_more`: the order itself has something about the patient's health."""
    return "This referral came as an HL7 v2 order alone, without a document. No list of medications, allergies or health problems was sent. " + (
        "The order itself says something about the patient's health: read the notes. " if says_more else "") + (
        "That does not mean that the patient has none: ask the practice." if not says_more else "There may be more: ask the practice.")
