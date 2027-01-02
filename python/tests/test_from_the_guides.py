"""The bridge's mapping comes from HL7's two guides: the tables are HL7's files, and each step beyond them is written down."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from kidney import MESSAGES, adapter, envelope, need_messages, raw
from ode_adapter import ccda_to_fhir, fhir_to_ccda, hl7_maps, request_to_fhir, state_machine
from ode_adapter.hl7_maps import LENIENT, FOLDER, names, published, table
from test_request_to_fhir import every, one
from test_v2_mapping import order

SPEC = Path(__file__).resolve().parents[2] / "spec" / "mapping"
CODE = Path(hl7_maps.__file__).parent
read = lambda name: (SPEC / name).read_text("utf-8")


# ------------------------------------------------------------------ HL7's files
def test_hl7s_files_are_as_hl7_published_them():
    listed = dict(reversed(line.split("  ")) for line in (FOLDER / "SHA256SUMS").read_text("utf-8").splitlines())
    there = {p.relative_to(FOLDER).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in FOLDER.glob("*/*.json")}
    assert there == listed and len(there) > 40


def test_nobody_wrote_a_table_by_hand_again():
    """The codes that only HL7's tables hold do not stand in the code."""
    only_there = {c for n in ("CF-ProblemStatus", "CF-Severity", "CF-Criticality", "CF-AllergyIntoleranceType", "CF-NoKnownAllergies") for c in published(n)}
    for file in ("request_to_fhir.py", "ccda_to_fhir.py", "fhir_to_ccda.py"):
        said = set(re.findall(r'"([A-Z0-9]{5,})"', (CODE / file).read_text("utf-8")))
        assert not said & only_there, file


def test_a_table_into_two_systems_has_to_be_asked_for_one():
    with pytest.raises(ValueError, match="say which one"):
        table("table-hl70202-to-contact-point-system")
    assert table("table-hl70202-to-contact-point-system", "contact-point-use") == {"CP": "mobile"}


def test_what_we_read_leniently_is_not_in_hl7s_table():
    for number, (name, more) in LENIENT.items():
        assert not set(more) & set(names(name)), f"{number}: HL7 has it now. Take it out, here and in ccda-to-fhir.md"


# ------------------------------------------------------- what is written down
def test_each_number_leads_somewhere():
    guide, authors = read("ccda-to-fhir.md"), read("for-the-authors.md")
    lenient, asked = set(re.findall(r"^\| (L-\d)", guide, re.M)), set(re.findall(r"^### ([RQ]-\d)", authors, re.M))
    assert set(LENIENT) <= lenient == set(re.findall(r"Same, and (L-\d)", guide)) | set(re.findall(r", (L-\d) \|", guide))
    used = set(re.findall(r"\((Q-\d|R-\d)\)", read("v2-to-fhir.md"))) | set(re.findall(r"Request: (R-\d)", guide))
    workflow = read("360x-cow-crosswalk.md")
    used |= set(re.findall(r"Question: (Q-\d)", workflow))
    assert asked == used


def test_the_workflow_table_is_what_the_bridge_does():
    """Table 1 of the crosswalk against the code: a decline once said something else than the guide."""
    rows = re.findall(r"^\| \*\*PCC.*", read("360x-cow-crosswalk.md"), re.M)
    def row(words: str) -> tuple[str, ...]:
        found, = [r for r in rows if words in r.split("|")[1]]
        cells = [c.strip() for c in found.split("|")]
        return tuple(re.match(r"`([^`]+)`", c)[1] for c in cells[4:7])
    for words, event, accepted in (
            ("55** accept", "accept", False), ("55** decline", "decline", False), ("decline after an accept", "decline", True),
            ("PCC-59", "interim", True), ("PCC-57", "outcome", True), ("cancellation confirmed", "cancel-confirmed", True),
            ("booked or moved", "appointment-booked", True), ("booked or moved", "appointment-moved", True),
            ("appointment cancelled", "appointment-cancelled", True), ("PCC-61", "no-show", True)):
        does = state_machine.reply(event, accepted=accepted)
        assert row(words) == (does.request_status, does.task_status, does.business_status), words


def test_the_authors_see_every_place_where_we_do_something_else():
    page = read("for-the-authors.md")
    differs = re.findall(r"^\| ([A-Z0-9]{3}-\d+) \|.*\*\*Differs", read("v2-to-fhir.md"), re.M)
    assert len(differs) > 15 and not [f for f in differs if f"`{f}`" not in page]


