"""The HL7 v2 messages of IHE 360X: read them, and build them.

360X (IHE PCC supplement Rev. 1.2, 2021-04-14) carries the state of a referral in
three HL7 v2.5.1 message types:

  OMG^O19^OMG_O19            the referral request
  OSU^O51^OSU_O51            every status: accept, decline, interim result, outcome,
                             cancellation request and cancellation confirmation
  SIU^S12|S13|S15|S26^SIU_S12  appointment booked, moved, cancelled, no-show

What a message *means* is in the message itself: MSH-9 and, for a status, ORC-1 with
ORC-5 (see `EVENTS`). The rules are in spec/mapping/transactions.md; the reference
messages are in ohia-test-data, 2026-CMS-Connectathon/360x/, and the tests read them.
Standard library only.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

NPI_OID = "2.16.840.1.113883.4.6"
LOINC_OID = "2.16.840.1.113883.6.1"

# Event -> (message type, ORC-1, ORC-5). The one table both directions use.
EVENTS = {
    "request":               ("OMG^O19^OMG_O19", "NW", ""),
    "accept":                ("OSU^O51^OSU_O51", "OK", "IP"),
    "decline":               ("OSU^O51^OSU_O51", "UA", "CA"),
    "interim":               ("OSU^O51^OSU_O51", "SC", "A"),
    "outcome":               ("OSU^O51^OSU_O51", "SC", "CM"),
    "cancel-request":        ("OSU^O51^OSU_O51", "CA", "CA"),
    "cancel-confirmed":      ("OSU^O51^OSU_O51", "CR", "CA"),
    "appointment-booked":    ("SIU^S12^SIU_S12", "", ""),
    "appointment-moved":     ("SIU^S13^SIU_S12", "", ""),
    "appointment-cancelled": ("SIU^S15^SIU_S12", "", ""),
    "no-show":               ("SIU^S26^SIU_S12", "", ""),
}
_STATUS_EVENTS = {(orc1, orc5): name for name, (kind, orc1, orc5) in EVENTS.items()
                  if kind.startswith("OSU")}
_APPOINTMENT_EVENTS = {kind.split("^")[1]: name for name, (kind, _, _) in EVENTS.items()
                       if kind.startswith("SIU")}
# RGS-2 / AIP-2: add, update, delete.
_SEGMENT_ACTION = {"appointment-booked": "A", "appointment-moved": "U",
                   "appointment-cancelled": "D", "no-show": "D"}


class V2Error(ValueError):
    """The message cannot be read, or cannot be built without a required fact."""


# --------------------------------------------------------------------------- #
# Text, time and names
# --------------------------------------------------------------------------- #
_ESCAPES = {"\\": "\\E\\", "|": "\\F\\", "^": "\\S\\", "&": "\\T\\", "~": "\\R\\"}
_UNESCAPES = {v: k for k, v in _ESCAPES.items()} | {"\\.br\\": "\n"}


def escape(text: str | None) -> str:
    out = "".join(_ESCAPES.get(c, c) for c in (text or ""))
    return re.sub(r"\r\n|\r|\n", lambda _: "\\.br\\", out)


def unescape(text: str) -> str:
    return re.sub(r"\\(?:[EFSTR]|\.br)\\", lambda m: _UNESCAPES[m.group()], text)


def first_of(field: str) -> str:
    """The first repetition of a field that says something."""
    return next((r for r in field.split("~") if r.replace('""', "").strip("^& ")), "")


def _component(value: str, n: int) -> str:
    parts = value.split("^")
    return unescape(parts[n - 1]) if n <= len(parts) else ""


def is_npi(value: str) -> bool:
    """Ten digits, the last one a check digit (Luhn, with 80840 in front)."""
    if not re.fullmatch(r"\d{10}", value or ""):
        return False
    digits = [int(d) for d in reversed("80840" + value)]
    return sum(d if n % 2 == 0 else sum(divmod(2 * d, 10)) for n, d in enumerate(digits)) % 10 == 0


def to_utc(value: str) -> str:
    """An ISO-8601 or HL7 v2 time as the UTC time 360X sends (`20270204150000+0000`).
    A time without a zone is refused: guessing one would move the appointment."""
    v = value.strip()
    m = re.fullmatch(r"(\d{8})(\d{4})(\d{2})?([+-]\d{4})", v)
    try:
        t = (datetime.strptime(f"{m[1]}{m[2]}{m[3] or '00'}{m[4]}", "%Y%m%d%H%M%S%z") if m
             else datetime.fromisoformat(v.replace("Z", "+00:00")))
    except ValueError as exc:
        raise V2Error(f"not a date and time: {value!r}") from exc
    if t.tzinfo is None:
        raise V2Error(f"the time {value!r} has no time zone")
    return t.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S") + "+0000"


def to_iso(value: str | None) -> str | None:
    """An HL7 v2 time as ISO-8601. Keeps the zone as sent, and its absence."""
    m = re.fullmatch(r"(\d{4})(\d\d)(\d\d)(?:(\d\d)(\d\d)(\d\d)?(?:\.\d+)?)?([+-]\d{4})?",
                     (value or "").strip())
    if not m:
        return value or None
    out = f"{m[1]}-{m[2]}-{m[3]}"
    if m[4]:
        out += f"T{m[4]}:{m[5]}:{m[6] or '00'}"
        if m[7]:
            out += "Z" if m[7] in ("+0000", "-0000") else f"{m[7][:3]}:{m[7][3:]}"
    return out


MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_AND = r"(?:\s*,\s*|\s+)"
_DOT = r"(?:\.\s*,?\s*|\s*,\s*|\s+)"
_WEEKDAY = r"(?:(?P<weekday>mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?" + _DOT + ")?"
_US = [re.compile(_WEEKDAY + x, re.I) for x in (
    r"(?P<month>\d{1,2})(?P<sep>[/-])(?P<day>\d{1,2})(?P=sep)(?P<year>\d{4}|\d\d)",
    r"(?P<month>[a-z]{3,9})" + _DOT + r"(?P<day>\d{1,2})(?:st|nd|rd|th)?" + _AND + r"(?P<year>\d{4})")]
_HL7 = re.compile(r"(\d{4})(?:(\d\d)(?:(\d\d)((?:\d{2,6}(?:\.\d+)?)?(?:[+-]\d{4})?))?)?")
_ISO = re.compile(r"(\d{4})-(\d\d)(?:-(\d\d))?()")


@dataclass
class Day:
    """A date as read: the day as ISO-8601 (with `partial`, also a year or a month)."""
    iso: str
    us: bool = False                     # written as people in the US do, not in HL7's form
    weekday_fits: bool = True            # if a weekday is named
    more: bool = False                   # a time or a zone came with it
    rest: bool = False                   # something that is no date came after it


def read_date(text: str, *, partial: bool = False, birth: bool = False) -> Day | None:
    """A date in HL7's form (20261225), in ISO's (2026-12-25), or as people in the US write it, with the month first:
    12/25/2026, 1-5-27, Friday, December 25, 2026. Anything else is None: a date is never guessed.

    A year of two digits is in this century, so it is no use for a date of `birth`. That date tells two patients apart:
    a day in HL7's or ISO's form is read there whatever stands after it, so that it is always compared."""
    text, rest = text.strip(), False
    m = _HL7.fullmatch(text) or _ISO.fullmatch(text)
    if not m and birth and (start := re.match(r"\d{4}(-?)\d\d\1\d\d", text)):
        m, rest = _HL7.fullmatch(start[0]) or _ISO.fullmatch(start[0]), True
    if m:
        parts = [x for x in m.groups()[:3] if x]
        if len(parts) < 3 and not partial:
            return None
        found, number = Day("-".join(parts), more=bool(m[4]), rest=rest), [int(x) for x in parts] + [1, 1]
    else:
        m = next((x for x in (r.fullmatch(text) for r in _US) if x), None)
        if not m or len(m["year"]) == 2 and birth:
            return None
        name = m["month"].lower()
        months = [int(name)] if name.isdigit() else [
            n for n, x in enumerate(MONTHS, 1) if name in (x, x[:3]) or name == "sept" and n == 9]
        if not months:
            return None
        number = [int(m["year"]) + (2000 if len(m["year"]) == 2 else 0), months[0], int(m["day"])]
        found = Day("{:04}-{:02}-{:02}".format(*number), us=True)
    try:
        day = date(*number[:3])
    except ValueError:
        return None
    # A date of birth or of coverage in HL7's form need only exist: 99991231 is a usual "no end".
    if (found.us or not partial) and not 1900 <= day.year <= 2100:
        return None
    if found.us and m["weekday"]:
        found.weekday_fits = WEEKDAYS[day.weekday()].startswith(m["weekday"].lower())
    return found


@dataclass
class Party:
    """A practice, as MSH-4 and MSH-6 name it."""
    name: str = ""
    oid: str = ""

    @classmethod
    def read(cls, hd: str) -> "Party":
        return cls(_component(hd, 1), _component(hd, 2))

    def hd(self) -> str:
        return f"{escape(self.name)}^{escape(self.oid)}^ISO" if self.oid else escape(self.name)


@dataclass
class Provider:
    """A clinician (XCN). `family` holds the whole name when it did not come in parts."""
    npi: str = ""
    family: str = ""
    given: str = ""
    prefix: str = ""
    other_id: str = ""                   # a number that the sender does not call an NPI
    raw: str = ""                        # as sent, for the messages that repeat it

    @classmethod
    def read(cls, xcn: str) -> "Provider | None":
        first = first_of(xcn)
        p = cls(*(_component(first, n) for n in (1, 2, 3, 6)), raw=xcn)
        authority, kind = _component(first, 9), _component(first, 13)
        named = NPI_OID in authority or kind == "NPI"
        if p.npi and not (named or not authority and not kind and is_npi(p.npi)):
            p.npi, p.other_id = "", p.npi
        return p if p.npi or p.other_id or p.family else None

    def display(self) -> str:
        return f"{self.given} {self.family}".strip()

    def xcn(self) -> str:
        if self.other_id and self.raw:
            return self.raw
        who = f"{escape(self.npi)}^{escape(self.family)}^{escape(self.given)}^^^{escape(self.prefix)}"
        return f"{who}^^^&{NPI_OID}&ISO^L^^^NPI" if self.npi else who.rstrip("^")


def entity(value: str, authority: str) -> str:
    """An identifier with its assigning authority (EI)."""
    return f"{escape(value)}^^{escape(authority)}^ISO"


def patient_segment(ids: list[tuple[str, str]], *, family: str, given: str = "",
                    birth_date: str = "", gender: str = "") -> str:
    """PID from plain values. `ids` is [(number, authority OID or URI)]."""
    if not ids or not all(number and authority for number, authority in ids):
        raise V2Error("360X requires the patient's number and who assigned it (PID-3)")
    numbers = "~".join(
        f"{escape(n)}^^^&{escape(a)}&{'ISO' if re.fullmatch(r'[0-9.]+', a) else 'URI'}^MR"
        for n, a in ids)
    sex = {"male": "M", "female": "F", "other": "O", "unknown": "U"}.get(gender.lower(), "")
    return _segment("PID", {1: "1", 3: numbers, 5: f"{escape(family)}^{escape(given)}^^^^^L",
                            7: birth_date.replace("-", ""), 8: sex})


# --------------------------------------------------------------------------- #
# What every message about one referral repeats
# --------------------------------------------------------------------------- #
@dataclass
class ReferralContext:
    """Taken from the request, and repeated in every later message: 360X identifies the
    referral and the patient by the *sender's* ids, whoever is writing."""
    referral_id: str
    authority: str                       # who assigned the referral id: an OID
    placer_id: str                       # the two together, as first sent (ORC-2)
    patient: str                         # the PID segment, as first sent
    orderer: Provider | None = None      # who placed the referral
    initiator: Party = field(default_factory=Party)
    recipient: Party = field(default_factory=Party)


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #
@dataclass
class V2Message:
    message_type: str                    # MSH-9, e.g. "OSU^O51^OSU_O51"
    control_id: str
    segments: dict[str, list[list[str]]]  # name -> rows; row[n] is field n
    raw: str = ""

    def get(self, name: str, n: int, component: int | None = None) -> str:
        row = self.segments.get(name, [[]])[0]
        value = row[n] if n < len(row) else ""
        return value if component is None else _component(first_of(value), component)     # the first, if it repeats

    @property
    def event(self) -> str:
        """What the message says, as a key of `EVENTS`."""
        kind, _, trigger = self.message_type.partition("^")
        trigger = trigger.split("^")[0]
        if (kind, trigger) == ("OMG", "O19") and self.get("ORC", 1) == "NW":
            return "request"
        if (kind, trigger) == ("OSU", "O51"):
            code = (self.get("ORC", 1), self.get("ORC", 5))
            if code in _STATUS_EVENTS:
                return _STATUS_EVENTS[code]
            raise V2Error(f"ORC-1 {code[0]!r} with ORC-5 {code[1]!r} is not a 360X status")
        if kind == "SIU" and trigger in _APPOINTMENT_EVENTS:
            return _APPOINTMENT_EVENTS[trigger]
        raise V2Error(f"not a 360X message: MSH-9 {self.message_type!r}, "
                      f"ORC-1 {self.get('ORC', 1)!r}")

    def _referral(self) -> str:
        # An appointment message has no ORC; the referral id is in SCH-26.
        return self.get("SCH", 26) if self.message_type.startswith("SIU") else self.get("ORC", 2)

    @property
    def referral_id(self) -> str | None:
        return _component(self._referral(), 1) or None

    @property
    def referral_authority(self) -> str | None:
        """EI-3 (an OID); EI-2 (a name) when that is all the sender gave."""
        return _component(self._referral(), 3) or _component(self._referral(), 2) or None

    @property
    def order_status(self) -> str | None:
        return self.get("ORC", 5) or None

    @property
    def orderer(self) -> Provider | None:
        return Provider.read(self.get("ORC", 12))

    @property
    def sender(self) -> Party:
        return Party.read(self.get("MSH", 4))

    @property
    def receiver(self) -> Party:
        return Party.read(self.get("MSH", 6))

    @property
    def status_reason(self) -> str | None:
        """ORC-16: the words, or the code when there are no words."""
        return self.get("ORC", 16, 2) or self.get("ORC", 16, 1) or None

    @property
    def note(self) -> str | None:
        lines = [unescape(row[3]) for row in self.segments.get("NTE", []) if len(row) > 3]
        return "\n".join(filter(None, lines)) or None

    @property
    def patient_name(self) -> str:
        return f"{self.get('PID', 5, 2)} {self.get('PID', 5, 1)}".strip()

    @property
    def order_text(self) -> str:
        """OBR-31: what a request asks for, in words."""
        said = [_component(x, 2) or _component(x, 1) for x in self.get("OBR", 31).split("~")]
        return "; ".join(x for x in said if x)

    @property
    def seen_by(self) -> str | None:
        """TQ1-8 of a request: the day the patient should be seen by, or what stands there if it is not a day."""
        value = next((x for x in (v.strip().replace('""', "") for v in self.get("TQ1", 8).split("~")) if x), "")
        day = read_date(value)
        return day.iso if day else value or None

    @property
    def appointment_id(self) -> tuple[str, str] | None:
        value = self.get("SCH", 2)
        return (_component(value, 1), _component(value, 3)) if value else None

    @property
    def appointment_start(self) -> str | None:
        return to_iso(self.get("TQ1", 7))

    @property
    def appointment_end(self) -> str | None:
        return to_iso(self.get("TQ1", 8))

    @property
    def appointment_provider(self) -> Provider | None:
        return Provider.read(self.get("AIP", 3))

    def context(self) -> ReferralContext:
        """The context a *request* opens."""
        return ReferralContext(
            referral_id=self.referral_id or "", authority=self.referral_authority or "",
            placer_id=self._referral(),
            patient="|".join(self.segments["PID"][0]) if "PID" in self.segments else "",
            orderer=self.orderer, initiator=self.sender, recipient=self.receiver)


