"""The bridge's mapping comes from HL7's two guides: the tables are HL7's files, and each step beyond them is written down."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from kidney import MESSAGES, adapter, envelope, need_messages, raw
from ode_adapter import ccda_to_fhir, fhir_to_ccda, hl7_maps, request_to_fhir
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
    assert asked - used == {"R-6"} and used <= asked            # R-6 is about the workflow: 360x-cow-crosswalk.md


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
    assert both("202702110030+0000", "202702102000-0500") and both("20270210", "202702")     # later by the clock, and the same month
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
                        (f'<observation>{code}<statusCode code="nullified"/></observation>', "mistake"), (f'<observation moodCode="INT">{code}</observation>', "planned")):
        note = (MESSAGES / "07-outcome" / "document.xml").read_text("utf-8").replace("<structuredBody>", "<structuredBody><component><section>"
            f'<code code="30954-2"/><entry>{entry}</entry></section></component>', 1)
        told: list[str] = []
        b = ccda_to_fhir.transform_consultation_note(note, referral_id="R", loss_notes=told)
        assert len(told) == 1 and word in told[0], told
        assert len(every(b, "Observation")) == (word == "could not be read")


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
    b, _ = told("<patient>", "<patient>", "IAM|1|DA|^Penicillin|SV|Hives\rIAM|2|DA|^Latex||||||||||||||I\r")
    notes = " ".join(n["text"] for n in one(b, "ServiceRequest")["note"])
    assert "Allergy: Penicillin (Hives)" in notes and "Latex (the order marks it as deleted or not active)" in notes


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
