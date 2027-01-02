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
import copy
import hashlib
import json
import re
import unicodedata
from datetime import date

from . import config, cow
from .attachments import InboundAttachmentHandler
from .ccda_to_fhir import (NS, SSN_OID, UNKNOWN_TIME, _build_patient, _build_provenance, _entry, _q, _text, _urn,
                           _date, _real, _stamp, extract_observation_media, identifiers, keep_confidential, oid_system, parse_cda)
from .hl7v2 import NPI_OID, Day, Party, Provider, V2Message, _component, first_of, is_npi, to_iso, read_date, unescape
from .hl7_maps import names, table
from .xdm import XdmDocument

US_CORE = "http://hl7.org/fhir/us/core/StructureDefinition/us-core-"
TERMS = "http://terminology.hl7.org/CodeSystem/"
CDA_PRIORITY = {"R": "routine", "UR": "urgent", "A": "asap", "S": "stat", "EM": "stat"}
# ISO 639-1, the languages asked for most in US practices. Any other is carried in the sender's words.
LANGUAGES = {"am": "amharic", "ar": "arabic", "bn": "bengali", "de": "german", "el": "greek", "en": "english",
             "es": "spanish", "fa": "persian", "fr": "french", "gu": "gujarati", "he": "hebrew", "hi": "hindi",
             "ht": "haitian creole", "hy": "armenian", "it": "italian", "ja": "japanese", "km": "khmer", "ko": "korean",
             "lo": "lao", "ne": "nepali", "nl": "dutch", "pa": "punjabi", "pl": "polish", "pt": "portuguese",
             "ro": "romanian", "ru": "russian", "so": "somali", "sw": "swahili", "ta": "tamil", "te": "telugu",
             "th": "thai", "tl": "tagalog", "tr": "turkish", "uk": "ukrainian", "ur": "urdu", "vi": "vietnamese",
             "yi": "yiddish", "zh": "chinese"}
RELATIONSHIP = {"SEL": "self", "SPO": "spouse", "CHD": "child", "PAR": "parent"}
# IN1-17 says who the insured person is to the patient. Coverage.relationship says who the patient is to the
# insured person. "Child" is in neither table: senders write it both ways.
PATIENT_IS = {"SEL": "self", "SPO": "spouse", "PAR": "child", "MTH": "child", "FTH": "child"}
INSURED_IS = {k: v for k, v in names("table-hl70063-to-v3-rolecode", "v3-RoleCode").items() if k in ("SPO", "PAR", "MTH", "FTH")}
NO_KNOWN_ALLERGY = names("CF-NoKnownAllergies")         # a negated allergy with no substance
NOTHING = re.compile(r"(no|none|not|nil|nkda|nka|denies|negative|unknown|n/a)\b", re.I)
# Words about allergies in general, with no substance named. Only these may get a "no known allergy" code.
NO_ALLERGIES = re.compile(r"(nkda|nka|none|none known|(no|denies|denies any|no known|not known to have)( known)?( drug| food| medication| medicine)?"
                          r" allerg(y|ies))[\s.]*", re.I)
# IAM-17, HL7 table 0438 (C: confirmed or verified). Whatever is not known to be over is shown as an allergy.
OVER = re.compile(r"i|e|inactive|resolved|erroneous|confirmed but inactive|entered in error|73425007|413322009", re.I)
DOUBTFUL = {"U": "Unconfirmed", "P": "Pending", "S": "Suspect", "D": "Doubt raised"}
NOT_AN_ALLERGY = re.compile(r"unk|unknown|not known|n/?a|denies|denied|not asked|unable to obtain|see (note|chart)s?", re.I)
# Words that say a line is not a present fact. Such a line is never turned into a resource by itself.
NOT_NOW = re.compile(r"\b(stopped|discontinued|d/c|no longer|resolved|inactive|former|ended|denies|denied|ruled out|"
                     r"negative for|history of|family|never)\b", re.I)
# The code tables are HL7's own: see hl7_maps.py.
PROBLEM_STATUS, ALLERGY_STATUS = table("CF-ProblemStatus"), table("CF-AllergyStatus")
CONCERN_STATUS = table("CF-ConditionClinicalStatus")
SEVERITY, CRITICALITY = table("CF-Severity"), table("CF-Criticality")
ALLERGY_TYPE, ALLERGY_CATEGORY = table("CF-AllergyIntoleranceType"), table("CF-AllergyIntoleranceCategory")
MEDICATION_STATUS, MEDICATION_INTENT = table("CF-MedicationStatus"), table("CF-MedActivityMood")
V2_SEX = table("table-hl70001-to-administrative-gender")
V2_PHONE = table("table-hl70202-to-contact-point-system", "contact-point-system")
V2_PHONE_USE = table("table-hl70201-to-contact-point-use")
V2_KIND_IS_USE = table("table-hl70202-to-contact-point-system", "contact-point-use")     # a cell phone
V2_ADDRESS_USE, V2_NAME_USE = table("table-hl70190-to-address-use"), table("table-hl70200-to-name-use")
STILL_THERE = ("active", "recurrence", "relapse")
# Status, health status, age at onset, priority, severity, criticality: about a problem or an allergy, not one.
ABOUT_AN_ENTRY = {"33999-4", "11323-3", "445518008", "225773000", "SEV", "82606-5"}
TIMING_EVENTS = {"HS", "WAKE", "C", "CM", "CD", "CV", "AC", "ACM", "ACD", "ACV", "PC", "PCM", "PCD", "PCV"}   # the ones FHIR has
UNITS_OF_TIME = ("s", "min", "h", "d", "wk", "mo", "a")
READ_SEGMENTS = {"MSH", "PID", "IN1", "ORC", "TQ1", "OBR", "NTE", "DG1", "AL1"}
ABOUT_CARE = ("IAM", "OBX", "PRB", "PR1", "RXO", "RXE", "RXR", "RXC", "RXD", "RXG", "RXA")      # segments that 360X does not use in an order, about the patient's health
CLINICAL = ("Condition", "MedicationRequest", "AllergyIntolerance")
FACTS = (*CLINICAL, "Coverage", "RelatedPerson")
# What can differ between two notes that say the same about a problem, a drug or an allergy.
BESIDE_THE_FACT = ("identifier", "note", "recorder", "recordedDate", "requester", "authoredOn")
# The fields that the bridge reads. Whatever else stands in these segments is told to a person, word for word.
READ_FIELDS = {"PID": {1, 3, 5, 7, 8, 10, 11, 13, 15, 22}, "IN1": {1, 2, 3, 4, 8, 9, 12, 13, 16, 17, 18, 36, 49}, "ORC": {1, 2, 9, 12},
               "TQ1": {1, 6, 7, 8, 9, 10, 11, 14}, "OBR": {1, 2, 4, 16, 31}, "NTE": {1, 3}, "DG1": {1, 2, 3, 4}, "AL1": {1, 3, 5}}
NUMBERS_OF_A_PERSON = {("PID", n) for n in (2, 4, 18, 19, 20, 21)}     # social security, driver's license: not repeated
# The fields of an order that can hold an address or a phone of the patient, also under another person's name.
WHERE_TO_FIND_A_PATIENT = {"PID": {"addr": {11, 12, 23}, "telecom": {13, 14, 40}}, "IN1": {"addr": {5, 19, 44}, "telecom": {6, 7}}}
ONLY_THE_FIRST = {("ORC", 12): "ordering person", ("PID", 5): "name", ("PID", 11): "address", ("PID", 13): "phone number"}
NOT_CODED = "Text as the sender wrote it. The sender gave no code, and the bridge added none."


def transform_request(documents: list[XdmDocument], *, referral_id: str,
                      v2: V2Message | None = None, media_handler=None,
                      loss_notes: list[str] | None = None, told: list[str] = (), main: int | None = None,
                      order_alone: bool = False) -> dict:
    """The Bundle. What could not be carried is appended to `loss_notes`, and written on the Task.
    `told`: what the caller already has to say there. `main`: which document is the referral note, if the caller knows.
    `order_alone`: the sender sent the order as a file of its own, so that no document is missing.

    `media_handler(media, ctx)` delivers images embedded in the document (default: inline)."""
    if not documents and not order_alone:
        raise ValueError("PCC-55 came with no document: a referral in a package needs a note or a letter")
    trees = [parse_cda(d.content) if "xml" in d.mime_type else None for d in documents]
    alone = main is not None
    notes, main = [i for i, t in enumerate(trees) if t is not None], main if alone else main_note(trees)
    request = _Request(referral_id, v2, trees[main] if trees else None, documents[main] if documents else None,
                       [(trees[i], documents[i]) for i in notes if i != main], alone, order_alone)
    request.loss[:0] = told
    for i, doc in enumerate(documents):
        request.attach(doc, trees[i], main=i == main)
    bundle = request.bundle(media_handler or InboundAttachmentHandler(config.settings))
    if loss_notes is not None:
        loss_notes.extend(request.loss)
    return bundle


def says_more(v2: V2Message) -> bool:
    """Whether the order itself says something about the patient's health beside the reason."""
    return bool(any(any(_allergies_in(r)) for r in v2.segments.get("AL1", [])) or any(_all_of(x) for r in v2.segments.get("DG1", []) for x in r[3:5])
                or any(name in v2.segments for name in ABOUT_CARE))


def _allergies_in(row: list[str]) -> tuple[list[str], list[str]]:
    """(the allergies that an AL1 or IAM names in words, what can not be read as one). Each repetition that holds anything is in one of the two."""
    names, unread = [], []
    said = row[3] if len(row) > 3 else ""
    if row[0] == "IAM" and not _all_of(said) and len(row) > 10:
        said = row[10]                      # only the group, such as "Penicillins"
    for cwe in said.split("~"):
        code, name, _, local_code, local = (_part([cwe], 0, n).strip().replace('""', "") for n in range(1, 6))
        words = [name, local, _part([cwe], 0, 9).strip(), *(c for c in (code, local_code) if re.fullmatch(r"\D*[A-Za-z]{3}\D*", c))]
        what = next((w for w in words if w and re.search(r"\D", w) and not NOT_AN_ALLERGY.fullmatch(w.strip(" ."))), None)
        if what or _all_of(cwe):
            (names if what else unread).append(what or _all_of(cwe))
    if not names and not unread and any(_all_of(x) for x in row[4:14]):      # a reaction or a remark, and not to what
        unread.append("no name")
    return names, unread


def main_note(trees: list) -> int:
    """Which file is the referral note: the newest C-CDA that calls itself one, else the first with sections, else the first, else the first file."""
    notes = [i for i, t in enumerate(trees) if t is not None]
    with_sections = [i for i in notes if trees[i].find("v3:component/v3:structuredBody", NS) is not None]
    named = [i for i in with_sections if trees[i].find(f"v3:code[@code='{config.DOC_REFERRAL_NOTE}']", NS) is not None]
    return max(named, key=lambda i: _date(trees[i].find("v3:effectiveTime", NS)) or "", default=(with_sections or notes or [0])[0])


def who_asks_whom(root) -> tuple:
    """(author, recipient) of a document that has no order to say it. A device can stand first as an author, and one who only
    gets a copy (TRC) as a recipient. If no author is a person, it is the first one with an organization."""
    authors = root.findall("v3:author/v3:assignedAuthor", NS)
    recipients = [r for r in root.findall("v3:informationRecipient", NS) if r.get("typeCode") != "TRC"]
    return (next((a for a in authors if a.find("v3:assignedPerson", NS) is not None),
                 next((a for a in authors if a.find("v3:representedOrganization", NS) is not None), None)),
            next((r.find("v3:intendedRecipient", NS) for r in recipients), None))