def test_each_row_of_the_c_cda_table_says_how_it_stands():
    tables = read("ccda-to-fhir.md").split("## Patient", 1)[1]
    tables = tables.split("## When a sender breaks C-CDA")[0] + tables.split("## The other way")[1]
    said = [line.rstrip("| ").rsplit("|", 1)[1].strip() for line in tables.splitlines()
            if line.startswith("| ") and not line.startswith(("| C-CDA |", "| FHIR |", "| The guide's page |"))]
    assert len(said) > 60
    for word in said:
        assert re.fullmatch(r"Same(, and L-\d(, L-\d)*)?|In words|Request: R-\d|Not yet(: .+)?|Ours(: .+)?", word), word


def segment_fields() -> dict[str, bool]:
    """Field of an order -> whether HL7 has a place for it in the resource that the bridge writes."""
    found: dict[str, bool] = {}
    for path in FOLDER.glob("*/ConceptMap-segment-*.json"):
        for group in json.loads(path.read_text("utf-8"))["group"]:
            for e in group["element"]:
                if "-" in e["code"]:
                    found[e["code"]] = found.get(e["code"], False) or any(t.get("code") for t in e.get("target", []))
    return found


def test_each_v2_field_that_hl7_maps_is_accounted_for():
    text = read("v2-to-fhir.md")
    first, rest = text.split("## The other fields that the guide maps")
    of = lambda part: set(re.findall(r"\b[A-Z][A-Z0-9]{1,2}-\d+\b", part))
    others = {f for line in rest.splitlines() if line.startswith("| ") for f in of(line.split("|")[1])}
    mapped = {f for f, there in segment_fields().items() if there}
    assert not mapped - of(first) - others, "HL7 maps these, and v2-to-fhir.md does not name them"
    assert others <= mapped and not others & set(re.findall(r"^\| ([A-Z]+\d*-\d+)", first, re.M))


def test_where_we_say_that_hl7_has_nothing_it_has_nothing():
    fields = segment_fields()
    for f in ("IN1-3", "IN1-8", "IN1-9", "IN1-36", "TQ1-10", "PID-10", "PID-22"):
        assert not fields.get(f), f
    assert not list(FOLDER.glob("*/*0438*")) and fields["IAM-17"] and published("CF-AddressUse")["CONF"] == []


# --------------------------------------------------------------- the patient
def patient(inside: str = "", person: str = "") -> dict:
    return ccda_to_fhir._build_patient(ccda_to_fhir.parse_cda(
        f'<ClinicalDocument xmlns="urn:hl7-org:v3">{inside}<patient><name use="L"><given>Ann</given><family>Lee</family></name>{person}</patient></ClinicalDocument>'))


@pytest.mark.parametrize("code, gender", [*((c, t[0][1]) for c, t in published("CF-AdministrativeGender").items() if t), ("X", "unknown")])
def test_sex(code, gender):
    assert patient(person=f'<administrativeGenderCode code="{code}"/>')["gender"] == gender


def test_phones_by_their_scheme_and_use():
    said = [("tel:+1-513-555-0142", "HP"), ("tel:5135550143", "MC"), ("tel:5135550144", "PG"), ("fax:5135550145", "WP"), ("mailto:a@example.org", "H"),
            ("https://example.org/a", "WP"), ("513-555-0146", ""), ("tel:5135550147", "XX BAD"), ("tel:", "HP"), ("urn:x", ""),
            ("a@example.org", ""), ("www.example.org", ""), ("tel:5135550148", "HP BAD"), ("tel:5135550149", "CONF")]
    found = patient("".join(f'<telecom value="{v}" use="{u}"/>' for v, u in said))["telecom"]
    assert [(t["system"], t["value"], t.get("use")) for t in found] == [
        ("phone", "+1-513-555-0142", "home"), ("phone", "5135550143", "mobile"), ("pager", "5135550144", "mobile"), ("fax", "5135550145", "work"),
        ("email", "a@example.org", "home"), ("url", "https://example.org/a", "work"), ("phone", "513-555-0146", None), ("phone", "5135550147", "old"),
        ("email", "a@example.org", None), ("url", "www.example.org", None), ("phone", "5135550148", "old")]


def test_every_address_and_name_with_its_use():
    p = patient('<addr use="HP"><city>Cincinnati</city></addr><addr use="BAD"><city>Dayton</city><useablePeriod><high value="20200101"/></useablePeriod></addr>',
                '<name use="P"><given>Annie</given></name><name use="P"><given qualifier="CL">Nan</given></name>')
    assert p["address"] == [{"use": "home", "city": "Cincinnati"}, {"use": "old", "city": "Dayton", "period": {"end": "2020-01-01"}}]
    assert [(n["use"], n["given"]) for n in p["name"]] == [("usual", ["Ann"]), ("anonymous", ["Annie"]), ("nickname", ["Nan"])]