WINDOWS = {b: bytes([b]).decode("cp1252") for b in range(0x80, 0xA0) if b not in (0x81, 0x8D, 0x8F, 0x90, 0x9D)}


def decode(data: bytes) -> tuple[str, bool]:
    """(the text, whether its encoding is a guess). UTF-8, else what MSH-18 names, else what Windows programs write."""
    try:
        return data.decode("utf-8-sig"), False
    except UnicodeDecodeError:
        pass
    head = re.split(rb"[\r\n]", data, maxsplit=1)[0].split(b"|")
    named = re.fullmatch(r"8859/(\d{1,2})", head[17].split(b"~")[0].decode("latin-1").strip()) if len(head) > 17 else None
    if named and named[1] != "1":
        try:
            return data.decode(f"iso8859-{int(named[1])}"), False
        except (LookupError, UnicodeDecodeError):
            pass
    guessed = not named or named[1] != "1"
    try:
        return data.decode("cp1252"), guessed
    except UnicodeDecodeError:              # five bytes have no letter there
        return data.decode("latin-1").translate(WINDOWS), guessed


def parse(raw: str) -> V2Message:
    """Read a message. Accepts CR (the standard), LF or CRLF between segments."""
    lines = [s for s in re.split(r"[\r\n]+", raw) if s.strip()]
    if not lines or not lines[0].startswith("MSH|^~\\&"):
        raise V2Error("not an HL7 v2 message with the usual separators: no MSH segment first")
    segments: dict[str, list[list[str]]] = {}
    for line in lines:
        row = line.split("|")
        if row[0] == "MSH":
            row.insert(1, "|")           # MSH-1 is the separator itself
        segments.setdefault(row[0], []).append(row)
    msg = V2Message("", "", segments, raw)
    msg.message_type, msg.control_id = msg.get("MSH", 9), msg.get("MSH", 10)
    return msg