class _Request:
    def __init__(self, referral_id: str, v2: V2Message | None, root, document: XdmDocument | None,
                 others: list[tuple] = (), alone: bool = False, order_alone: bool = False):
        self.referral_id, self.v2, self.root, self.alone, self.order_alone = referral_id, v2, root, alone, order_alone
        self.entries: list[dict] = []
        self.loss: list[str] = []           # for people: what is not in a structured field
        self.notes: list[str] = []          # ServiceRequest.note: the sender's own text
        self.reasons: list[dict] = []
        self.support: list[dict] = []
        self.conditions: list[dict] = []
        self.insurance: list[dict] = []
        self.medications: list[str] = []    # what the patient takes now
        self.planned: list[dict] = []       # procedures in the plan section
        self.documents: list[str] = []
        self.noted = False                  # the note says something about how soon
        self._confidential([t for t in (root, *(o[0] for o in others)) if t is not None])
        v2 = self.v2
        self._flag()
        self.ordered = self._ordered()
        self.written = (_time(root.find("v3:effectiveTime", NS)) if root is not None else None
                        ) or _stamp(v2.get("MSH", 7) if v2 else "")
        # The day it was written, to tell what is over. A time without a zone still has a day.
        self.day = (_date(root.find("v3:effectiveTime", NS)) if root is not None else None) or (
            to_iso(v2.get("MSH", 7)[:8]) if v2 else None) or date.today().isoformat()
        if others:                          # what was over when the newest note was written is over
            self.day = max([self.day, *filter(None, (_date(t.find("v3:effectiveTime", NS)) for t, _ in others))])
        self.further = False                # reading another note than the referral note
        self.sr_url = _urn()                # known now, so that the rest can point to it
        self.parents = {child: el for el in root.iter() for child in el} if root is not None else {}
        self.recorders: dict[tuple, str | None] = {}
        self.by_url: dict[str, dict] = {}
        self.source: dict[str, str] = {}    # a fact -> the note it is from, if there are several
        self.organizations: dict[str, str] = {}     # name -> the first one with it
        self.named: dict[tuple, object] = {}    # a person's number -> where the document gives the name
        for tag in ("assignedEntity", "assignedAuthor"):
            for el in root.iter(_q(tag)) if root is not None else ():
                if el.find("v3:assignedPerson/v3:name", NS) is not None:
                    self.named |= {number: el for number in _numbers(el)}
        self.patient = self.add(self._patient())
        self._people()
        self._coverage()
        self.roots = [root] if root is not None else []
        self.lists: list[tuple] = []        # with several notes: what each lists as taken, its time and name
        self.signed: dict = {}              # another note -> who wrote it, and when
        self.told_by: list[tuple] = []      # another note's author, and the facts in it
        if root is not None:
            self._sections()
        if others:
            self._all_notes(root, document, others)
        for urls, written, title in self.lists or [(self.medications, self.written, "")]:
            if urls:
                listed = cow.build_medication_list(referral_id, self.patient, urls)
                listed |= ({"date": written} if written else {}) | ({"note": [{"text": f"From {title}."}]} if title else {})
                self.support.append(_ref(self.add(listed)))
        if v2:
            self._rest_of_the_order(v2)
        if order_alone:
            self._only_in_the_order(v2)

    def _confidential(self, roots: list) -> None:
        """What a note marks as confidential does not come back through the order. The order can write it in another way:
        so nothing is compared, and no field that can hold it is read or repeated."""
        self.private = keep_confidential(roots, self.loss)
        if not self.v2 or not self.private:
            return
        hidden = {name: set().union(*(fields[kind] for kind in self.private)) for name, fields in WHERE_TO_FIND_A_PATIENT.items()}
        segments = {name: [["" if n in hidden.get(name, ()) else x for n, x in enumerate(row)] for row in rows] for name, rows in self.v2.segments.items()}
        gone = [f"{name}-{n}" for name in hidden for n in sorted(hidden[name]) if any(n < len(row) and _all_of(row[n]) for row in self.v2.segments.get(name, []))]
        if gone:
            self.loss.append(f"Not read in the order, because a note marks an address or a phone of the patient as confidential and these fields could repeat it: {', '.join(gone)}. Ask the practice.")
        self.v2 = copy.copy(self.v2)
        self.v2.segments = segments

    def _rest_of_the_order(self, v2: V2Message) -> None:
        """What the order says outside the segments 360X uses. Kept as text: it can be clinical."""
        rows = lambda name: v2.segments.get(name, [])
        words = lambda row, n: _part(row, n, 2) or _part(row, n, 1)
        said = [f"Diagnosis: {words(r, 3) or _part(r, 4, 1)}" for r in rows("DG1")]
        said += [f"Allergy: {', '.join(sum(_allergies_in(r), []))}" + (f" ({_as_read(r[5])})" if len(r) > 5 and _as_read(r[5]) else "") for r in rows("AL1")]
        if not self.order_alone:            # without a document, it is among the allergies
            for r in rows("IAM"):
                status = [_part(r, 17, n).strip() for n in (1, 2, 5)]
                over = _part(r, 6, 1).strip().upper() == "D" or any(OVER.fullmatch(x) for x in status)
                doubt = next((DOUBTFUL[x.upper()] for x in status if x.upper() in DOUBTFUL), "")
                hard = _as_read(r[4]) if len(r) > 4 else ""
                more = "; ".join(x for x in (_as_read(r[5]) if len(r) > 5 else "", hard and f"severity: {hard}",
                                             "the order marks it as deleted or not active" if over else "", doubt and f"the order says: {doubt}") if x)
                names, unread = _allergies_in(r)
                said.append(f"Allergy: {', '.join(names + [x for x in unread if x != 'no name']) or 'sent without a name'}" + (f" ({more})" if more else ""))
        if v2.note:
            said.insert(0, v2.note)
        if said:
            self._note("In the order", "\n".join(said))
            self.loss.append("The order carries notes, diagnoses or allergies of its own: carried as text in the note.")
        service = v2.get("OBR", 4)
        if service and _component(service, 1) != config.DOC_REFERRAL_NOTE and _as_read(service):
            self._note("The service in the order", _as_read(service))
            self.loss.append(f"The order names a service: \"{_as_read(service)}\". It is passed on as text.")
        left = []
        for name, read in READ_FIELDS.items():
            for row in rows(name)[:1] if name in ("PID", "ORC", "TQ1", "OBR") else rows(name):
                left += [f"{name}-{n}" + (" (a number, not repeated here)" if (name, n) in NUMBERS_OF_A_PERSON else f": {_all_of(x)}")
                         for n, x in enumerate(row) if n and n not in read and _all_of(x)]
        if not self.order_alone:
            left += [f"IAM-{n}" + (f": {_all_of(x)}" if 8 <= n <= 13 else " (not repeated here)") for row in rows("IAM")
                     for n, x in enumerate(row) if n >= 7 and n != 17 and _all_of(x)]
        if left:
            self.loss.append(f"The order says more that the bridge does not read: {'; '.join(left)}.")
        for number, row in enumerate(rows("IN1"), 1):
            more = [f"IN1-{n}: {_all_of(x)}" for n, x in enumerate(row) if n in READ_FIELDS["IN1"] and "~" in x and _all_of(x.split("~", 1)[1])]
            if more:
                self.loss.append(f"Insurance {number}: a field has more than one value. Only the first is read ({'; '.join(more)}).")
        for (name, n), what in ONLY_THE_FIRST.items():
            if len(said := [x for x in v2.get(name, n).split("~") if _all_of(x)]) > 1:
                self.loss.append(f"The order gives more than one {what}. Only the first is read. The others: {'; '.join(map(_all_of, said[1:]))}.")
        for cx in v2.get("PID", 3).split("~"):
            if _part([cx], 0, 1) and not (_part([cx], 0, 4).split("&") + [""])[1]:
                self.loss.append(f"A patient number in the order does not say who gave it with an OID: not carried ({_all_of(cx)}).")
        coded = [x for x in v2.get("OBR", 31).split("~") if _component(x, 1) and _component(x, 2)]
        if coded:
            self.loss.append(f"The reason in the order has a code: {_all_of('~'.join(coded))}. Only its words are carried.")
        for name in ("PID", "ORC", "OBR"):
            if len(rows(name)) > 1:
                self.loss.append(f"The order has more than one {name} segment. Only the first is read.")
        unread = sorted(set(v2.segments) - READ_SEGMENTS - set(ABOUT_CARE if self.order_alone else ("IAM",)))
        if unread:
            self.loss.append(f"Parts of the order that the bridge does not read: {', '.join(unread)}.")

    def _only_in_the_order(self, v2: V2Message) -> None:
        """No document came, so the order can be the only place where something stands. An allergy has to be seen as one: in words, without a
        code. Segments about care are quoted. Others, such as those of an insured person, can hold private numbers: they are only named."""
        shown = set()
        for row in v2.segments.get("AL1", []) + v2.segments.get("IAM", []):       # the two have the same first fields
            names, unread = _allergies_in(row)
            reaction = _as_read(row[5]) if len(row) > 5 else ""
            status = [_part(row, 17, n).strip() for n in (1, 2, 5)] if row[0] == "IAM" else []
            doubt = next((DOUBTFUL[x.upper()] for x in status if x.upper() in DOUBTFUL), "")
            if row[0] == "IAM" and (_part(row, 6, 1).strip().upper() == "D" or any(OVER.fullmatch(x) for x in status)):
                self.loss.append(f"The order lists an allergy as deleted or not active: \"{', '.join(names + unread)}\". It is in the notes only.")
                continue
            for what in names:
                if NO_ALLERGIES.fullmatch(what.strip(" .")) and not what.lower().startswith("no known"):
                    of = "drug " if re.search("nkda|drug|medic", what, re.I) else "food " if re.search("food", what, re.I) else ""
                    text = f"No known {of}allergies (the order says: {what})"
                else:
                    more = "; ".join(x for x in (reaction, f"the order says: {doubt}" if doubt else "") if x)
                    text = what + (f" ({more})" if more else "")
                if text.casefold() not in shown:
                    shown.add(text.casefold())
                    self._allergy(None, None, text)
                    if doubt:
                        self.entries[-1]["resource"]["verificationStatus"] = _code(TERMS + "allergyintolerance-verification", "unconfirmed")
            if unread:
                self.loss.append(f"The order names an allergy in a way that the bridge can not read: \"{', '.join(unread)}\". Ask the practice which one.")
        said = []
        for name in ABOUT_CARE:
            for row in v2.segments.get(name, []):
                row, file = row[1:] if name != "IAM" else [row[n] for n in (*range(3, 14), 17) if len(row) > n], False      # not who reported it
                if name == "OBX" and (_part(row, 1, 1) in ("ED", "RP") or len(row) > 4 and re.search(r"\^(Base64|Hex)\^", row[4], re.I)):
                    row[4:5], file = [], True
                kept = [re.sub(r"[A-Za-z0-9+/]{200,}={0,2}", " (a file) ", x) for x in row]
                if file or kept != row:
                    self.loss.append(f"The order holds a file ({name}) that the bridge did not read and does not pass on. Ask the practice for it.")
                words = "; ".join(x for x in map(_all_of, kept) if x)
                said += [f"{name}: {words}"] if words else []
        if said:
            self._note("Other parts of the order, as sent", "\n".join(said))

    def _flag(self) -> None:
        """TQ1-9 of the order. 360X: such words mean different things to different practices, so the sender turns them
        into a date (TQ1-8). The date counts. The flag is passed on as written, and is never read as a priority."""
        rows = self.v2.segments.get("TQ1", []) if self.v2 else []
        field = lambda row, n: _as_read(row[n]) if len(row) > n else ""
        for row in rows[:1]:
            flag, date = field(row, 9), row[8] if len(row) > 8 else ""
            if flag:
                self._note("Priority flag in the order", flag)
                self.loss.append(f"The order has a priority flag: \"{flag}\". It is passed on as written, not read as a priority.")
            self._day("The date to be seen by", next((x for x in date.split("~") if x.strip(' "')), ""), report=False)
            if self._see_by() and ("~" in date or len(date.strip()) > 8 and re.match(r"\s*\d{8}\d", date)):
                self.loss.append(f"The date to be seen by is \"{field(row, 8)}\" in the order. Only the first day is carried.")
            for n, what in ((6, "how long it is valid"), (7, "a first date"), (10, "a condition"), (11, "an instruction"),
                            (14, "a number of visits")):
                if field(row, n):
                    self._note(f"The order gives {what}", field(row, n))
                    self.loss.append(f"The order gives {what}: \"{field(row, n)}\". It is passed on as text.")
        for row in rows[1:]:
            said = "; ".join(x for x in (field(row, n) for n in (6, 7, 8, 9, 10, 11, 14)) if x)
            self.loss.append(f"The order has more than one timing segment (TQ1). 360X allows one, so this one is not read: \"{said}\".")

    def _day(self, what: str, said: str, *, partial: bool = False, birth: bool = False, report: bool = True) -> Day | None:
        """A date of the order. A person is told how it was read, unless it is in HL7's form or ISO's."""
        said = said.strip().replace('""', "")
        day = read_date(said, partial=partial, birth=birth)
        if day and day.us:
            self.loss.append(f"{what} is written \"{said}\", not in HL7's form. It is read as {day.iso}, with the month first.")
        if day and day.rest:
            self.loss.append(f"{what} is written \"{said}\". Only the day is read: {day.iso}.")
        if day and not day.weekday_fits:
            self.loss.append(f"{what}: the weekday does not fit the date \"{said}\". Check the day with the sender.")
            self._note(what, f"{said} (the weekday does not fit the date)")
        if said and not day and report:
            self.loss.append(f"{what} can not be read: \"{said}\".")
        return day

    def _see_by(self) -> str | None:
        """The day to be seen by, if the order has one that exists."""
        day = read_date(self.v2.seen_by or "") if self.v2 else None
        return day.iso if day else None

    def _ordered(self) -> str | None:
        """ORC-9: when the order was placed. Without a zone of its own it has that of the message (360X's field guide)."""
        said = self.v2.get("ORC", 9, 1).strip().replace('""', "") if self.v2 else ""
        if not said:
            return None
        own, message = (re.search(r"[+-]\d{4}$", x.strip()) for x in (said, self.v2.get("MSH", 7)))
        when = _stamp(said if own or not message else said + message[0])
        if when:
            return when
        day = self._day("The time of the order", said)
        if day and day.more:
            why = "can not be read, or is not precise enough" if own or message else "has no time zone"
            self.loss.append(f"The time of the order {why}: \"{said}\". Only the day is carried.")
        return day.iso if day else None

    def add(self, resource: dict) -> str:
        self.entries.append(_entry("POST", resource["resourceType"], resource))
        self.by_url[resource["_fullUrl"]] = self.entries[-1]["resource"]
        if resource["resourceType"] == "Organization":
            self.organizations.setdefault(resource["name"], resource["_fullUrl"])
        return resource["_fullUrl"]

    # ------------------------------------------------------------------ people
    def _patient(self) -> dict:
        role = self.root.find(".//v3:recordTarget/v3:patientRole", NS) if self.root is not None else None
        patient = _build_patient(role)
        if self.v2 and "PID" in self.v2.segments:
            order = _patient_from_pid(self.v2)
            self._language(order, patient)
            self._day("The patient's date of birth in the order", self.v2.get("PID", 7, 1), partial=True, birth=True)
            if self.root is not None:               # a letter names nobody that the bridge can read
                self.loss += check_patient(patient, order, "the order and the document")
            if len(order.get("birthDate", "")) > len(patient.get("birthDate", "")) > 0:
                patient["birthDate"] = order["birthDate"]       # the same date, more exact
            known = {i["system"] for i in patient.get("identifier", [])}
            patient.setdefault("identifier", []).extend(
                i for i in order.pop("identifier", []) if i["system"] not in known)
            for key, what in (("address", "address"), ("telecom", "phone or email")):
                new = [x for x in order.get(key, []) if patient.get(key) and not _is_among(x, [y for y in patient[key] if y.get("use") != "old" and not _is_over(y, self.day)])]
                if new:
                    self.loss.append(f"The order gives another {what} than the note: {'; '.join(' '.join(_words_in(x)) for x in new)}. The note's is carried.")
            for key, value in order.items():
                patient.setdefault(key, value)
        if not patient.get("name"):
            raise ValueError("neither the order nor the document names the patient")
        if not {"family", "given"} & set(patient["name"][0]):
            del patient["meta"]             # US Core wants a family or given name; splitting one is a guess
        patient.setdefault("gender", "unknown")
        self._background(patient, _background(self.root) if self.root is not None else {}, "note")
        self._background(patient, _background_in_order(self.v2) if self.v2 else {}, "order")
        self.born = patient.get("birthDate", "")      # as it came: further documents are compared with it
        if "birthDate" in patient and not _whole(patient["birthDate"]):
            self.loss.append(f"The patient's date of birth in the document can not be read: \"{patient.pop('birthDate')}\".")
        return patient

    def _background(self, patient: dict, said: dict, where: str) -> None:
        """Race, ethnicity and birth sex, when the sender gives them. The first document that does is followed."""
        mine = patient.get("extension", [])
        for kind, extension in said.items():
            there = next((x for x in mine if x["url"] == extension["url"]), None)
            if there is None:
                mine.append(extension)
            elif _said_codes(there) != _said_codes(extension):
                self.loss.append(f"The {where} says something else about the patient's {kind} than what is carried. Read both.")
        if mine:
            patient["extension"] = mine

    def _language(self, order: dict, patient: dict) -> None:
        """PID-15. A code only if the sender says that it is one of ISO 639, and it is: many systems have their own."""
        first, *more = [x for x in self.v2.get("PID", 15).split("~") if _as_read(x)] or [""]
        code, name, system, *other = (_part([first], 0, n).strip().replace('""', "") for n in range(1, 7))
        if not code and not name:
            code, name, system = other          # the alternate code stands alone
        if not code and not name:
            return
        if more:
            self.loss.append(f"The order names more than one language. Only the first is read: \"{_as_read(first)}\".")
        iso = code.lower() if re.match(r"ISO[\s-]*639", system, re.I) and code.lower() in LANGUAGES else None
        if name and iso and LANGUAGES[iso] != name.casefold():
            iso = None                          # the name is another language, or one that the bridge does not know
        known = [c["language"] for c in patient.get("communication", [])]
        if known:
            codes = {x["code"].lower().split("-")[0] for k in known for x in k.get("coding", [])}
            if (name.casefold() not in {LANGUAGES.get(c) for c in codes}) if name else (code.lower() not in codes):
                self.loss.append(f"The order may give another language than the note: \"{_as_read(first)}\". The note's is carried.")
            return
        language = {"text": name or code}
        if iso:
            language["coding"] = [{"system": "urn:ietf:bcp:47", "code": iso}]
        else:
            self.loss.append(f"The patient's language is carried as the sender wrote it, without a code: \"{name or code}\".")
        order["communication"] = [{"language": language}]

    def _people(self) -> None:
        find = lambda path: self.root.find(path, NS) if self.root is not None else None
        orderer = self.v2.orderer if self.v2 else None
        sender, receiver = (self.v2.sender, self.v2.receiver) if self.v2 else (Party(), Party())
        wrote, reads = (find(".//v3:author/v3:assignedAuthor"), find(".//v3:informationRecipient/v3:intendedRecipient")
                        ) if not self.alone else who_asks_whom(self.root)
        author = _read_person(wrote, "assignedPerson", "representedOrganization")
        if orderer and orderer.other_id:
            self.loss.append(f"The number of {orderer.display() or 'the orderer'} ({orderer.other_id}) is not a US NPI: not carried."
                             if not _social_security(self.v2.get("ORC", 12)) and not _social_security(self.v2.get("OBR", 16)) else
                             f"The number of {orderer.display() or 'the orderer'} is a social security number: not carried.")
        # The author wrote the note; who orders the referral is in the order (ORC-12). The two are one
        # person only when nothing says otherwise: a number is never lent to somebody else.
        wrote, asks = author["name"].get("family", ""), orderer.family if orderer else ""
        same = not orderer or (author["npi"] == orderer.npi if author["npi"] and orderer.npi else
                               not wrote or not asks or wrote.casefold() == asks.casefold())
        self.author, org = self._person(author, orderer if same else None, sender)
        self.requester, self.practice = (self.author, org) if same else self._person(
            _read_person(None, "", ""), orderer, sender)
        reader = _read_person(reads, "informationRecipient", "receivedOrganization")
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
            if org.get("npi") and is_npi(org["npi"]):
                res.setdefault("identifier", []).append({"system": config.SYS_NPI, "value": org["npi"]})
            elif org.get("npi"):
                self.loss.append(f"{org['npi']} is not a valid NPI (its check digit is wrong): not carried.")
            org_url = self.add(res | org["contact"])
        npi, name = who["npi"] or (xcn.npi if xcn else ""), who["name"]
        if npi and not is_npi(npi):
            self.loss.append(f"{npi} is not a valid NPI (its check digit is wrong): not carried.")
            npi = ""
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
            get = lambda f, c=1: _part(row, f, c).replace('""', "")      # HL7's mark for "empty"
            left = [f"IN1-{f}: {_all_of(row[f])}" for f, read in ((2, (1, 2, 3)), (9, (1,))) if len(row) > f
                    and any(_all_of(x) for c, x in enumerate(first_of(row[f]).split("^"), 1) if c not in read)]
            if left:
                self.loss.append(f"Insurance {n}: the order says more than is carried ({'; '.join(left)}).")
            payer_id = {}
            if get(3):
                authority = get(3, 4).split("&")
                payer_id = {"value": get(3)}
                if len(authority) > 1 and authority[1]:
                    payer_id["system"] = oid_system(authority[1])
                if get(3, 5):
                    payer_id["type"] = {"coding": [{"system": TERMS + "v2-0203", "code": get(3, 5)}]}
            relation, said = get(17).strip().upper().replace('""', ""), (get(17, 2) or get(17)).strip().replace('""', "")
            own = relation in ("SEL", "18") or said.casefold() == "self"
            if (relation or said) and not own and relation not in PATIENT_IS:
                self.loss.append(f"Insurance {n}: the order gives the relationship as \"{said}\", without saying who is "
                                 "whose. Kept as the sender wrote it, without a code.")
            for f in (36, 49):
                if _social_security(row[f] if f < len(row) else ""):
                    row = [*row[:f], "", *row[f + 1:]]
                    self.loss.append(f"Insurance {n}: the member's number is a social security number: not carried.")
            subscriber = self._insured(row, own, relation, said, n)
            self._add_coverage(n, payer=get(4), payer_id=payer_id, plan=get(2, 2), plan_number=get(2),
                               member=get(36) or get(49), group=get(8), group_name=get(9), start=self._covered("start", get(12), n),
                               end=self._covered("end", get(13), n), relationship="self" if own else PATIENT_IS.get(relation),
                               relationship_text=said, subscriber=subscriber)

    def _covered(self, which: str, said: str, n: int) -> str | None:
        """The first or last day of the coverage (IN1-12, 13)."""
        what = f"Insurance {n}: the {which} of the coverage"
        day = self._day(what, said, partial=True)
        if day and day.more:
            self.loss.append(f"{what} has a time: \"{said}\". Only the day is carried.")
        return day.iso if day else None

    def _insured(self, row: list[str], own: bool, relation: str, said: str, n: int) -> dict | None:
        """The insured person (IN1-16, 18), if that is not the patient. HL7 v2 to FHIR: `subscriber(RelatedPerson)`."""
        name, when = _name_from_v2(row, 16), _part(row, 18, 1).replace('""', "")
        day = self._day(f"Insurance {n}: the insured person's date of birth", when, partial=True, birth=True, report=False)
        born = day.iso if day else None
        patient = self.by_url[self.patient]
        same_name = not name or _is_named(patient, name)
        known = patient.get("birthDate")
        same_day = bool(born and known and _same_day(born, known))
        if own:
            if not same_name or born and known and not same_day:
                self.loss.append(f"Insurance {n} is the patient's own, and gives the insured person as "
                                 f"{' '.join(x for x in (name and name['text'], when) if x)}. Check this with the sender.")
            return None
        if when and not born:
            self.loss.append(f"Insurance {n}: the insured person's date of birth is not a date: \"{when}\".")
        if name and same_name and same_day:
            self.loss.append(f"Insurance {n} names the patient as the insured person"
                             + (f", with the relationship \"{said}\"" if said else "") + ". Check this with the sender.")
            return None
        left = [what for what, there in (("date of birth", born and not (name and said)), ("address", _part(row, 19, 1).replace('""', "")),
                                         ("sex", _part(row, 43, 1).replace('""', ""))) if there]
        if left:
            self.loss.append(f"Insurance {n}: of the insured person, in the original order only: {', '.join(left)}.")
        if not name:
            return None
        if not said:
            self.loss.append(f"Insurance {n} names {name['text']} as the insured person, and does not say who that is to "
                             "the patient.")
            return {"display": name["text"]}
        code = {"coding": [{"system": TERMS + "v3-RoleCode", "code": INSURED_IS[relation][0],
                            "display": INSURED_IS[relation][1]}]} if relation in INSURED_IS else {"text": said}
        return {"person": {"resourceType": "RelatedPerson", "_fullUrl": _urn(),
                           "meta": {"profile": [US_CORE + "relatedperson"]}, "active": True, "patient": _ref(self.patient),
                           "relationship": [code], "name": [name]} | ({"birthDate": born} if born else {})}

    def _person_once(self, person: dict) -> str:
        """Two insurances of the same person name one person."""
        facts = lambda r: [r.get(k) for k in ("name", "birthDate", "relationship")]
        return next((url for url, r in self.by_url.items() if r["resourceType"] == "RelatedPerson" and facts(r) == facts(person)),
                    None) or self.add(person)

    def _add_coverage(self, n: int, *, payer="", payer_id=None, plan="", plan_number="", member="", group="", group_name="",
                      start=None, end=None, relationship=None, relationship_text="", subscriber=None) -> None:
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
        elif subscriber:
            cov["subscriber"] = _ref(self._person_once(subscriber["person"])) if "person" in subscriber else subscriber
        period = {k: v for k, v in (("start", start), ("end", end)) if v}
        if period:
            cov["period"] = period
        # FHIR wants a value: the number, or the name if there is no number. A number is not repeated as a name.
        classes = [{"type": {"coding": [{"system": TERMS + "coverage-class", "code": kind}]}, "value": number or name}
                   | ({"name": name} if name else {})
                   for kind, number, name in (("group", group, group_name), ("plan", plan_number, plan)) if number or name]
        if classes:
            cov["class"] = classes
        self.insurance.append(_ref(self.add(cov)))

    # ------------------------------------------------------------ the document
    def _sections(self) -> None:
        for section in self.root.findall(".//v3:structuredBody//v3:section", NS):       # nested ones too
            code = section.find("v3:code", NS)
            kind = config.SECTION_LOINC.get(code.get("code") if code is not None else None)
            title = _text(section.find("v3:title", NS)) or (code.get("displayName") if code is not None else "") or "Section"
            words = _Narrative(section)
            if kind == "problems":
                self._clinical("problems", title, words, self._facts(section, title), self._condition)
            elif kind == "medications":
                self._clinical("medications", title, words, _outer(section, "substanceAdministration"), self._medication)
            elif kind == "allergies":
                self._clinical("allergies", title, words, self._facts(section, title), self._allergy)
            elif kind == "reason_for_referral":
                self._reason(section, words, title)
            else:
                if kind == "plan_of_treatment":
                    self.planned += [c for c in (_concept(p, words) for p in
                                                 section.findall("v3:entry//v3:procedure/v3:code", NS)) if c]
                elif kind == "payers" and not self.insurance:
                    self._coverage_from_text(words.text)
                elif kind != "payers" and section.find("v3:entry", NS) is not None:
                    self.loss.append(f"Section '{title}' has structured entries; its text is carried as a "
                                     "note, and the entries are in the original document only.")
                self._note(title, words.text)

    def _note(self, title: str, text: str) -> None:
        if text:
            self.notes.append(f"{title}\n{text}")

    def _reason(self, section, words: "_Narrative", words_title: str) -> None:
        # A word such as "urgent" is no priority: 360X says to turn it into a date, and only the sender can.
        stated = re.search(r"^\s*priority:\s*(\S.*)$", words.text, re.I | re.M)
        coded = section.find("v3:entry//v3:priorityCode", NS)
        said = [stated[1].strip()] if stated else []
        if coded is not None and not coded.get("nullFlavor"):
            code = (coded.get("code") or "").upper()
            said.insert(0, coded.get("displayName") or _text(coded) or CDA_PRIORITY.get(code) or code)
        said = [x for x in said if x]
        if said:
            self.noted = True
            self.loss.append(f"The note says how soon in words: \"{said[0]}\". It is not carried as a priority: in 360X the date to be seen by says how urgent it is.")
        if words.text and (self.reasons or self.further):
            self._note(words_title, words.text)     # another note's reason is not this referral's
        elif words.text:
            self.reasons.append({"text": words.text})

    def _clinical(self, what: str, title: str, words: "_Narrative", found: list, build) -> None:
        """One resource for each entry; without entries, one for each line of the text."""
        lines = [line for key, line in words.lines if key not in words.headers]
        uncoded: list[str] = []
        if found:
            for entry in found:
                before, words.touched = len(self.entries), {}
                built = build(entry, words)
                if built and not built.get("coding"):
                    uncoded.append(built["text"])
                self._beside(title, words, self.entries[before]["resource"] if len(self.entries) > before else None)
            # Anything in the text that no entry accounts for is kept as text.
            if any(key not in words.used and key not in words.headers for key, _ in words.lines):
                self._note(title, words.text)
        elif what != "medications" and self.only_about:
            self.loss.append(f"Section '{title}' has no entry that is a problem or an allergy itself: its text is carried as a note only. Read it.")
            self._note(title, words.text)
        else:
            # "None" or "denies ..." is not a problem or a medication. An allergy record can say it.
            said = [x for x in lines if NOTHING.match(x) and what == "allergies"
                    or not NOTHING.match(x) and not NOT_NOW.search(x)]
            uncoded = [build(None, words, line)["text"] for line in said]
            if len(said) < len(lines) or words.headers:
                self._note(title, words.text)
            past = [x for x in lines if x not in said and not NOTHING.match(x)]
            if past:
                self.loss.append(f"Lines that may not be a present fact, carried in the note only: {what} ({'; '.join(past)}).")
        if uncoded:
            self.loss.append(f"Not coded by the sender, carried as text: {what} ({'; '.join(uncoded)}).")

    def _beside(self, title: str, words: "_Narrative", resource: dict | None) -> None:
        """An entry often points to one cell of a table row. The rest of the row (dose, reaction,
        "STOPPED") belongs to the same fact, so it goes on the same resource."""
        for key, text in words.touched.items():
            row = words.row(key)
            if row == text:
                continue
            row = "\n".join([*words.header_of(key), row])
            if resource is None:
                self._note(title, row)
            else:
                resource.setdefault("note", []).append({"text": f"The whole line in the sender's text: {row}"})
        said = " ".join(words.row(key) for key in words.touched)
        status = ((resource or {}).get("clinicalStatus", {}).get("coding") or [{}])[0].get("code") or (resource or {}).get("status")
        refuted = "refuted" in str((resource or {}).get("verificationStatus"))
        if status == "active" and not refuted and NOT_NOW.search(said) and not NOTHING.match(said):
            self.loss.append(f"Check with the sender: the coded entry says active, the text says \"{said}\".")

    def _facts(self, section, title: str) -> list:
        """The problems or allergies, without what is only said about them (a priority, a health status)."""
        def about(o) -> bool:
            code = o.find("v3:code", NS)
            return code is not None and code.get("code") in ABOUT_AN_ENTRY
        found = _outer(section, "observation")
        rest = [_label(o) for o in found if about(o)]
        self.only_about = bool(rest) and len(rest) == len(found)    # then the text is not read line by line either
        if rest:
            self.loss.append(f"Section '{title}' has entries that are not problems or allergies but say something about one "
                             f"({'; '.join(dict.fromkeys(rest))}): in the original document only.")
        return [o for o in found if not about(o)]

    def _withdrawn(self, entry, name: str) -> bool:
        """`nullified`: the sender says that the record was a mistake."""
        around = [entry, self._concern(entry)]
        if not any(e is not None and e.find("v3:statusCode[@code='nullified']", NS) is not None for e in around):
            return False
        self.loss.append(f"{name}: the sender marked this record as a mistake (nullified). Not carried.")
        return True

    def _over(self, end) -> tuple[bool, str | None]:
        """Whether an effectiveTime/high says that it is over, and since when. In C-CDA, an unknown
        date (UNK) there says that it is over; any other nullFlavor says nothing."""
        if end is None:
            return False, None
        when = _date(end)
        if not when:
            return end.get("nullFlavor") == "UNK", None
        return when <= self.day[:len(when)], when

    # What HL7's guide says about every entry: its number, who recorded it and when, its status, comments.
    def _status(self, obs, table: dict, over: bool, name: str) -> str:
        """The status entry; without one, the status of the concern around the entry."""
        said = _inside(obs, "observation", "33999-4")
        value = said.find("v3:value", NS) if said is not None else None
        stated = table.get(value.get("code")) if value is not None else None
        if said is not None and not stated:
            self.loss.append(f"{name}: the sender's status \"{_said(value) or 'not given'}\" is not one that the bridge knows. Check with the sender.")
        if over:
            return "resolved" if not stated else "inactive" if stated in STILL_THERE else stated       # as HL7's page on problems suggests
        concern = self._concern(obs)
        state = concern.find("v3:statusCode", NS) if concern is not None else None
        state = state.get("code") if state is not None else None
        if said is None and CONCERN_STATUS.get(state) == "inactive":
            self.loss.append(f"{name}: shown as inactive, because the sender's record of it is marked \"{state}\". Check with the sender.")
            return "inactive"
        return stated or "active"

    def _concern(self, el):
        while el is not None and el.tag not in (_q("act"), _q("section")):
            el = self.parents.get(el)
        return el if el is not None and el.tag == _q("act") else None

    def _recorded(self, res: dict, entry, words: "_Narrative", name: str, read: set | None = None) -> None:
        """The entry's own number, its comments, who recorded it (the last author) and when (the first time)."""
        ids = identifiers(entry)
        if ids:
            res["identifier"] = ids
        concern = self._concern(entry)
        for text in _comments(entry, concern, words):
            res.setdefault("note", []).append({"text": f"The sender's comment: {text}"})
        more = []
        for q in (x for x in _said_true(entry) if x.tag == _q("qualifier")):       # for example: laterality, left
            parts = (_concept(q.find(f"v3:{t}", NS), None) for t in ("name", "value"))
            more.append(": ".join(p["text"] for p in parts if p))
        if any(more):
            res.setdefault("note", []).append({"text": "The sender adds: " + "; ".join(dict.fromkeys(m for m in more if m)) + "."})
        authors = entry.findall("v3:author", NS) or (concern.findall("v3:author", NS) if concern is not None else [])
        when = lambda a: (a.find("v3:time", NS).get("value") if a.find("v3:time", NS) is not None else None) or ""
        authors = sorted(authors, key=when)
        first = next((d for d in (_date(a.find("v3:time", NS)) for a in authors) if d), None)
        who = self._recorder(authors[-1].find("v3:assignedAuthor", NS)) if authors else None
        if not who and any(a.find("v3:assignedAuthor/*", NS) is not None for a in authors):
            self.loss.append(f"{name}: the sender names who recorded this in a way that the bridge cannot read. See the original document.")
        if res["resourceType"] != "MedicationRequest":
            res |= ({"recordedDate": first} if first else {}) | ({"recorder": _ref(who)} if who else {})
        elif entry.get("moodCode") == "INT":            # a prescription: its author is the prescriber
            res |= {"authoredOn": first} if first else {}
            if who:                                     # US Core allows only its own resources as requester
                res["requester" if self._resource(who).get("meta") else "recorder"] = _ref(who)
        else:                                           # a list of what is taken: its author need not be the prescriber
            if who:
                res["recorder"] = _ref(who)
            if first:
                res.setdefault("note", []).append({"text": f"Recorded by the sender on {first}."})
            self._prescribed(res, entry, set() if read is None else read)

    def _prescribed(self, res: dict, entry, read: set) -> None:
        """Who prescribed a drug on a list, and when: the author of the supply order inside the entry. Several orders, or
        a prescriber without an NPI and a name, are told in a loss note instead."""
        orders = entry.findall("v3:entryRelationship/v3:supply[@moodCode='INT']", NS)
        state = orders[0].find("v3:statusCode", NS) if len(orders) == 1 and not _negated(orders[0]) else None
        if state is None or state.get("code") not in ("active", "completed") or len(orders[0].findall("v3:author", NS)) != 1:
            return
        who = self._recorder(orders[0].find("v3:author/v3:assignedAuthor", NS))
        if not who or not self._resource(who).get("meta"):
            return
        res["requester"] = _ref(who)
        day = _date(orders[0].find("v3:author/v3:time", NS))
        if day:
            res["authoredOn"] = day
        if {x.tag.split("}")[-1] for x in orders[0]} <= {"templateId", "id", "statusCode", "author"}:
            read.add(orders[0])             # else the rest of the order is told in a loss note

    def _resource(self, url: str) -> dict:
        return self.by_url[url]

    def _recorder(self, el) -> str | None:
        """A clinician. An entry may give only a number, and the name elsewhere in the document."""
        if el is None:
            return None
        mine = _numbers(el)
        if el.find("v3:assignedPerson/v3:name", NS) is None:
            el = next((self.named[n] for n in mine if n in self.named), el)
        who, main = (_read_person(e, "assignedPerson", "representedOrganization") for e in
                     (el, self.root.find(".//v3:author/v3:assignedAuthor", NS)))
        npi, other = (w["npi"] if is_npi(w["npi"]) else "" for w in (who, main))
        full = lambda w: [w["name"].get(k) for k in ("family", "given", "text")]
        named = bool(who["name"] and main["name"])
        same = not named or _one_name(who["name"], main["name"]) if npi and npi == other else (
            named and full(who) == full(main) and not (npi and other))
        key = (npi, str(who["name"])) if npi else (*mine, str(who["name"]))
        if key in self.recorders:
            return self.recorders[key]
        if not who["npi"] and not who["name"]:
            url = None
        elif same:
            url = self.author
        else:
            if npi and npi == other:
                self.loss.append(f"The sender gives the number {npi} to two people. Check with the sender.")
            known = self.organizations.get(who["org"]["name"])
            if known:
                who["org"] = {"name": "", "oid": "", "contact": {}}
            url, _ = self._person(who, None, Party())
            if known and url:
                self._resource(url)["organization"] = _ref(known)
        if url:                             # the role if it meets US Core, or else the person
            role = self._resource(url)
            url = url if role.get("meta") or role["resourceType"] != "PractitionerRole" else role["practitioner"]["reference"]
            url = None if self._resource(url)["resourceType"] == "Organization" else url
        self.recorders[key] = url
        return url

    def _unread(self, entry, name: str, read: set, words: "_Narrative") -> None:
        """Whatever else the entry says is named, so that nothing disappears without a word."""
        left = []

        def walk(el):
            for link in el.findall("v3:entryRelationship", NS):
                for said in link:
                    if said.tag.split("}")[-1] not in ("act", "observation", "substanceAdministration", "supply", "procedure", "encounter", "organizer"):
                        continue
                    if said in read or _is(said, "48767-8"):
                        walk(said)
                    else:
                        # A comment is carried by itself, unless it is about something denied.
                        inside = [_label(x, words) for x in said.findall(".//v3:entryRelationship/*", NS) if _negated(said) or not _is(x, "48767-8")]
                        inside += [_said(x) for x in said.findall(".//v3:qualifier/v3:value", NS)] if _negated(said) else []
                        left.append(_label(said, words) + (f" ({', '.join(inside)})" if inside else ""))
        walk(entry)
        for path, what in (("rateQuantity", "rate"), ("maxDoseQuantity", "highest dose"), ("approachSiteCode", "place on the body"),
                           ("administrationUnitCode", "unit of the dose"), ("repeatNumber", "number of times"),
                           ("participant[@typeCode='CSM']/v3:participantRole[@classCode='MANU']/v3:playingEntity/v3:code", "mixed with")):
            el = entry.find(f"v3:{path}", NS) if what != "mixed with" or entry.tag == _q("substanceAdministration") else None
            if el is not None and not el.get("nullFlavor"):
                said = " ".join(x for x in (el.get("displayName") or el.get("code") or el.get("value"), el.get("unit")) if x)
                left.append(f"{what}: {said}" if said else what)
        if left:
            self.loss.append(f"{name}: the entry says more that the bridge does not read ({'; '.join(dict.fromkeys(left))}). See the original document.")

    def _condition(self, obs, words: "_Narrative", line: str = "") -> dict | None:
        code = {"text": line} if obs is None else _concept(obs.find("v3:value", NS), words, obs)
        if not code:
            return None
        status, verified, dates = "active", "confirmed", {}
        if obs is not None and self._withdrawn(obs, code["text"]):
            return None
        if obs is not None:
            sites = [x for x in (_concept(t, words) for t in obs.findall("v3:targetSiteCode", NS)) if x]
            for site in sites:
                site.pop("_names", None)
            over, high = self._over(obs.find("v3:effectiveTime/v3:high", NS))
            status = self._status(obs, PROBLEM_STATUS, over, code["text"])
            if high and status in STILL_THERE:
                self.loss.append(f"{code['text']}: the sender gives an end date that has not come yet ({high}).")
                high = None
            dates = {k: v for k, v in (("onsetDateTime", _date(obs.find("v3:effectiveTime/v3:low", NS))),
                                       ("abatementDateTime", high), ("bodySite", sites)) if v}
            if over and not high:
                dates["_abatementDateTime"] = UNKNOWN_TIME      # it is over, and the sender does not know since when
            verified = "refuted" if _negated(obs) else "confirmed"
        res = {"resourceType": "Condition", "_fullUrl": _urn(),
               "meta": {"profile": [US_CORE + "condition-problems-health-concerns"]},
               "clinicalStatus": _code(TERMS + "condition-clinical", status),
               "verificationStatus": _code(TERMS + "condition-ver-status", verified),
               "category": [_code(TERMS + "condition-category", "problem-list-item")],
               "code": code, "subject": _ref(self.patient), **dates}
        # What the patient does not have is no reason for the referral.
        (self.support if verified == "refuted" or self.further else self.conditions).append(_ref(self.add(_mark(res, code))))
        if obs is not None:
            self._recorded(self.entries[-1]["resource"], obs, words, code["text"])
            self._unread(obs, code["text"], {_inside(obs, "observation", "33999-4")}, words)
        return code

    def _medication(self, sa, words: "_Narrative", line: str = "") -> dict | None:
        code = {"text": line} if sa is None else _concept(
            sa.find(".//v3:manufacturedMaterial/v3:code", NS), words, sa) or _named(
            sa.find(".//v3:manufacturedMaterial/v3:name", NS))
        if not code:
            return None
        extra = []
        if sa is not None:
            if self._withdrawn(sa, code["text"]):
                return None
            if _negated(sa):
                self.loss.append(f"The sender states that this is not taken: {code['text']}. Not listed as a medication.")
                for text in _comments(sa, None, words):
                    self.loss.append(f"{code['text']}, not taken; the sender's comment: {text}")
                self._unread(sa, f"{code['text']}, not taken", set(), words)
                return code
            # The entry's text can be the directions. The drug keeps the name that the sender gave its code.
            drug = sa.find(".//v3:manufacturedMaterial/v3:code", NS)
            product = _named(sa.find(".//v3:manufacturedMaterial/v3:name", NS))
            named = (drug.get("displayName") or (product or {}).get("text")) if drug is not None and not words.of(drug) else None
            if named and named.lower() not in code["text"].lower():
                if code["text"] not in [c["code"] for c in code.get("coding", [])]:
                    extra.append(f"The sender's text: {code['text']}")
                code["text"] = named
                names = [n for n in code.pop("_names", []) if n.split(": ", 1)[1].lower() != named.lower()]
                if names:
                    code["_names"] = names
            if product and product["text"].lower() not in code["text"].lower():
                extra.append(f"Name of the product: {product['text']}")
        state = sa.find("v3:statusCode", NS) if sa is not None else None
        res = {"resourceType": "MedicationRequest", "_fullUrl": _urn(),
               "meta": {"profile": [US_CORE + "medicationrequest"]},
               "status": MEDICATION_STATUS.get(state.get("code"), "unknown") if state is not None and state.get("code") else "active",
               # What the patient takes, as listed by the sender. "order" is the sender's own prescription, not one placed here.
               "intent": MEDICATION_INTENT.get(sa.get("moodCode"), "plan") if sa is not None else "plan", "reportedBoolean": True,
               "medicationCodeableConcept": code, "subject": _ref(self.patient)} | ({"note": [{"text": t} for t in extra]} if extra else {})
        if res["status"] == "unknown":
            self.loss.append(f"{code['text']}: the sender's record is marked \"{state.get('code')}\". Check with the sender whether the patient takes it.")
        if sa is not None:
            over, until = self._over(_last_end(_times(sa)))
            if over and res["status"] in ("active", "unknown"):
                res["status"] = "completed"
            elif res["status"] == "completed" and not over:
                # HL7's guide: "completed" can mean that the prescription is written, not that the drug is finished.
                if until:
                    res["status"] = "active"
                self.loss.append(f"{code['text']}: the sender's record is marked \"completed\", " + (
                    f"and the drug is to be taken until {until}. Shown as active." if until else
                    "without an end date. Shown as finished, and not on the list of current medications.") + " Check with the sender.")
            how = self._dosage(sa, code["text"], words.peek(sa) or code["text"])
            read = self._told(sa, words, how, res)
            if how:
                res["dosageInstruction"] = [how]
        url = self.add(_mark(res, code))
        if sa is not None:
            self._recorded(self.entries[-1]["resource"], sa, words, code["text"], read)
            self._unread(sa, code["text"], read, words)
        if res["status"] in ("active", "on-hold", "unknown"):
            self.medications.append(url)
        else:                               # not on the list of current medications
            self.support.append(_ref(url))
        return code

    def _told(self, sa, words: "_Narrative", how: dict, res: dict) -> set:
        """What the patient was told about the drug, and what it is for. Returns the entries read."""
        read, directions = set(), []
        for link in sa.findall("v3:entryRelationship", NS):
            for said in link:
                kind = said.tag.split("}")[-1]
                if _negated(said):
                    continue
                if kind == "substanceAdministration" and _is(said, "76662-6") and _words(said, words):
                    directions.append(_words(said, words))
                elif kind == "act" and link.get("typeCode") == "SUBJ" and not _is(said, "48767-8") and _words(said, words):
                    how["patientInstruction"] = "\n".join(x for x in (how.get("patientInstruction"), _words(said, words)) if x)
                elif kind == "observation" and link.get("typeCode") == "RSON":
                    why = _concept(said.find("v3:value", NS), words, said)
                    if not why:
                        continue
                    names = why.pop("_names", None)
                    if names:
                        res.setdefault("note", []).append({"text": "The sender's names for the codes of the reason: " + "; ".join(names) + "."})
                    res.setdefault("reasonCode", []).append(why)
                else:
                    continue
                read.add(said)
        if directions:
            how["text"] = "\n".join(directions)
        needed = sa.findall("v3:precondition", NS)
        reasons = []
        for when in (n.find("v3:criterion", NS) for n in needed):
            if when is not None:
                why = _concept(when.find("v3:value", NS), words) or ({"text": _words(when, words)} if _words(when, words) else None)
                if why:
                    why.pop("_names", None)
                    reasons.append(why)
        if len(reasons) == 1:
            how["asNeededCodeableConcept"] = reasons[0]
        elif reasons:                       # FHIR has room for one: the codes of several would read as one
            how["asNeededCodeableConcept"] = {"text": "; ".join(x["text"] for x in reasons)}
        elif needed:
            how["asNeededBoolean"] = True
        return read

    def _dosage(self, sa, name: str, line: str) -> dict:
        """`line` is all that the sender wrote about the drug: it stands beside a dose, for a person to read."""
        how: dict = {}
        repeat: dict = {}
        times = _times(sa)
        starts = sorted(d for d in (_date(x.find("v3:low", NS)) for x in times) if d)
        period = {"start": starts[0] if starts else None, "end": _date(_last_end(times))}
        steps = [f"{_date(x.find('v3:low', NS)) or '?'} to {_date(x.find('v3:high', NS)) or '?'}" for x in _stretches(times)]
        if len(steps) > 1:
            self.loss.append(f"{name}: the sender gives several stretches of time ({'; '.join(steps)}). Carried as one, from the first to the last.")
        if any(period.values()):
            repeat["boundsPeriod"] = {k: v for k, v in period.items() if v}
        for when in times:
            every, event, offset = (when.find(f"v3:{t}", NS) for t in ("period", "event", "offset"))
            if every is not None and not every.get("nullFlavor"):
                least, most = (every, None) if every.get("value") else (every.find("v3:low", NS), every.find("v3:high", NS))
                size = lambda x: (_number(x.get("value")) if x is not None and x.get("unit") in UNITS_OF_TIME else None)
                unit = least.get("unit") if least is not None else None
                if size(least) and "period" not in repeat and (most is None or size(most) and most.get("unit") == unit):
                    repeat |= {"frequency": 1, "period": size(least), "periodUnit": unit} | ({"periodMax": size(most)} if most is not None else {})
                else:
                    said = " to ".join(f"{x.get('value')} {x.get('unit') or ''}".strip() for x in (least, most) if x is not None and x.get("value"))
                    self.loss.append(f"{name}: the timing \"{said or 'every ...'}\" could not be carried. See the original document.")
            elif event is not None and event.get("code"):
                if event.get("code") in TIMING_EVENTS and offset is None:
                    repeat.setdefault("when", []).append(event.get("code"))
                else:
                    self.loss.append(f"{name}: the timing \"{event.get('code')}\" could not be carried. See the original document.")
            elif _date(when):
                how.setdefault("timing", {}).setdefault("event", []).append(_time(when) or _date(when))
        if repeat:
            how.setdefault("timing", {})["repeat"] = repeat
        route = _concept(sa.find("v3:routeCode", NS), None)
        if route:
            route.pop("_names", None)
            how["route"] = route
        dose = sa.find("v3:doseQuantity[@value]", NS)
        if dose is not None:
            amount = _number(dose.get("value"))
            if amount is None:
                self.loss.append(f"{name}: the dose \"{dose.get('value')}\" is not a number; see the original document.")
            else:
                how["text"] = line
                how["doseAndRate"] = [{"doseQuantity": _amount(dose)}]
        low, high = (sa.find(f"v3:doseQuantity/v3:{t}", NS) for t in ("low", "high"))
        for x in (low, high):
            if x is not None and x.get("value") and _number(x.get("value")) is None:
                self.loss.append(f"{name}: the dose \"{x.get('value')}\" is not a number; see the original document.")
        limits = {k: _amount(x) for k, x in (("low", low), ("high", high)) if x is not None and _number(x.get("value")) is not None}
        if limits:
            how["text"] = line
            how["doseAndRate"] = [{"doseRange": limits}]
        return how

    def _allergy(self, obs, words: "_Narrative", line: str = "") -> dict | None:
        reactions, over, since, status, more, read = [], False, None, "active", {}, set()
        if obs is None:
            code = {"text": line}
        else:
            kind = obs.find("v3:value", NS)
            entity = "v3:participant/v3:participantRole/v3:playingEntity/v3:"
            substance = _concept(obs.find(entity + "code", NS), words) or _named(obs.find(entity + "name", NS))
            text = words.of(obs)
            if substance and text and substance["text"] in (c["code"] for c in substance.get("coding", [])):
                substance["text"] = text        # a bare code says nothing to a person
            over, since = self._over(obs.find("v3:effectiveTime/v3:high", NS))
            if _negated(obs):
                over = False
                said = text or (substance or {}).get("text", "")
                one = bool(substance and substance.get("coding")) or bool(said and not NO_ALLERGIES.fullmatch(said))
                if text and not NOTHING.match(text):     # only the substance's name: say that it is none
                    text = f"No allergy to {text}"
                # Never the code of the allergy itself: the sender says that there is none.
                none = NO_KNOWN_ALLERGY.get(kind.get("code", "") if kind is not None else "")
                # Nor "no known allergy" when one substance is named: there may be others.
                if one or not none:
                    named = (substance or _concept(kind, words) or {"text": "a substance"})["text"]
                    code = {"text": text or f"No allergy to {named}"}
                else:
                    code = {"coding": [{"system": config.SYS_SNOMED, "code": none[0], "display": none[1]}],
                            "text": text or none[1]}
            else:
                code = substance or _concept(kind, words, obs)
                sort = kind.get("code", "") if kind is not None else ""
                more = ({"type": ALLERGY_TYPE[sort]} if sort in ALLERGY_TYPE else {}) | (
                    {"category": [ALLERGY_CATEGORY[sort]]} if sort in ALLERGY_CATEGORY else {})
                reactions = self._reactions(obs, words, more, read)
        if not code:
            return None
        if obs is not None and self._withdrawn(obs, code["text"]):
            return None
        if obs is not None:
            read.add(_inside(obs, "observation", "33999-4"))
            if not _negated(obs):
                status = self._status(obs, ALLERGY_STATUS, over, code["text"])
        res = {"resourceType": "AllergyIntolerance", "_fullUrl": _urn(),
               "meta": {"profile": [US_CORE + "allergyintolerance"]},
               "clinicalStatus": _code(TERMS + "allergyintolerance-clinical", status),
               "verificationStatus": _code(TERMS + "allergyintolerance-verification", "confirmed"),
               "code": code, "patient": _ref(self.patient)} | more
        onset = _date(obs.find("v3:effectiveTime/v3:low", NS)) if obs is not None else None
        if onset:
            res["onsetDateTime"] = onset
        if reactions:
            res["reaction"] = reactions
        res = _mark(res, code)
        if since:
            res["note"] = res.get("note", []) + [{"text": f"The sender gives an end date: {since}."}]
        self.support.append(_ref(self.add(res)))
        if obs is not None:
            self._recorded(self.entries[-1]["resource"], obs, words, code["text"])
            self._unread(obs, code["text"], read, words)
        return code

    def _reactions(self, obs, words: "_Narrative", more: dict, read: set) -> list[dict]:
        """One reaction each, with its own severity. A severity of the allergy itself goes to every
        reaction that has none. What FHIR has no code for is kept as a note."""
        def severity(el) -> tuple[str | None, str]:
            said = _inside(el, "observation", "SEV")
            value = said.find("v3:value", NS) if said is not None else None
            if value is None:
                return None, ""
            read.add(said)
            code = value.get("code")
            return SEVERITY.get(code), words.of(value) or value.get("displayName") or code or ""

        notes, found = [], []
        overall, overall_words = severity(obs)
        for seen in obs.findall("v3:entryRelationship[@typeCode='MFST']/v3:observation", NS):
            what = None if _negated(seen) else _concept(seen.find("v3:value", NS), words, seen)
            if not what:
                continue
            read.add(seen)
            what.pop("_names", None)
            how, how_words = severity(seen)
            if how_words and not how:
                notes.append(f"Severity of {what['text']}, as the sender wrote it: {how_words}")
            onset = _date(seen.find("v3:effectiveTime/v3:low", NS))
            if how_words and overall_words and how_words != overall_words and (not how or how != overall):
                notes.append(f"Severity of the allergy itself, as the sender wrote it: {overall_words}")
            how = how or (None if how_words else overall)
            found.append({"manifestation": [what]} | ({"onset": onset} if onset else {}) | ({"severity": how} if how else {}))
        if overall_words and (not overall or not found):
            notes.append(f"Severity, as the sender wrote it: {overall_words}")
        said = _inside(obs, "observation", "82606-5")
        value = said.find("v3:value", NS) if said is not None else None
        if value is not None and value.get("code") in CRITICALITY:
            more["criticality"] = CRITICALITY[value.get("code")]
            read.add(said)
        if notes:
            more["note"] = [{"text": n} for n in dict.fromkeys(notes)]
        return found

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
    def _all_notes(self, root, document: XdmDocument, others: list[tuple]) -> None:
        """The other C-CDAs of the package. Each must be about the same patient, and is read like the first one.
        Every fact says which note it is from. Only what is exactly the same is joined: a person decides what is true now."""
        total = len(others) + 1
        first = _title(root, document, 1, total)
        self._name_the_note(self.entries, first)
        days = {first: _date(root.find("v3:effectiveTime", NS))}
        self.lists.append((self.medications, _time(root.find("v3:effectiveTime", NS)) or days[first], first))
        main = self.root, self.parents, self.author, self.named, self.planned, self.recorders
        self.further = True
        for n, (tree, doc) in enumerate(others, 2):
            other = _build_patient(tree.find(".//v3:recordTarget/v3:patientRole", NS))
            self.loss += check_patient(other, self.entries[0]["resource"] | {"birthDate": self.born}, "two of the documents")
            self.born = max(self.born, other.get("birthDate", ""), key=len)
            title = _title(tree, doc, n, total)
            days[title] = _date(tree.find("v3:effectiveTime", NS))
            self._contact_differs(other, title)
            self._background(self.entries[0]["resource"], _background(tree), f"document {title}")
            for tag in ("assignedEntity", "assignedAuthor"):
                for el in tree.iter(_q(tag)):
                    if el.find("v3:assignedPerson/v3:name", NS) is not None:
                        self.named = self.named | {number: el for number in _numbers(el) if number not in self.named}
            entries, loss, notes = len(self.entries), len(self.loss), len(self.notes)
            # Who else recorded something is one person in every note; the author is looked up for each note.
            hers = {main[2], self._resource(main[2]).get("practitioner", {}).get("reference")} if main[2] else set()
            self.recorders = {k: u for k, u in self.recorders.items() if u and u not in hers}
            self.planned, self.medications = [], []
            self.author, practice = self._signer(tree, root)
            written = _time(tree.find("v3:effectiveTime", NS))
            self.signed[tree] = self.author, written
            written = written or days[title]
            self.root = tree
            self.parents = {child: el for el in tree.iter() for child in el}
            self._sections()
            if self.planned:
                self.loss.append(f"Planned procedures, not taken as the requested service: {'; '.join(p['text'] for p in self.planned)}.")
            self._name_the_note(self.entries[entries:], title)
            self.lists.append((self.medications, written, title))
            self.told_by.append((self.author, practice, [e["fullUrl"] for e in self.entries[entries:] if e["resource"]["resourceType"] in FACTS]))
            self.loss[loss:] = [f"In {title}: {x}" for x in self.loss[loss:]]
            self.notes[notes:] = [f"From {title}: {x}" for x in self.notes[notes:]]
            self.roots.append(tree)
            self.root, self.parents, self.author, self.named, self.planned, self.recorders = main
        self.further = False
        self._join_the_same()
        self._compare()
        self._older(days)

    def _signer(self, tree, root) -> tuple[str | None, str | None]:
        """Who wrote another note, and for which practice. The author of the referral note only if the practice is the same."""
        who, main = (_read_person(t.find(".//v3:author/v3:assignedAuthor", NS), "assignedPerson", "representedOrganization") for t in (tree, root))
        same = who["npi"] == main["npi"] if who["npi"] and main["npi"] else bool(who["name"]) and who["name"] == main["name"]
        if same and who["org"]["name"].casefold() in ("", main["org"]["name"].casefold()):
            return self.author, self.practice
        known = self.organizations.get(who["org"]["name"])
        if known:
            who["org"] = {"name": "", "oid": "", "contact": {}}
        author, practice = self._person(who, None, Party())
        if known and author:
            self._resource(author)["organization"] = _ref(known)
        return author or known, known or practice

    def _contact_differs(self, other: dict, title: str) -> None:
        """Another address, phone or language in a further note: said, not carried."""
        patient = self.entries[0]["resource"]
        for key, what in (("address", "address"), ("telecom", "phone or email"), ("communication", "language")):
            new = [x for x in other.get(key, []) if not _is_among(x, patient.get(key, []))]
            if new and {"address": "addr", "telecom": "telecom"}.get(key) in self.private:
                self.loss.append(f"The patient has another {what} in {title}. It is not repeated here, because one is marked as confidential.")
            elif new:
                said = "; ".join(" ".join(_words_in(x)) for x in new)
                self.loss.append(f"The patient has another {what} in {title}: {said}. " + (
                    "The one of the referral note is carried." if patient.get(key) else "It is not carried."))

    def _older(self, days: dict[str, str | None]) -> None:
        """A list in an older note may be out of date. Whoever reads it as today's list is told."""
        newest = max(filter(None, days.values()), default=None)
        for title, day in days.items():
            if day == newest:
                continue
            here = [r for u, r in self.by_url.items() if self.source.get(u) == title and (
                r.get("status") == "active" or r.get("clinicalStatus", {}).get("coding", [{}])[0].get("code") == "active")
                and not NOTHING.match((r.get("code") or r.get("medicationCodeableConcept")).get("text", ""))]
            names = "; ".join(dict.fromkeys((r.get("code") or r.get("medicationCodeableConcept")).get("text", "") for r in here))
            self.loss.append((f"{title} is older than the newest note, which is of {newest}." if day else f"{title} has no date.")
                             + (f" Only this note gives as current: {names}. Check whether that is still so." if names else ""))

    def _name_the_note(self, entries: list[dict], title: str) -> None:
        for e in entries:
            if e["resource"]["resourceType"] in CLINICAL:
                e["resource"].setdefault("note", []).append({"text": f"From {title}."})
                self.source[e["fullUrl"]] = title

    def _join_the_same(self) -> None:
        """A fact that two notes give in exactly the same way is carried once, and says that it is in both.
        One difference, in a status, a date, a comment or the prescriber, and both stay."""
        seen: dict[tuple, str] = {}
        gone: dict[str, str] = {}
        for url, title in list(self.source.items()):
            res = self.by_url[url]
            beside = [n["text"] for n in res.get("note", []) if n["text"] not in (f"From {title}.", NOT_CODED)
                      and not n["text"].startswith("Recorded by the sender on ")]
            by = self._resource(res["requester"]["reference"]) if res.get("requester") else {}
            by = self._resource(by["practitioner"]["reference"]) if "practitioner" in by else by
            prescribed = [res.get("authoredOn"), by.get("identifier") or by.get("name")]
            fact = json.dumps([{k: v for k, v in res.items() if k not in BESIDE_THE_FACT}, beside, prescribed], sort_keys=True)
            first = seen.setdefault(fact, url)
            if self.source[first] == title:
                continue                    # the first one, or twice in one note: that is the sender's
            when = res.get("recordedDate") or next((n["text"].split(" on ")[1].rstrip(".") for n in res.get("note", []) if n["text"].startswith("Recorded by the sender on ")), "")
            who = self._resource(res["recorder"]["reference"]).get("name", [{}])[0] if res.get("recorder") else {}
            who = who.get("text") or " ".join([*who.get("given", []), who.get("family", "")]).strip()
            self.by_url[first]["note"].append({"text": f"The same in {title}" + (
                ", recorded" + (f" by {who}" if who else "") + (f" on {when}" if when else "") if who or when else "") + "."})
            self.by_url[first].setdefault("identifier", []).extend(
                i for i in res.get("identifier", []) if i not in self.by_url[first].get("identifier", []))
            if not self.by_url[first]["identifier"]:
                del self.by_url[first]["identifier"]
            gone[url] = first
        self.entries = [e for e in self.entries if e["fullUrl"] not in gone]
        self.lists = [([gone.get(u, u) for u in urls], written, title) for urls, written, title in self.lists]
        self.conditions, self.support = ([r for r in refs if r["reference"] not in gone] for refs in (self.conditions, self.support))
        self.told_by = [(author, practice, [u for u in urls if u not in gone]) for author, practice, urls in self.told_by]
        for url in gone:
            del self.source[url], self.by_url[url]

    def _compare(self) -> None:
        """The same problem, drug or allergy in more than one note: say so, and whether the notes agree."""
        read = sum(t.find("v3:component/v3:structuredBody", NS) is not None for t in self.roots)
        self.loss.append(f"The package has {len(self.roots)} notes. " + ("All are read. " if read == len(self.roots) else f"{read} of them can be read, the others hold only a file. ")
                         + "Their lists stand beside each other, and each entry says which note it is from.")
        allergies = {u: self.by_url[u] for u in self.source if self.by_url[u]["resourceType"] == "AllergyIntolerance"}
        says = lambda r: r["code"].get("text", "").strip()
        none = [f"\"{says(r)}\" in {self.source[u]}" for u, r in allergies.items() if NO_ALLERGIES.fullmatch(says(r))]
        some = [f"\"{says(r)}\" in {self.source[u]}" for u, r in allergies.items() if not NOTHING.match(says(r))]
        if none and some:
            self.loss.append(f"The notes do not agree about allergies: {'; '.join(none + some)}. Check with the sender.")
        same: dict[tuple, list] = {}
        for url, title in self.source.items():
            res = self.by_url[url]
            what = res.get("code") or res.get("medicationCodeableConcept") or {}
            for key in {(c["system"], c["code"]) for c in what.get("coding", [])} | {("", what.get("text", "").casefold())}:
                if any(key):
                    same.setdefault((res["resourceType"], *key), []).append((url, title))
        told = set()
        for found in same.values():
            urls = tuple(url for url, _ in found)
            if len({title for _, title in found}) < 2 or urls in told:
                continue
            told.add(urls)
            res = [self.by_url[u] for u in urls]
            what = res[0].get("code") or res[0]["medicationCodeableConcept"]
            self.loss.append(f"{what.get('text') or what['coding'][0]['code']} stands in more than one note, "
                             "and the notes do not say exactly the same about it. All are listed. Check with the sender which is right.")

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
            wrapped = tree is not None and data is doc.data
            if not wrapped:
                self.loss.append(whose_file("letter" if kind.startswith("text/plain") else "PDF" if kind == "application/pdf"
                                            else "image" if kind.startswith("image/") else "file"))
            if kind.startswith("text/plain"):
                self._note(title or "Letter", _decode(data).strip())
            elif kind == "application/pdf":
                self.loss.append("The PDF is attached as sent. The bridge did not read its text.")
            elif not wrapped:
                what = "image" if kind.startswith("image/") else f"file ({kind})"
                self.loss.append(f"The {what} is attached as sent. The bridge did not read it.")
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
        number = tree.find("v3:id[@root]", NS) if tree is not None else None
        if number is not None:              # the document's own number, beside the referral's
            root, ext = oid_system(number.get("root")), number.get("extension")
            res["identifier"].append({"system": root, "value": ext} if ext else {"system": "urn:ietf:rfc:3986", "value": root})
        if tree is not None and tree.find("v3:component/v3:structuredBody", NS) is not None and any(
                t.get("root", "").startswith("2.16.840.1.113883.10.20.22.1.") for t in tree.findall("v3:templateId", NS)):
            res["content"][0]["format"] = {"system": "http://ihe.net/fhir/ihe.formatcode.fhir/CodeSystem/formatcode",
                                           "code": "urn:hl7-org:sdwg:ccda-structuredBody:2.1"}
        author, written = self.signed.get(tree, (self.author, self.written))
        if written:
            res["date"] = written
        if author:
            res["author"] = [_ref(self._writer(author))]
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
        seen_by = v2.seen_by if v2 else None
        timed = bool(seen_by or v2 and v2.segments.get("TQ1"))
        if seen_by and not self._see_by():
            seen_by = _as_read(v2.get("TQ1", 8)) if "~" in v2.get("TQ1", 8) else seen_by      # all that stands there
            self.loss.append(f"The order says to see the patient by \"{seen_by}\", which is not a date: not carried as one.")
            self._note("See the patient by", seen_by)
            seen_by = None
        if not v2:
            self.loss.append("Without an order there is no date to be seen by that a system can read. Read the note, or ask the sender how soon.")
            if not self.insurance:
                self.loss.append("Without an order there is no insurance that a system can read. If the note names one, it is there in words.")
        elif not seen_by:
            self.loss.append("The order gives no date to be seen by that can be read. Read the note, or ask the sender how soon."
                             if timed or self.noted else
                             "The order gives no date to be seen by. In 360X that means no special urgency.")
        else:
            sr["occurrencePeriod"], task["restriction"] = {"end": seen_by}, {"period": {"end": seen_by}}
        if self.ordered or self.written:
            sr["authoredOn"] = task["authoredOn"] = self.ordered or self.written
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
        if self.documents or self.support:
            sr["supportingInfo"] = [_ref(u) for u in self.documents] + self.support
        if self.documents:
            task["input"] = [{"type": {"text": "Referral document"}, "valueReference": _ref(u)} for u in self.documents]
        if self.notes:
            sr["note"] = [{"text": n} for n in self.notes]
        media = [m for root in self.roots for m in extract_observation_media(root)]
        if media:
            self.loss += media_handler(media, {
                "referral_id": self.referral_id, "patient_url": self.patient, "service_request_url": self.sr_url,
                "service_request": sr, "task": task, "entries": self.entries})
        self.loss.append("The 360X format cannot say which benefit pays (dental or medical), or whether the dental care is tied to a covered medical "
                         "treatment. Ask the practice if you need to know.")
        task["note"] = [{"authorString": "360X bridge", "text": "How the bridge read this referral:\n"
                         + "\n".join(f"- {x}" for x in self.loss)}]
        self.add(sr)
        self.add(task)
        told = [e["fullUrl"] for e in self.entries if e["resource"]["resourceType"] in (
            "ServiceRequest", "Task", "Condition", "MedicationRequest", "AllergyIntolerance", "DocumentReference", "Coverage", "RelatedPerson",
            "List")]
        others = {u for _, _, urls in self.told_by for u in urls}
        self.add(self._provenance([u for u in told if u not in others], self.author, self.practice))
        for author, practice, urls in self.told_by:
            if urls:
                self.add(self._provenance(urls, author, practice))
        return {"resourceType": "Bundle", "type": "transaction", "entry": self.entries}

    def _provenance(self, told: list[str], wrote: str | None, his: str | None) -> dict:
        """Who said it (the author and the practice), who sent it, and who put it into FHIR."""
        res = _build_provenance(told)
        practice = {"onBehalfOf": _ref(self.practice)} if self.practice else {}
        res["agent"][0] |= practice
        agent = lambda system, code, who: {"type": _code(system, code), "who": _ref(who)}
        author = self._writer(wrote) if wrote else None
        if author:
            res["agent"].append(agent(TERMS + "provenance-participant-type", "author", author) | ({} if not his or author == his else {"onBehalfOf": _ref(his)}))
        if self.practice:
            res["agent"].append(agent("http://hl7.org/fhir/us/core/CodeSystem/us-core-provenance-participant-type",
                                      "transmitter", self.practice))
        if wrote and self.practice:
            res["meta"] = {"profile": [US_CORE + "provenance"]}
        return res

    def _service(self, order: str) -> dict:
        # A planned procedure is the requested service only if the request says so in the same words.
        asked = " ".join([order, *(r["text"] for r in self.reasons)]).casefold()
        meant = [p for p in self.planned if p["text"].casefold() in asked or order and order.casefold() in p["text"].casefold()]
        service = meant[0] if len(meant) == 1 else None
        rest = [p["text"] for p in self.planned if p is not service]
        if rest:
            self.loss.append(f"Planned procedures in the note, not taken as the requested service: {'; '.join(rest)}.")
        if service and service.get("coding"):
            # The guide's medical-to-dental referral carries no CDT: the words stay, the code goes.
            kept = [c for c in service["coding"] if c["system"] != config.SYS_CDT]
            if len(kept) < len(service["coding"]):
                self.loss.append("The sender's CDT code for the service is in the original document only.")
            if service.get("_names"):
                self.loss.append("The sender's names for the service codes: " + "; ".join(service["_names"]) + ".")
            service = ({"coding": kept} if kept else {}) | {"text": order or service["text"]}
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
CDC_RACE = "2.16.840.1.113883.6.238"
# The categories of the US government's list, with the CDC's own names: US Core refuses another name.
RACES = {"1002-5": "American Indian or Alaska Native", "2028-9": "Asian", "2054-5": "Black or African American",
         "2076-8": "Native Hawaiian or Other Pacific Islander", "2106-3": "White"}