def test_an_organization_has_no_home():
    found = request_to_fhir._not_at_home({"telecom": [{"system": "phone", "value": "1", "use": "home"}], "address": [{"use": "work", "city": "X"}]})
    assert found == {"telecom": [{"system": "phone", "value": "1"}], "address": [{"use": "work", "city": "X"}]}


def test_the_order_says_what_kind_of_phone_and_address():
    who = one(order({"PID-13": "^PRN^CP^^1^513^5550142", "PID-11": "1 Main St^^Cincinnati^OH^45202^USA^BA", "PID-5": "Lee^Ann^^^^^D", "PID-8": "A"})[0], "Patient")
    assert who["telecom"] == [{"system": "phone", "value": "513-5550142", "use": "mobile"}]
    assert (who["address"][0]["use"], who["name"][0]["use"], who["gender"]) == ("old", "usual", "other")
    of = lambda phone: one(order({"PID-13": phone})[0], "Patient").get("telecom")
    assert of("555-0142^NET^Internet^a@example.org") == [{"system": "email", "value": "a@example.org"}]
    assert of("a@example.org^NET^Internet") == [{"system": "email", "value": "a@example.org"}]
    assert of("^^^^^^^^^^^513 555 0142") == of("513 555 0142") == [{"system": "phone", "value": "513 555 0142", "use": "home"}]
    assert one(order({"PID-13": "^WPN^FX^^1^513^5550142"})[0], "Patient")["telecom"] == [{"system": "fax", "value": "513-5550142", "use": "work"}]


def test_an_unknown_sex_is_not_sent_as_another_one():
    assert 'code="F"' in fhir_to_ccda._sex({"gender": "female"}) and 'code="UN"' in fhir_to_ccda._sex({"gender": "other"})
    for p in ({}, {"gender": "unknown"}):
        assert 'nullFlavor="NI"' in fhir_to_ccda._sex(p) and " code=" not in fhir_to_ccda._sex(p)
    assert 'nullFlavor="NI"' in fhir_to_ccda.build_referral_note(rich={"patient": {"given": "A", "family": "B"}})[0]


# ------------------------------------------- procedures and results in an answer
def answer(section: str, entry: str) -> list[dict]:
    need_messages()
    note = (MESSAGES / "07-outcome" / "document.xml").read_text("utf-8")
    xsi = 'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
    more = (f'<component><section {xsi}><code code="{section}" codeSystem="2.16.840.1.113883.6.1"/><text>x</text>'
            f"<entry>{entry}</entry></section></component>")
    b = ccda_to_fhir.transform_consultation_note(note.replace("<structuredBody>", "<structuredBody>" + more, 1), referral_id="R")
    return every(b, "Procedure") + every(b, "Observation")


def procedure(state: str = '<statusCode code="completed"/>', when: str = '<effectiveTime value="20270210"/>', more: str = "", mood: str = "EVN") -> list[dict]:
    return answer("47519-4", f'<procedure classCode="PROC" moodCode="{mood}"{more}><id root="2.999.1" extension="P-1"/>'
                             f'<code code="80146002" codeSystem="2.16.840.1.113883.6.96"/>{state}{when}</procedure>')


@pytest.mark.parametrize("code, status", [*((c, t[0][1]) for c, t in published("CF-ProcedureStatus").items()), ("held", "unknown")])
def test_a_procedure_has_the_status_that_the_sender_gave(code, status):
    (p,) = procedure(f'<statusCode code="{code}"/>')
    assert (p["status"], p["performedDateTime"], p["identifier"]) == (status, "2027-02-10", [{"system": "urn:oid:2.999.1", "value": "P-1"}])


def test_a_procedure_that_was_not_done_is_not_shown_as_done():
    (p,) = procedure(more=' negationInd="true"')
    assert p["status"] == "not-done"
    assert procedure("")[0]["status"] == "unknown"
    assert not procedure('<statusCode code="nullified"/>') and not procedure(mood="INT") and not procedure(mood="RQO")