# --------------------------------------------------------------------------- #
# Building
# --------------------------------------------------------------------------- #
def _segment(name: str, fields: dict[int, str]) -> str:
    used = {n: v for n, v in fields.items() if v}
    return "|".join([name] + [used.get(n, "") for n in range(1, max(used) + 1)])


def _message(event: str, sender: Party, receiver: Party, segments: list[str]) -> str:
    body = [s for s in segments if s]
    charset = "" if all(s.isascii() for s in [*body, sender.hd(), receiver.hd()]) else "UNICODE UTF-8"
    now = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "+0000"
    msh = "|".join(["MSH", "^~\\&", "", sender.hd(), "", receiver.hd(), now, "",
                    EVENTS[event][0], f"ADP{uuid.uuid4().hex[:17]}", "P", "2.5.1", "", "",
                    "NE", "NE", "", charset, "", "", "360X"])
    return "\r".join([msh, *body]) + "\r"


def _check(ctx: ReferralContext) -> None:
    missing = [what for what, value in (
        ("the referral id", ctx.placer_id), ("the patient (PID)", ctx.patient)) if not value]
    if missing:
        raise V2Error("cannot build the 360X message without " + ", ".join(missing))


def _notes(notes: list[str]) -> list[str]:
    return [_segment("NTE", {1: str(i), 3: escape(n)}) for i, n in enumerate(notes, 1)]