ETHNICITIES = {"2135-2": "Hispanic or Latino", "2186-5": "Not Hispanic or Latino"}
NOT_KNOWN = {"UNK": "Unknown", "ASKU": "Asked but unknown", "OTH": "Other"}


def _race_like(kind: str, categories: dict, said: list[tuple[str, str, str]]) -> dict:
    """US Core's extension for race or ethnicity. A code only if it is from the CDC's list; the words always."""
    parts, texts = [], []
    known = any(code in categories for code, _, _ in said)
    for code, name, system in dict.fromkeys(said):
        if code in ("UNK", "ASKU") and not system:
            if not known and not parts:
                parts.append({"url": "ombCategory", "valueCoding": {"system": TERMS + "v3-NullFlavor", "code": code}})
                texts.append(NOT_KNOWN[code])
            continue
        # In the CDC's list the ethnicities are 2133-7 to 2186-5. "Other race" (2131-1) is not in US Core's lists.
        of_this_kind = re.fullmatch(r"\d{4}-\d", code) and ("2133" <= code[:4] <= "2186") == (kind == "ethnicity")
        if system == CDC_RACE and of_this_kind and code not in ("2131-1", "2133-7", "1000-9"):
            parts.append({"url": "ombCategory" if code in categories else "detailed",
                          "valueCoding": {"system": "urn:oid:" + CDC_RACE, "code": code} | ({"display": categories[code]} if code in categories else {})})
        if name or code:
            texts.append(name or categories.get(code, code))
    if kind == "ethnicity":                 # US Core allows one category here
        first = next((x for x in parts if x["url"] == "ombCategory"), None)
        parts = [x for x in parts if x["url"] != "ombCategory" or x is first]
    if not texts:
        return {}
    return {kind: {"url": US_CORE + kind, "extension": [*parts, {"url": "text", "valueString": ", ".join(dict.fromkeys(texts))}]}}