def test_when_a_procedure_was_done():
    assert procedure(when='<effectiveTime><low value="20270210"/><high value="202702111530-0500"/></effectiveTime>')[0]["performedPeriod"] == {
        "start": "2027-02-10", "end": "2027-02-11T15:30:00-05:00"}
    both = lambda a, b: procedure(when=f'<effectiveTime><low value="{a}"/><high value="{b}"/></effectiveTime>')[0].get("performedPeriod")
    assert both("202702101530-0500", "202702101000-0500") is None                       # FHIR refuses an end before its start, also on one day
    assert both("202702110030+0000", "202702102000-0500")     # later by the clock
    for a, b, same in (("20270210", "202702", "2027-02"), ("202702", "20270210", "2027-02"), ("20200615", "2020", "2020"),
                       ("202702101530-0500", "20270210", "2027-02-10"), ("20270210", "202702101000-0500", "2027-02-10")):
        assert both(a, b) == {"start": same, "end": same}        # HL7's validator refuses two ends of which one is more exact
    assert procedure(when='<effectiveTime value="202702101530+2300"/>')[0]["performedDateTime"] == "2027-02-10"     # there is no such zone
    assert procedure(when='<effectiveTime value="2027-02-10"/>')[0]["performedDateTime"] == "2027-02-10"
    assert procedure(when='<effectiveTime value="202702101530"/>')[0]["performedDateTime"] == "2027-02-10"     # no zone: only the day
    for nothing in ("", '<effectiveTime value="20271340"/>', '<effectiveTime nullFlavor="UNK"/>', '<effectiveTime><low value="2027"/><high value="2026"/></effectiveTime>'):
        (p,) = procedure(when=nothing)
        assert p["_performedDateTime"]["extension"][0]["valueCode"] == "unknown" and "performedDateTime" not in p and "performedPeriod" not in p


UCUM = lambda unit: {"unit": unit, "system": "http://unitsofmeasure.org", "code": unit}


def result(value: str = "", state: str = "completed", more: str = "") -> dict:
    (o,) = answer("30954-2", f'<observation classCode="OBS" moodCode="EVN"><code code="4548-4" codeSystem="2.16.840.1.113883.6.1"/><statusCode code="{state}"/>'
                             f'<effectiveTime value="20270210"/>{value}{more}</observation>')
    return o


@pytest.mark.parametrize("code, status", [*((c, t[0][1]) for c, t in published("CF-ResultStatus").items()), ("new", "unknown")])
def test_a_result_has_the_status_that_the_sender_gave(code, status):
    assert (result(state=code)["status"], result()["effectiveDateTime"]) == (status, "2027-02-10")


@pytest.mark.parametrize("value, found", [
    ('<value xsi:type="PQ" value="7.1" unit="%"/>', {"valueQuantity": {"value": 7.1} | UCUM("%")}),
    ('<value xsi:type="REAL" value="-3"/>', {"valueQuantity": {"value": -3}}),
    ('<value xsi:type="INT" value="4"/>', {"valueInteger": 4}),
    ('<value xsi:type="ST">negative</value>', {"valueString": "negative"}),
    ('<value xsi:type="PQ" value="&gt;100" unit="mg"/>', {"valueString": ">100 mg"}),
    ('<value xsi:type="CD" code="55561003" codeSystem="2.16.840.1.113883.6.96" displayName="Active"/>',
     {"valueCodeableConcept": {"coding": [{"system": "http://snomed.info/sct", "code": "55561003"}], "text": "Active"}}),
    ('<value xsi:type="IVL_PQ"><low value="1" unit="mg"/><high value="2" unit="mg"/></value>',
     {"valueRange": {"low": {"value": 1} | UCUM("mg"), "high": {"value": 2} | UCUM("mg")}}),
    ('<value xsi:type="IVL_PQ"><low value="0" unit="mg"/><high value="0.5" unit="mg" inclusive="false"/></value>',
     {"valueQuantity": {"value": 0.5, "comparator": "<"} | UCUM("mg")}),
    ('<value xsi:type="IVL_PQ"><low value="500" unit="mg"/><high nullFlavor="PINF"/></value>', {"valueQuantity": {"value": 500, "comparator": ">="} | UCUM("mg")}),
    ('<value xsi:type="RTO_PQ_PQ"><numerator value="1"/><denominator value="64"/></value>',
     {"valueRatio": {"numerator": {"value": 1}, "denominator": {"value": 64}}}),
    ('<value xsi:type="TS" value="20270210"/>', {"valueDateTime": "2027-02-10"}),
    ('<value xsi:type="ED">No fracture seen.</value>', {"valueString": "No fracture seen."}),
    ('<value xsi:type="CD" nullFlavor="OTH"><originalText>Streptococcus mutans</originalText></value>', {"valueString": "Streptococcus mutans"}),
    ('<value xsi:type="PQ" nullFlavor="OTH"><translation nullFlavor="OTH"><originalText>25 drops</originalText></translation></value>', {"valueString": "25 drops"}),
    ('<value xsi:type="PQ" nullFlavor="OTH"><translation value="25" nullFlavor="OTH"><originalText>customUnits</originalText></translation></value>',
     {"valueQuantity": {"value": 25, "unit": "customUnits"}}),
    ('<value xsi:type="CD" code="X1"/>', {"valueCodeableConcept": {"text": "X1"}}),
    ('<value xsi:type="CD" nullFlavor="OTH"><translation code="X1"/></value>', {"valueCodeableConcept": {"text": "X1"}}),
    ('<value xsi:type="IVL_TS"><low value="20270101"/><high value="20270102"/></value>', {"valuePeriod": {"start": "2027-01-01", "end": "2027-01-02"}}),
    ('<value xsi:type="IVL_PQ"><low value="5" unit="mg"/><high value="&gt;9" unit="mg"/></value>', {"valueString": "low 5 mg; high >9 mg"}),
    ('<value xsi:type="CD" code="55561003" codeSystem="2.16.840.1.113883.6.96"><originalText>Words that say more</originalText></value>',
     {"valueCodeableConcept": {"coding": [{"system": "http://snomed.info/sct", "code": "55561003"}], "text": "Words that say more"}}),
    ('<value xsi:type="PQ" nullFlavor="UNK"/>', {})])