def build_request(ctx: ReferralContext, *, reason: str, seen_by: str | None = None) -> str:
    """The referral request, sent by the practice that places it."""
    _check(ctx)
    if not ctx.orderer:
        raise V2Error("360X requires the provider who orders the referral (ORC-12)")
    if not ctx.authority:
        raise V2Error("360X requires who assigned the referral id (ORC-2)")
    ei, who = ctx.placer_id, ctx.orderer.xcn()
    return _message("request", ctx.initiator, ctx.recipient, [
        ctx.patient, _segment("ORC", {1: "NW", 2: ei, 12: who}),
        _segment("TQ1", {8: seen_by.replace("-", "")}) if seen_by else "",
        _segment("OBR", {2: ei, 4: f"57133-1^Referral note^LN^^^^^^^^^^^{LOINC_OID}",
                         16: who, 31: "^" + escape(reason)})])


def build_status(event: str, ctx: ReferralContext, *, reason: str | None = None,
                 notes: list[str] | None = None) -> str:
    """A status. The ordering provider goes in a cancellation request only, and the
    reason in a decline or a cancellation request only."""
    _check(ctx)
    asks_to_cancel = event == "cancel-request"
    if asks_to_cancel and not ctx.orderer:
        raise V2Error("360X requires the provider who ordered the referral (ORC-12)")
    sender, receiver = ((ctx.initiator, ctx.recipient) if asks_to_cancel
                        else (ctx.recipient, ctx.initiator))
    _, control, state = EVENTS[event]
    orc = {1: control, 2: ctx.placer_id, 5: state}
    if asks_to_cancel:
        orc[12] = ctx.orderer.xcn()
    if reason and event in ("decline", "cancel-request"):
        orc[16] = "^" + escape(reason)
    return _message(event, sender, receiver,
                    [ctx.patient, _segment("ORC", orc), *_notes(notes or [])])


def build_appointment(event: str, ctx: ReferralContext, *, appointment_id: tuple[str, str],
                      start: str, end: str | None = None, provider: Provider | None = None,
                      notes: list[str] | None = None) -> str:
    """Appointment booked, moved, cancelled, or not attended. `appointment_id` is the
    same (number, authority) in every message about one appointment."""
    _check(ctx)
    action = _SEGMENT_ACTION[event]
    return _message(event, ctx.recipient, ctx.initiator, [
        _segment("SCH", {2: entity(*appointment_id), 6: f"57133-1^^LN^^^^^^^^^^^{LOINC_OID}",
                         16: "^Referral Coordinator", 20: "^SYSTEM",
                         26: ctx.placer_id}),
        _segment("TQ1", {7: to_utc(start), 8: to_utc(end) if end else ""}),
        *_notes(notes or []), ctx.patient, _segment("RGS", {1: "1", 2: action}),
        _segment("AIP", {1: "1", 2: action, 3: provider.xcn()}) if provider else ""])


__all__ = ["EVENTS", "Party", "Provider", "ReferralContext", "V2Error", "V2Message",
           "build_appointment", "build_request", "build_status", "entity", "escape", "parse",
           "patient_segment", "to_iso", "to_utc", "unescape"]