def _background(tree) -> dict:
    """What a C-CDA says about race, ethnicity and birth sex. "No information" is not carried."""
    def said(tag: str) -> list:
        found = [e for ns in ("urn:hl7-org:v3", "urn:hl7-org:sdtc")
                 for e in tree.findall(f"v3:recordTarget/v3:patientRole/v3:patient/{{{ns}}}{tag}", NS)]
        return [(e.get("code") or e.get("nullFlavor") or "", e.get("displayName") or "", e.get("codeSystem") or "")
                for e in found if e.get("code") or e.get("nullFlavor") in ("UNK", "ASKU")]
    out = _race_like("race", RACES, said("raceCode")) | _race_like("ethnicity", ETHNICITIES, said("ethnicGroupCode"))
    for o in tree.iter(_q("observation")):
        value = o.find("v3:value", NS)
        if _is(o, "76689-9") and value is not None and not _negated(o):
            code = value.get("code") or value.get("nullFlavor")
            if code in ("M", "F", *NOT_KNOWN):
                out["birth sex"] = {"url": US_CORE + "birthsex", "valueCode": code}
    return out


def _background_in_order(v2: V2Message) -> dict:
    """PID-10 and PID-22. HL7 v2.5.1 suggests the CDC's codes for both, as table 0005 and 0189."""
    def said(n: int) -> list:
        rows = [[x.strip() for x in ([unescape(c) for c in r.split("^")] + ["", "", ""])[:3]] for r in v2.get("PID", n).split("~")]
        return [(code, name, CDC_RACE if system.upper() in ("CDCREC", "HL70005", "HL70189") else system)
                for code, name, system in rows if (code or name) and code != '""']
    return _race_like("race", RACES, said(10)) | _race_like("ethnicity", ETHNICITIES, said(22))