def test_the_value_of_a_result(value, found):
    o = result(value)
    assert {k: v for k, v in o.items() if k.startswith("value")} == found


def test_what_a_result_means():
    o = result(more='<interpretationCode code="H" codeSystem="2.16.840.1.113883.5.83"/><methodCode displayName="By hand"/><targetSiteCode displayName="Finger"/>')
    assert o["interpretation"][0]["coding"][0]["code"] == "H" and (o["method"]["text"], o["bodySite"]["text"]) == ("By hand", "Finger")
    assert procedure(when='<targetSiteCode displayName="Jaw"/>')[0]["bodySite"] == [{"text": "Jaw"}]


def test_what_is_not_carried_from_an_answer_is_told():
    need_messages()
    code = '<code code="4548-4" codeSystem="2.16.840.1.113883.6.1" displayName="A1c"/>'
    for entry, word in ((f'<observation negationInd="true">{code}</observation>', "denies"), ('<observation><value>7</value></observation>', "without a code"),
                        (f'<observation>{code}<value nullFlavor="UNK"/></observation>', "could not be read"),
                        (f'<observation>{code}<effectiveTime><low value="202702101530-0500"/><high value="202702101000-0500"/></effectiveTime></observation>', "ends before"),
                        (f'<observation>{code}<value xsi:type="IVL_PQ" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><low value="1" inclusive="false"/><high value="2"/></value></observation>', "not part of it"),
                        (f'<observation>{code}<statusCode code="nullified"/></observation>', "mistake"), (f'<observation moodCode="INT">{code}</observation>', "planned")):
        note = (MESSAGES / "07-outcome" / "document.xml").read_text("utf-8").replace("<structuredBody>", "<structuredBody><component><section>"
            f'<code code="30954-2"/><entry>{entry}</entry></section></component>', 1)
        told: list[str] = []
        b = ccda_to_fhir.transform_consultation_note(note, referral_id="R", loss_notes=told)
        assert len(told) == 1 and word in told[0], told
        assert len(every(b, "Observation")) == (word in ("could not be read", "ends before", "not part of it"))


def test_a_result_over_no_time_is_at_one_moment():
    (o,) = answer("30954-2", '<observation><code code="4548-4" codeSystem="2.16.840.1.113883.6.1"/><effectiveTime><low value="20270210"/><high value="20270210"/></effectiveTime></observation>')
    assert o["effectiveDateTime"] == "2027-02-10" and "effectivePeriod" not in o


# ------------------------------------------------------------ in a referral
def told(old: str, new: str, order: str = "") -> tuple[dict, str]:
    """The first reference referral, with its order, and a change in the document."""
    need_messages()
    note = (MESSAGES / "01-request-coded" / "document.xml").read_text("utf-8")
    assert old in note
    done = adapter().handle_inbound(envelope("01-request-coded") | {"hl7v2": raw("01-request-coded") + order, "documents": [
        {"id": "note.xml", "mime_type": "text/xml", "content": note.replace(old, new, 1)}]})
    return done["bundle"], " ".join(done["loss_notes"])


def test_a_confidential_address_does_not_travel_without_its_mark():
    b, loss = told("<patient>", '<addr use="CONF"><streetAddressLine>5 Shelter Rd</streetAddressLine></addr><patient>')
    coded = json.dumps([e["resource"] for e in b["entry"] if e["resource"]["resourceType"] != "DocumentReference"])
    assert "Shelter" not in coded + loss and "marked as confidential" in loss


