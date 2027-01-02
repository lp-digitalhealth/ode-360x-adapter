"""The bridge's mapping comes from HL7's two guides: the tables are HL7's files, and each step beyond them is written down."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from kidney import MESSAGES, adapter, need_messages
from ode_adapter import ccda_to_fhir, fhir_to_ccda, hl7_maps, request_to_fhir
from ode_adapter.hl7_maps import BEYOND, FOLDER, names, published, table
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


def test_what_we_add_is_not_already_in_hl7s_table():
    for number, (name, more) in BEYOND.items():
        systems = {t[0] for targets in published(name).values() for t in targets if "use" not in t[0]}
        (system,) = systems
        assert not set(more) & set(names(name, system)), f"{number}: HL7 has it now. Take it out, here and in for-hl7.md"


# ------------------------------------------------------- what is written down
def numbers(text: str) -> set[str]:
    return set(re.findall(r"\b(?:CDA|V2)-\d+\b", text))


def test_each_step_beyond_a_guide_has_a_draft_for_hl7():
    drafts = re.findall(r"^### ((?:CDA|V2)-\d+)\. .* \((?:Gap|Fault|Question)\)$", read("for-hl7.md"), re.M)
    assert len(drafts) == len(set(drafts)) == len(re.findall("^### ", read("for-hl7.md"), re.M))
    used = set(BEYOND) | numbers(read("ccda-to-fhir.md")) | numbers(read("v2-to-fhir.md"))
    for file in CODE.glob("*.py"):
        used |= numbers(file.read_text("utf-8"))
    assert used <= set(drafts)
    assert set(drafts) - used == {"CDA-10"}          # a question between the two guides; the bridge follows both
    for part in re.split(r"^### ", read("for-hl7.md"), flags=re.M)[1:]:
        assert "**To ask:**" in part and "**The bridge:**" in part and "**The guide" in part, part[:20]


def test_each_row_of_the_c_cda_table_says_how_it_stands():
    said = [line.rstrip("| ").rsplit("|", 1)[1].strip() for line in read("ccda-to-fhir.md").split("## Patient", 1)[1].splitlines()
            if line.startswith("| ") and not line.startswith(("| C-CDA |", "| FHIR |", "| The guide's page |"))]
    assert len(said) > 60
    for word in said:
        assert re.fullmatch(r"Same|In words|Not yet|Ours: .+|Beyond: (CDA-\d+(, )?)+", word), word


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
    assert not published("table-hl70063-to-v3-rolecode").get("") and "unknown" not in published("FC-AdministrativeGender")
    assert "https" not in published("CF-TelecomType") and "sms" not in published("CF-TelecomType")
    assert published("CF-NameUse")["L"][0][1] == "usual" and published("table-hl70200-to-name-use")["L"][0][1] == "official"
    assert not list(FOLDER.glob("*/*0438*")) and fields["IAM-17"]


# --------------------------------------------------------------- the patient
def patient(inside: str = "", person: str = "") -> dict:
    return ccda_to_fhir._build_patient(ccda_to_fhir.parse_cda(
        f'<ClinicalDocument xmlns="urn:hl7-org:v3">{inside}<patient><name use="L"><given>Ann</given><family>Lee</family></name>{person}</patient></ClinicalDocument>'))


@pytest.mark.parametrize("code, gender", [*((c, t[0][1]) for c, t in published("CF-AdministrativeGender").items() if t), ("X", "unknown")])
def test_sex(code, gender):
    assert patient(person=f'<administrativeGenderCode code="{code}"/>')["gender"] == gender


def test_phones_by_their_scheme_and_use():
    said = [("tel:+1-513-555-0142", "HP"), ("tel:5135550143", "MC"), ("tel:5135550144", "PG"), ("fax:5135550145", "WP"), ("mailto:a@example.org", "H"),
            ("https://example.org/a", "WP"), ("513-555-0146", ""), ("tel:5135550147", "XX BAD"), ("tel:", "HP"), ("urn:x", "")]
    found = patient("".join(f'<telecom value="{v}" use="{u}"/>' for v, u in said))["telecom"]
    assert [(t["system"], t["value"], t.get("use")) for t in found] == [
        ("phone", "+1-513-555-0142", "home"), ("phone", "5135550143", "mobile"), ("pager", "5135550144", "mobile"), ("fax", "5135550145", "work"),
        ("email", "a@example.org", "home"), ("url", "https://example.org/a", "work"), ("phone", "513-555-0146", None), ("phone", "5135550147", "old")]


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
    assert one(order({"PID-13": "^WPN^FX^^1^513^5550142"})[0], "Patient")["telecom"] == [{"system": "fax", "value": "513-5550142", "use": "work"}]


def test_an_unknown_sex_is_not_sent_as_another_one():
    assert 'code="F"' in fhir_to_ccda._sex({"gender": "female"}) and 'code="UN"' in fhir_to_ccda._sex({"gender": "other"})
    for p in ({}, {"gender": "unknown"}):
        assert 'nullFlavor="UNK"' in fhir_to_ccda._sex(p) and " code=" not in fhir_to_ccda._sex(p)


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


@pytest.mark.parametrize("code, status", [*((c, t[0][1]) for c, t in published("CF-ProcedureStatus").items()), *BEYOND["CDA-2"][1].items(), ("new", "unknown")])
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
    assert procedure(when='<effectiveTime value="202702101530"/>')[0]["performedDateTime"] == "2027-02-10"     # no zone: only the day
    for nothing in ("", '<effectiveTime value="20271340"/>', '<effectiveTime nullFlavor="UNK"/>', '<effectiveTime><low value="2027"/><high value="2026"/></effectiveTime>'):
        (p,) = procedure(when=nothing)
        assert p["_performedDateTime"]["extension"][0]["valueCode"] == "unknown" and "performedDateTime" not in p and "performedPeriod" not in p


def result(value: str = "", state: str = "completed", more: str = "") -> dict:
    (o,) = answer("30954-2", f'<observation classCode="OBS" moodCode="EVN"><code code="4548-4" codeSystem="2.16.840.1.113883.6.1"/><statusCode code="{state}"/>'
                             f'<effectiveTime value="20270210"/>{value}{more}</observation>')
    return o


@pytest.mark.parametrize("code, status", [*((c, t[0][1]) for c, t in published("CF-ResultStatus").items()), ("new", "unknown")])
def test_a_result_has_the_status_that_the_sender_gave(code, status):
    assert (result(state=code)["status"], result()["effectiveDateTime"]) == (status, "2027-02-10")


@pytest.mark.parametrize("value, found", [
    ('<value xsi:type="PQ" value="7.1" unit="%"/>', {"valueQuantity": {"value": 7.1, "unit": "%"}}),
    ('<value xsi:type="REAL" value="-3"/>', {"valueQuantity": {"value": -3}}),
    ('<value xsi:type="INT" value="4"/>', {"valueInteger": 4}),
    ('<value xsi:type="ST">negative</value>', {"valueString": "negative"}),
    ('<value xsi:type="PQ" value="&gt;100" unit="mg"/>', {"valueString": ">100"}),
    ('<value xsi:type="CD" code="55561003" codeSystem="2.16.840.1.113883.6.96" displayName="Active"/>',
     {"valueCodeableConcept": {"coding": [{"system": "http://snomed.info/sct", "code": "55561003"}], "text": "Active"}}),
    ('<value xsi:type="IVL_PQ"><low value="1" unit="mg"/><high value="2" unit="mg"/></value>',
     {"valueRange": {"low": {"value": 1, "unit": "mg"}, "high": {"value": 2, "unit": "mg"}}}),
    ('<value xsi:type="PQ" nullFlavor="UNK"/>', {})])
def test_the_value_of_a_result(value, found):
    o = result(value)
    assert {k: v for k, v in o.items() if k.startswith("value")} == found


def test_what_a_result_means():
    o = result(more='<interpretationCode code="H" codeSystem="2.16.840.1.113883.5.83"/>')
    assert o["interpretation"][0]["coding"][0]["code"] == "H"


# ------------------------------------------------------------ in a referral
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