def _said_codes(extension: dict) -> set:
    return {x["valueCoding"]["code"] for x in extension.get("extension", []) if x["url"] == "ombCategory"} or {extension.get("valueCode")}


def _title(tree, doc: XdmDocument, n: int, total: int) -> str:
    """How a person finds the note again: its title, its day, and its place in the package."""
    day = _date(tree.find("v3:effectiveTime", NS))
    return f"\"{_text(tree.find('v3:title', NS)) or doc.id}\"" + (f" of {day}" if day else "") + f" (note {n} of {total})"


class _Narrative:
    """The text of one section, as lines: a list item, a table row or a paragraph each."""

    def __init__(self, section):
        self.lines: list[tuple[str, str]] = []      # (key, text)
        self.headers: set[str] = set()               # keys of the lines that head a table
        self.touched: dict[str, str] = {}            # key -> the part of the line that an entry points to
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
        for child in el.iter():
            if child.get("ID"):
                self._ids[child.get("ID")] = (text if child is el else _spoken(child), key)

    def row(self, key: str) -> str:
        return dict(self.lines).get(key, "")

    def header_of(self, key: str) -> list[str]:
        above = [k for k in self.headers if int(k) < int(key)]
        return [self.row(max(above, key=int))] if above and " | " in self.row(key) else []

    def _walk(self, el) -> None:
        tag = el.tag.split("}")[-1]
        if tag == "tr":
            if len(el) and all(c.tag == _q("th") for c in el):
                self.headers.add(str(len(self.lines)))
            self._line(el, " | ".join(c for c in map(_spoken, el) if c))
        elif tag in ("paragraph", "caption") or tag == "item" and not any(
                el.find(f".//v3:{t}", NS) is not None for t in ("item", "tr")):
            self._line(el, _spoken(el))
        else:
            loose = [el.text or ""]
            for child in el:
                name = child.tag.split("}")[-1]
                if name in ("list", "item", "table", "thead", "tbody", "tfoot", "tr", "paragraph", "caption", "br"):
                    self._flush(loose)
                    self._walk(child)
                else:
                    loose.append(_spoken(child, strip=False))
                    for inner in child.iter():
                        if inner.get("ID"):
                            self._ids[inner.get("ID")] = (_spoken(inner), str(len(self.lines)))
                loose.append(child.tail or "")
            self._flush(loose)

    def _flush(self, loose: list[str]) -> None:
        for part in re.split(r"\n\s*\n", "".join(loose)) if "".join(loose).strip() else ():
            if part.strip():
                self.lines.append((str(len(self.lines)), re.sub(r"\s+", " ", part).strip()))
        loose.clear()

    def peek(self, el) -> str:
        """The same words, without counting them as used."""
        used, touched = set(self.used), dict(self.touched)
        text = self.of(el)
        self.used, self.touched = used, touched
        return text

    def of(self, el) -> str:
        """The words an entry points to: <text> or <originalText>, by reference or inline."""
        for holder in (el.find("v3:text", NS), el.find("v3:originalText", NS)):
            if holder is None:
                continue
            ref = holder.find("v3:reference", NS)
            if ref is not None and (ref.get("value") or "").lstrip("#") in self._ids:
                text, key = self._ids[ref.get("value").lstrip("#")]
                self.used.add(key)
                self.touched[key] = text
                if text:
                    return text
            if _text(holder):
                return re.sub(r"\s+", " ", _text(holder))
        return ""