HIDDEN = ('<addr use="CONF"><streetAddressLine>5 Shelter Rd</streetAddressLine><city>Hidden</city></addr><telecom use="CONF" value="tel:+1-999-555-0111"/>')


def pid(street: str, phone: str) -> str:
    row = next(x for x in raw("01-request-coded").split("\r") if x.startswith("PID")).split("|")
    row += [""] * (14 - len(row))
    row[11], row[13] = street, phone
    return "|".join(row)


@pytest.mark.parametrize("keep", [True, False])
def test_a_confidential_address_does_not_come_back_through_the_order(keep):
    """Also if the note has no other address, and if the order writes it in another way."""
    need_messages()
    note = (MESSAGES / "01-request-coded" / "document.xml").read_text("utf-8")
    role = note[note.index("<patientRole>"):note.index("<patient>")]
    note = note.replace(role, (role if keep else re.sub(r"<addr.*?</addr>|<telecom[^>]*/>", "", role, flags=re.S)) + HIDDEN, 1)
    old = next(x for x in raw("01-request-coded").split("\r") if x.startswith("PID"))
    for street, phone in (("5 Shelter Rd^^Hidden^OH", "^PRN^PH^^1^999^5550111"), ("5 SHELTER ROAD^^Hidden^OH", "999-555-0111")):
        done = adapter().handle_inbound(envelope("01-request-coded") | {"hl7v2": raw("01-request-coded").replace(old, pid(street, phone)),
            "documents": [{"id": "note.xml", "mime_type": "text/xml", "content": note},
                          {"id": "two.xml", "mime_type": "text/xml", "content": note.replace(' use="CONF"', "").replace("<title>", "<title>Second ", 1)}]})
        said = json.dumps([e["resource"] for e in done["bundle"]["entry"] if e["resource"]["resourceType"] != "DocumentReference"]) + " ".join(done["loss_notes"])
        assert not re.search("shelter|5550111|555-0111", said, re.I)
        assert "marked as confidential" in said and "Not read in the order" in said and "PID-11" in said
        assert ("address" in one(done["bundle"], "Patient")) == keep


NS3 = 'xmlns="urn:hl7-org:v3"'


def doc(inside: str, more: str = ""):
    return ccda_to_fhir.parse_cda(f"<ClinicalDocument {NS3}><recordTarget><patientRole>{inside}<patient/></patientRole></recordTarget>{more}</ClinicalDocument>")


def adr(street: str, use: str = "HP") -> str:
    return f'<addr use="{use}"><streetAddressLine>{street}</streetAddressLine></addr>'


@pytest.mark.parametrize("hidden, again", [("P.O. Box 12", "PO Box 12"), ("5 Shelter Rd", "Five Shelter Rd"), ("5 N Shelter Rd", "05 North Shelter Road"),
                                          ("Shelter House", "SHELTER HOUSE"), ("5 Shelter Rd", "")])
def test_another_note_can_not_bring_a_confidential_address_back(hidden, again):
    """In whatever order the notes stand, and however it is written. What the marking note has without a mark stays good."""
    own = "1 Main St"
    for turn in (1, -1):
        marking, other = doc(adr(hidden, "HP conf") + adr(own)), doc(adr(again) + adr("1 Main Street"))
        assert ccda_to_fhir.keep_confidential([marking, other][::turn], []) == {"addr"}
        kept = [ccda_to_fhir._build_patient(x.find(".//v3:patientRole", ccda_to_fhir.NS))["address"] for x in (marking, other)]
        assert [[a["line"] for a in k] for k in kept] == [[["1 Main St"]], [["1 Main Street"]]]


def test_a_confidential_phone_is_known_by_its_digits():
    a, b = doc('<telecom use="CONF" value="tel:+1-999-555-0111"/>'), doc("", '<author><telecom value="tel:(999)555-0111;ext=12"/><telecom value="tel:(999)555-0112"/><telecom value="tel:999-555-0111 x3"/></author>')
    loss: list[str] = []
    assert ccda_to_fhir.keep_confidential([a, b], loss) == {"telecom"} and len(loss) == 2
    assert [ccda_to_fhir.is_confidential(t) for t in b.iter("{urn:hl7-org:v3}telecom")] == [True, False, True]