def _spoken(el, strip: bool = True) -> str:
    """The words in an element. A line break or a new cell separates words, as it does on a page."""
    out: list[str] = []

    def walk(e):
        apart = e.tag.split("}")[-1] in ("br", "td", "th", "tr", "item", "paragraph", "caption", "list", "table")
        out.append((" " if apart else "") + (e.text or ""))
        for child in e:
            walk(child)
            out.append(child.tail or "")
        if apart:
            out.append(" ")
    walk(el)
    text = re.sub(r"\s+", " ", "".join(out))
    return text.strip() if strip else text


def _numbers(el) -> list[tuple]:
    """Numbers that stand for one person: not a register's own number, and not an NPI that cannot be one."""
    return [(i.get("root"), i.get("extension")) for i in el.findall("v3:id", NS) if i.get("root") and not i.get("nullFlavor")
            and (is_npi(i.get("extension") or "") if i.get("root") == NPI_OID else i.get("extension") or i.get("root") not in config.OID_TO_SYSTEM)]


def _one_name(a: dict, b: dict) -> bool:
    """Whether two names under one NPI can be one person's: a middle name or a title may be missing."""
    def parts(n: dict) -> tuple[set, str, str]:
        given = " ".join(n.get("given", [])).casefold().split()
        every = re.findall(r"[^\W\d_]+", " ".join([n.get("family", ""), *given, n.get("text", "")]).casefold())
        return set(every), n.get("family", "").casefold(), given[0].strip(".") if given else ""
    (words_a, family_a, first_a), (words_b, family_b, first_b) = parts(a), parts(b)
    if family_a and family_b:
        return family_a == family_b and (not first_a or not first_b or first_a.startswith(first_b) or first_b.startswith(first_a))
    if family_a or family_b:
        return set(re.findall(r"[^\W\d_]+", f"{family_a or family_b} {first_a or first_b}")) <= (words_b if family_a else words_a)
    return words_a == words_b