def test_a_practice_near_a_confidential_address_keeps_its_own():
    x = doc(adr("100 N Shelter Rd", "CONF") + adr("5 St Mary", "CONF"), "<author>" + adr("100 N High St", "WP") + adr("5 St John Ave", "WP") + adr("100 North Shelter Road", "WP") + adr("100 N Shelter Rd, Apt 4", "WP") + "</author>")
    ccda_to_fhir.keep_confidential([x], [])
    assert [ccda_to_fhir.is_confidential(a) for a in x.find("v3:author", ccda_to_fhir.NS)] == [False, False, True, True]


def test_no_field_of_the_order_repeats_a_confidential_address():
    need_messages()
    lines = [x for x in raw("01-request-coded").split("\r") if x]
    find = lambda name: next((x for x in lines if x.startswith(name)), name)
    def fill(name, fields):
        row = find(name).split("|")
        row += [""] * (50 - len(row))
        for n, text in fields.items():
            row[n] = text
        return "|".join(row)
    secret = {"PID": dict.fromkeys((11, 12, 13, 14, 23, 40), "SECRET 5550111"), "IN1": dict.fromkeys((5, 6, 7, 19, 44), "SECRET 5550111")}
    order = "\r".join(fill(x[:3], secret[x[:3]]) if x[:3] in secret else x for x in lines + ([] if find("IN1") != "IN1" else ["IN1|1"])) + "\r"
    note = (MESSAGES / "01-request-coded" / "document.xml").read_text("utf-8").replace("<patient>", HIDDEN + "<patient>", 1)
    done = adapter().handle_inbound(envelope("01-request-coded") | {"hl7v2": order, "documents": [{"id": "n.xml", "mime_type": "text/xml", "content": note}]})
    said = json.dumps([e["resource"] for e in done["bundle"]["entry"] if e["resource"]["resourceType"] != "DocumentReference"]) + " ".join(done["loss_notes"])
    assert "SECRET" not in said and "5550111" not in said and "IN1-19" in said and "PID-40" in said


def test_an_address_that_ends_this_year_is_still_good():
    since = {"city": "Lima", "period": {"start": "2020-06-15"}}
    assert request_to_fhir._is_among({"city": "Lima", "state": "OH"}, [since])         # the dates are no words of the address
    over = lambda end: request_to_fhir._is_over({"period": {"end": end}}, "2027-02-02")
    assert [over(x) for x in ("2026", "2027-01", "2027-02-01", "2027", "2027-02", "2027-02-02")] == [True] * 3 + [False] * 3
    assert not request_to_fhir._is_over({}, "2027-02-02")


def test_a_confidential_address_of_somebody_else_or_in_an_answer_is_told():
    _, loss = told("<representedOrganization>", '<addr use="CONF"><city>Hidden</city></addr><representedOrganization>')
    assert "another person or of an organization is marked as confidential" in loss and "Hidden" not in loss
    need_messages()
    note = (MESSAGES / "07-outcome" / "document.xml").read_text("utf-8").replace("<patient>", HIDDEN + "<patient>", 1)
    found: list[str] = []
    b = ccda_to_fhir.transform_consultation_note(note, referral_id="R", loss_notes=found)
    assert "marked as confidential" in " ".join(found) and "Shelter" not in json.dumps(every(b, "Patient"))


def test_an_address_whose_time_is_over_is_not_the_address():
    need_messages()
    f = next(x for x in raw("01-request-coded").split("\r") if x.startswith("PID")).split("|")[11].split("^")
    note = (MESSAGES / "01-request-coded" / "document.xml").read_text("utf-8")
    mine = re.search(r"<addr.*?</addr>", note[note.index("<patientRole>"):], re.S)[0]
    over = (f'<addr use="HP"><streetAddressLine>{f[0]}</streetAddressLine><city>{f[2]}</city><state>{f[3]}</state><postalCode>{f[4]}</postalCode>'
            '<useablePeriod><low value="2010"/><high value="2020"/></useablePeriod></addr>')
    _, loss = told(mine, '<addr use="HP"><streetAddressLine>77 New St</streetAddressLine><city>Lima</city></addr>' + over)
    assert "another address than the note" in loss


def test_an_organization_in_a_referral_has_no_home():
    b, _ = told("<representedOrganization>", "<representedOrganization><!-- -->")
    note = (MESSAGES / "01-request-coded" / "document.xml").read_text("utf-8")
    inside = re.search(r"<representedOrganization>.*?</representedOrganization>", note, re.S)[0]
    b, _ = told(inside, re.sub(r'<(addr|telecom) use="[A-Z]+"', r'<\1 use="HP"', inside))
    who = [o for o in every(b, "Organization") if o.get("address") or o.get("telecom")]
    assert who and not any(x.get("use") == "home" for o in who for x in o.get("address", []) + o.get("telecom", []))