def _said_true(el):
    """The element and all inside it, without what the sender denies."""
    yield el
    for child in el:
        if not _negated(child):
            yield from _said_true(child)


def _comments(entry, concern, words: _Narrative) -> list[str]:
    """Comments anywhere inside an entry, and on the concern around it."""
    acts = [*(x for x in _said_true(entry) if x.tag == _q("act")), *(concern.findall("v3:entryRelationship/v3:act", NS) if concern is not None else [])]
    return list(dict.fromkeys(_words(a, words) for a in acts if _is(a, "48767-8") and not _negated(a) and _words(a, words)))


def _times(sa) -> list:
    """Every time of a drug: also those that one <effectiveTime> puts together from parts."""
    return [x for t in sa.findall("v3:effectiveTime", NS) for x in (t, *t.iter(_q("comp")))]


def _stretches(times: list) -> list:
    return [x for x in times if x.find("v3:low", NS) is not None or x.find("v3:high", NS) is not None]


def _last_end(times: list):
    """The end of a drug given in steps is the end of the last one. A step without an end has none."""
    ends = [x.find("v3:high", NS) for x in _stretches(times)]
    return max(ends, key=_date) if ends and all(_date(e) for e in ends) else None


def _amount(el) -> dict:
    return {"value": _number(el.get("value"))} | ({"unit": el.get("unit")} if el.get("unit") else {})


def _is(el, code: str) -> bool:
    found = el.find("v3:code", NS)
    return found is not None and found.get("code") == code


def _inside(el, tag: str, code: str):
    """The statement of this kind directly under an entry."""
    return next((x for x in el.findall(f"v3:entryRelationship/v3:{tag}", NS) if _is(x, code) and not _negated(x)), None)


def _words(el, words: _Narrative) -> str:
    """What a statement says in words: its text, or the words behind its code."""
    code = el.find("v3:code", NS)
    named = code.get("displayName") if code is not None and code.get("code") != "ASSERTION" else ""
    return words.of(el) or (words.of(code) if code is not None else "") or named or ""


def _label(el, words: _Narrative | None = None) -> str:
    """A short name for a statement, for a person."""
    value, code = el.find("v3:value", NS), el.find("v3:code", NS)
    parts = [_said(code), _said(value), words.peek(el) if words is not None else ""]
    for tag, what in (("repeatNumber", "times"), ("quantity", "quantity"), ("doseQuantity", "dose")):
        if _said(el.find(f"v3:{tag}", NS)):
            parts.append(f"{what} {_said(el.find(f'v3:{tag}', NS))}")
    text = ": ".join(dict.fromkeys(p for p in parts if p)) or el.tag.split("}")[-1]
    return f"denied: {text}" if _negated(el) else text


def _said(el) -> str:
    if el is None or el.get("code") == "ASSERTION":
        return ""
    return el.get("displayName") or el.get("code") or " ".join(x for x in (el.get("value"), el.get("unit")) if x) or _text(el)


def _negated(el) -> bool:
    return (el.get("negationInd") or "").strip() in ("true", "1")        # both are an XML boolean


def _named(el) -> dict | None:
    """A substance or a product that has a name and no code."""
    return {"text": _spoken(el)} if el is not None and _spoken(el) else None