def test_the_orders_phone_is_compared_by_its_digits_and_an_old_address_is_not_the_address():
    found = request_to_fhir._is_among({"system": "phone", "value": "513-5550145"}, [{"system": "pager", "value": "+1-513-555-0145"}])
    assert found and not request_to_fhir._is_among({"city": "Dayton"}, [{"city": "Lima", "period": {"end": "2020-01-01"}}])
    need_messages()
    f = next(x for x in raw("01-request-coded").split("\r") if x.startswith("PID")).split("|")[11].split("^")
    old = f'<addr use="BAD"><streetAddressLine>{f[0]}</streetAddressLine><city>{f[2]}</city><state>{f[3]}</state><postalCode>{f[4]}</postalCode></addr>'
    note = (MESSAGES / "01-request-coded" / "document.xml").read_text("utf-8")
    mine = re.search(r"<addr.*?</addr>", note[note.index("<patientRole>"):], re.S)[0]
    _, loss = told(mine, '<addr use="HP"><streetAddressLine>77 New St</streetAddressLine><city>Lima</city></addr>' + old)
    assert "another address than the note" in loss


def test_an_allergy_in_an_iam_beside_a_document_is_told():
    b, loss = told("<patient>", "<patient>", "IAM|1|DA|^Penicillin|SV|Hives\rIAM|2|DA|^Latex||||||||||||||I\rIAM|3|DA|^Codeine||||||||2001||||||U\rIAM|4|DA||||||||||||Reporter^Rita\r")
    notes = " ".join(n["text"] for n in one(b, "ServiceRequest")["note"])
    assert "Allergy: Penicillin (Hives; severity: SV)" in notes and "Latex (the order marks it as deleted or not active)" in notes
    assert "Codeine (the order says: Unconfirmed)" in notes and "Allergy: sent without a name" in notes
    assert "IAM-14 (not repeated here)" in loss and "Rita" not in loss + notes
    assert "IAM-11: 2001" in loss and not re.search(r"does not read: [^.]*IAM[.,]", loss)


def test_a_problem_called_active_with_an_end_date_is_not_called_resolved():
    look = request_to_fhir.STILL_THERE
    assert "active" in look
    need_messages()
    note = (MESSAGES / "01-request-coded" / "document.xml").read_text("utf-8")
    status = ('<entryRelationship typeCode="REFR"><observation classCode="OBS" moodCode="EVN"><code code="33999-4" codeSystem="2.16.840.1.113883.6.1"/>'
              '<value xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="CD" code="55561003" codeSystem="2.16.840.1.113883.6.96"/></observation></entryRelationship>')
    first = re.search(r"<observation[^>]*>(?:(?!</observation>).)*?<effectiveTime>\s*<low[^>]*/>\s*</effectiveTime>(?:(?!<observation).)*?</observation>", note, re.S)[0]
    b, _ = told(first, re.sub(r"(<low[^>]*/>)", r'\1<high value="20200101"/>', first, count=1).replace("</observation>", status + "</observation>"))
    (over,) = [c for c in every(b, "Condition") if c.get("abatementDateTime")]
    assert over["clinicalStatus"]["coding"][0]["code"] == "inactive"


def referral(old: str, new: str) -> dict:
    need_messages()
    note = (MESSAGES / "01-request-coded" / "document.xml").read_text("utf-8")
    assert old in note
    return adapter().handle_inbound(note.replace(old, new, 1).encode())["bundle"]


def test_the_intent_of_a_medicine_is_as_hl7_says():
    b = referral('<substanceAdministration classCode="SBADM" moodCode="EVN"', '<substanceAdministration classCode="SBADM" moodCode="INT"')
    found = [m["intent"] for m in every(b, "MedicationRequest")]
    assert found.count("order") == 1 and set(found) == {"order", "plan"}


def test_a_problem_that_is_over_without_a_date_says_so():
    b = adapter().handle_inbound(re.sub(r'(<observation[^>]*>(?:(?!</?observation).)*?<effectiveTime>\s*<low[^>]*/>)', r'\1<high nullFlavor="UNK"/>',
        (MESSAGES / "01-request-coded" / "document.xml").read_text("utf-8"), count=1, flags=re.S).encode())["bundle"] if MESSAGES.is_dir() else need_messages()
    over = [c for c in every(b, "Condition") if "_abatementDateTime" in c]
    assert len(over) == 1 and over[0]["clinicalStatus"]["coding"][0]["code"] == "resolved" and "abatementDateTime" not in over[0]