def _number(value: str) -> float | None:
    return float(value) if re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)", (value or "").strip()) else None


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
    text = text or el.get("displayName") or (names[0][1] if names else "") or re.sub(r"\s+", " ", el.text or "").strip()
    if not text and not codings:
        return None
    names = [f"{code}: {name}" for code, name in names if name.lower() not in text.lower()]
    return ({"coding": codings} if codings else {}) | {"text": text or codings[0]["code"]} \
        | ({"_names": names} if names else {})


def _mark(resource: dict, code: dict) -> dict:
    if not code.get("coding"):
        return resource | {"note": [{"text": NOT_CODED}, *resource.get("note", [])]}
    names = code.pop("_names", None)
    return resource | {"note": [{"text": "The sender's names for these codes: " + "; ".join(names) + "."},
                                *resource.get("note", [])]} if names else resource


def _read_person(el, person: str, organization: str) -> dict:
    out = {"npi": "", "name": {}, "specialty": None, "contact": {},
           "org": {"name": "", "oid": "", "contact": {}}}
    if el is None:
        return out
    for i in el.findall("v3:id", NS):
        if i.get("root") == NPI_OID and i.get("extension") and not i.get("nullFlavor"):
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
        number = next((i.get("root") for i in org.findall("v3:id", NS) if i.get("root") and not i.get("extension")
                       and not i.get("nullFlavor")), "")
        npi = next((i.get("extension") for i in org.findall("v3:id", NS) if i.get("root") == NPI_OID and i.get("extension")
                    and not i.get("nullFlavor")), "")
        out["org"] = {"name": _text(org.find("v3:name", NS)), "oid": number, "npi": npi, "contact": _not_at_home(_contact(org))}
    return out


def _contact(el) -> dict:
    found = _build_patient(el, demographics=False)
    return {k: found[k] for k in ("telecom", "address") if k in found}


def _not_at_home(contact: dict) -> dict:
    """FHIR refuses an organization with a "home" address or phone (org-2, org-3), which some senders write: L-4."""
    return {k: [{a: b for a, b in x.items() if (a, b) != ("use", "home")} for x in v] for k, v in contact.items()}


def _part(row: list[str], field: int, component: int) -> str:
    return _component(first_of(row[field]), component) if field < len(row) else ""


def _as_read(field: str) -> str:
    """What a person would read in a coded field: each code, name and text once, without the names of the code lists."""
    read = []
    for repetition in map(_no_number, field.split("~")):
        parts = [unescape(x).strip().replace('""', "") for x in repetition.split("^")]
        words = " ".join(dict.fromkeys(x for n, x in enumerate(parts, 1) if x and n not in (3, 6, 7, 8)))
        if words:
            read.append(words)
    return ", ".join(read)


SOCIAL_SECURITY = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")


def _no_number(repetition: str) -> str:
    """Without a social security number: a dentist does not need it, and it must not stand in a log or a note."""
    parts = re.split(r"[\^&]", repetition)
    if SSN_OID in parts or "SS" in (x.strip().upper() for x in parts):
        return "a social security number, not repeated here"
    return SOCIAL_SECURITY.sub("(a social security number, not repeated here)", repetition)


def _social_security(field: str) -> bool:
    """Whether the first repetition of a field (CX, XCN) is one."""
    first = first_of(field)
    return bool(first) and _no_number(first).startswith("a social")


def _is_over(x: dict, day: str) -> bool:
    """Its period ended before this day. One that ends "in 2027" is good for all of 2027."""
    end = x.get("period", {}).get("end", "")[:10]
    return bool(end) and end < day[:len(end)]


def _is_among(new: dict, known: list[dict]) -> bool:
    """The same phone, email, address or language, also if one of the two says less, such as no country."""
    def plain(x: dict) -> set[str]:
        said = re.sub(r"\busa\b", "us", " ".join(_words_in(x)).casefold())        # HL7 v2 writes USA, a C-CDA US
        digits = re.sub(r"\D", "", said)
        return {digits[-10:]} if x.get("system") in ("phone", "fax", "pager", "sms") and len(digits) >= 10 else set(re.findall(r"\w+", said))
    return any(plain(new) <= plain(x) or plain(x) <= plain(new) for x in known)


def _words_in(x) -> list[str]:
    """The words of an address, a phone or a language, for a person."""
    if isinstance(x, dict):
        return [w for k, v in x.items() if k not in ("system", "use", "period") for w in _words_in(v)]
    return [w for y in x for w in _words_in(y)] if isinstance(x, list) else [str(x)]


def _all_of(field: str) -> str:
    """Every part of a field, for one that the bridge does not read: it can be a name, an address or a number."""
    return ", ".join(x for x in (" ".join(y for y in (unescape(c).strip().replace('""', "") for c in r.split("^")) if y)
                                 for r in map(_no_number, field.split("~"))) if x)


def _name_from_v2(row: list[str], field: int) -> dict | None:
    """A person's name (XPN): the first, if there are several."""
    raw = first_of(row[field] if field < len(row) else "").split("^") + [""] * 5
    raw[0] = raw[0].split("&")[0]                   # the family name's own parts, before "\\T\\" becomes "&"
    family, first, second, suffix, prefix = (unescape(x).strip().replace('""', "") for x in raw[:5])
    given = [g for g in (first, second) if g]
    if not family and not given:
        return None
    return {"text": " ".join(x for x in (*given, family, suffix) if x)} | ({"family": family} if family else {}) | (
        {"given": given} if given else {}) | ({"prefix": [prefix]} if prefix else {}) | ({"suffix": [suffix]} if suffix else {})


def _is_named(patient: dict, name: dict) -> bool:
    """The family name and the first given name: a second one is often left out, or in the same field."""
    fold = lambda n: (n.get("family", "").casefold(), ((n.get("given") or [""])[0].split() or [""])[0].casefold())
    return any(fold(n) == fold(name) for n in patient.get("name", []))


def _patient_from_pid(v2: V2Message) -> dict:
    out: dict = {"identifier": []}
    for cx in v2.get("PID", 3).split("~"):
        value, authority = (_part([cx], 0, n) for n in (1, 4))
        oid = (authority.split("&") + ["", ""])[1]
        if value and oid and oid != SSN_OID and _part([cx], 0, 5).strip().upper() != "SS":
            out["identifier"].append({"system": oid_system(oid), "value": value})
    name = _name_from_v2(["", v2.get("PID", 5)], 1)
    if name and "family" in name:
        use = V2_NAME_USE.get(v2.get("PID", 5, 7))
        out["name"] = [({"use": use} if use else {}) | {k: v for k, v in name.items() if k != "text"}]
    birth = read_date(v2.get("PID", 7, 1), partial=True, birth=True)
    if birth:
        out["birthDate"] = birth.iso
    sex = V2_SEX.get(v2.get("PID", 8, 1))
    if sex:
        out["gender"] = sex
    address = {k: v2.get("PID", 11, n) for k, n in (("city", 3), ("state", 4), ("postalCode", 5), ("country", 6))
               if v2.get("PID", 11, n)}
    if v2.get("PID", 11, 1):
        address["line"] = [x for x in (v2.get("PID", 11, 1), v2.get("PID", 11, 2)) if x]
    if address:
        use = V2_ADDRESS_USE.get(v2.get("PID", 11, 7))
        out["address"] = [({"use": use} if use else {}) | address]
    kind, said_use = v2.get("PID", 13, 3), v2.get("PID", 13, 2)
    number = "-".join(x for x in (v2.get("PID", 13, 6), v2.get("PID", 13, 7)) if x) or v2.get("PID", 13, 1) or v2.get("PID", 13, 12)
    if number and "@" not in number and V2_PHONE.get(kind) != "email":
        use = V2_KIND_IS_USE.get(kind) or (V2_PHONE_USE.get(said_use) if said_use else "home")      # HL7: PID-13 is the phone at home
        out["telecom"] = [{"system": V2_PHONE.get(kind, "phone"), "value": number} | ({"use": use} if use else {})]
    email = v2.get("PID", 13, 4) or (number if "@" in number else "")
    if email:
        out.setdefault("telecom", []).append({"system": "email", "value": email})
    return out


def _same_day(a: str, b: str) -> bool:
    """As far as both go: 1968 and 1968-09-12 can be one day, 1969 and 1968-09-12 can not."""
    n = min(len(a), len(b))
    return a == b or _whole(a) and _whole(b) and a[:n] == b[:n]


def _whole(when: str) -> bool:
    """A year, a month or a day that exists, not a part of one."""
    return bool(re.fullmatch(r"\d{4}(-\d\d(-\d\d)?)?", when)) and _real(when)


def patient_of(pid: str) -> dict:
    """The patient of a referral on record, from its own PID segment."""
    return _patient_from_pid(V2Message("", "", {"PID": [pid.split("|")]}))


def patient_to_compare(v2: V2Message | str) -> dict:
    """The patient of a message, or of a PID segment on record, only to compare: with every number that says
    who gave it, also by a name, and a social security number if it is whole. Never written."""
    if isinstance(v2, str):
        v2 = V2Message("", "", {"PID": [v2.split("|")]})
    ids = []
    for cx in v2.get("PID", 3).split("~"):
        value, authority = (_part([cx], 0, n) for n in (1, 4))
        oid = (authority.split("&") + ["", ""])[1]
        if oid == SSN_OID or _part([cx], 0, 5).strip().upper() == "SS":
            value = re.sub(r"\D", "", value)        # with or without dashes
            # Hidden in part ("***-**-6789"), or one that nobody has: a filler, which many patients share.
            if len(value) != 9 or len(set(value)) == 1 or value.startswith(("000", "666", "9")) or value == "123456789":
                continue
        if value and authority:
            ids.append({"system": oid_system(oid) if oid else authority, "value": value})
    return _patient_from_pid(v2) | {"identifier": ids}


def check_patient(theirs: dict, other: dict, what: str, *, later: bool = False) -> list[str]:
    """`_same_patient`. If there is too little to go by, a person is told. `later`: both already have the
    same referral number, so a new family name is told, and not refused, if all else that is there agrees."""
    told = _same_patient(theirs, other, what, later=later)
    family = lambda p: (p.get("name") or [{}])[0].get("family")
    missing = [word for word, has in (("name", family), ("date of birth", lambda p: p.get("birthDate"))) if not (has(theirs) and has(other))]
    if missing and not same_number(theirs, other):
        told.append(f"Check the patient: {what} have no patient number in common, and the {' and the '.join(missing)} can not be compared.")
    return told


def whose_file(what: str) -> str:
    """A file that only a person can read: the bridge does not know whose name is in it."""
    return f"Check the patient: the bridge can not tell whose name is in the {what}. Read it there, and compare it with the patient of the referral."


def same_patient(theirs: dict, on_record: dict, what: str) -> list[str]:
    """As for a request: another number or birth date is refused. A number may stand under a bare OID."""
    ids = [i | {"system": oid_system(i["system"]) if re.fullmatch(r"[0-2](\.\d+)+", i["system"]) else i["system"]}
           for i in theirs.get("identifier", []) if i.get("system") and i.get("value")]
    return _same_patient(theirs | {"identifier": ids}, on_record, what)


def _same_patient(document: dict, order: dict, what: str, *, later: bool = False) -> list[str]:
    """Both must be about one person: anything else is refused. A name or a sex can differ for one
    person: with the same patient number that is reported, and without one it is refused."""
    theirs, ours = _numbers_by_system(document), _numbers_by_system(order)
    differs = [f"patient number under {system}" for system in ours if system in theirs and not theirs[system] & ours[system]]
    if document.get("birthDate") and order.get("birthDate") and not _same_day(document["birthDate"], order["birthDate"]):
        differs.append("birth date")
    family = lambda p: plain((p.get("name") or [{}])[0].get("family", ""))
    softer = [] if family(document) in (family(order), "") or not family(order) else ["family name"]
    if {document.get("gender"), order.get("gender")} == {"male", "female"}:
        softer.append("sex")
    a, b = _first_name(document), _first_name(order)
    same_first = a == b or 1 in (len(a), len(b)) and a[:1] == b[:1]      # "A" can be Angela
    number = same_number(document, order)
    # People marry. All else must be the same then: the whole date, a first name that is no initial, and not another sex.
    known_by = "patient number" if number else (
        "date of birth and first name" if later and len(a) > 1 and a == b and softer == ["family name"]
        and len(document.get("birthDate", "")) == 10 and document["birthDate"] == order.get("birthDate") else "")
    if differs or softer and not known_by:
        first = ["first name"] if a and b and not same_first else []
        raise ValueError(f"{what} are about different patients: " + ", ".join(differs + softer + first) + " differ")
    told = [f"Check the patient: {what} have the same {known_by}, and a different {' and '.join(softer)}."] if softer else []
    if a and b and not same_first:              # a twin has all else in common
        told.append(f"Check the patient: {what} have a different first name.")
    return told


def _numbers_by_system(patient: dict) -> dict[str, set]:
    """One practice can give a patient several numbers, for example one for the chart and one for the account."""
    out: dict[str, set] = {}
    for i in patient.get("identifier", []):
        out.setdefault(i["system"], set()).add(i["value"])
    return out


def same_number(a: dict, b: dict) -> bool:
    mine = _numbers_by_system(b)
    return any(values & mine.get(system, set()) for system, values in _numbers_by_system(a).items())


def _first_name(patient: dict) -> str:
    given = ((patient.get("name") or [{}])[0].get("given") or [""])[0].split()
    return plain(given[0]).rstrip(".") if given else ""


def plain(name: str) -> str:
    """Without accents and capitals: many systems write "Jose Munoz" for "José Muñoz"."""
    return "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c)).casefold()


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


def _time(el) -> str | None:
    return _stamp(el.get("value") or "") if el is not None else None


def _ref(url: str) -> dict:
    return {"reference": url}


def _code(system: str, code: str) -> dict:
    return {"coding": [{"system": system, "code": code}]}


__all__ = ["transform_request"]
