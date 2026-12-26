"""One test for each row of spec/mapping/v2-to-fhir.md: what an order says, and where it goes."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from kidney import adapter, envelope, need_messages
from test_request_to_fhir import every, one

TABLE = Path(__file__).resolve().parents[2] / "spec" / "mapping" / "v2-to-fhir.md"
CDC = "urn:oid:2.16.840.1.113883.6.238"
LETTER = {"id": "letter.txt", "mime_type": "text/plain", "content": "Please see this patient."}


def order(changes: dict[str, str], extra: str = "", *, note: bool = False) -> tuple[dict, str]:
    """The reference order with these fields, and only a letter beside it."""
    need_messages()
    env = envelope("01-request-coded")
    lines, seen = [], set()
    for line in filter(None, env["hl7v2"].split("\r")):
        f = line.split("|")
        for field, value in changes.items():
            name, n = field.split("-")
            if f[0] == name and field not in seen:
                n = int(n) - (name == "MSH")
                f += [""] * (n + 1 - len(f))
                f[n] = value
                seen.add(field)
        lines.append("|".join(f))
    assert seen == set(changes)
    result = adapter().handle_inbound(env | {"hl7v2": "\r".join([*lines, *filter(None, [extra])]) + "\r"} | ({} if note else {"documents": [LETTER]}))
    return result["bundle"], " ".join(result["loss_notes"])


def follow(b: dict, reference: dict) -> dict:
    return next(e["resource"] for e in b["entry"] if e["fullUrl"] == reference["reference"])


def noted(b: dict) -> str:
    return " ".join(n["text"] for n in one(b, "ServiceRequest").get("note", []))


def race_like(b: dict, kind: str) -> dict:
    (found,) = [x for x in one(b, "Patient")["extension"] if x["url"].endswith("us-core-" + kind)]
    return found["extension"][0]["valueCoding"]


def orc_2(b, _):
    for r in (one(b, "ServiceRequest"), one(b, "Task")):
        assert [(i["system"], i["value"]) for i in r["identifier"]] == [
            ("urn:ohia:referral-id", "R-77"), ("urn:oid:2.999.5", "R-77")] and "PLAC" not in str(r)


def orc_9(b, _):
    assert one(b, "ServiceRequest")["authoredOn"] == "2027-02-01T09:30:00-05:00"


def orc_12(b, _):
    role = follow(b, one(b, "ServiceRequest")["requester"])
    assert follow(b, role["practitioner"])["name"][0]["family"] == "Lee" and follow(b, role["organization"])["name"] == "The Kidney and Hypertension Center"


def msh_4(b, _):
    assert follow(b, one(b, "Task")["requester"])["name"] == "Kidney West" and not every(b, "MessageHeader")


def tq1_8(b, _):
    sr = one(b, "ServiceRequest")
    assert sr["occurrencePeriod"] == {"end": "2027-02-10"} == one(b, "Task")["restriction"]["period"] and "occurrenceTiming" not in sr


def tq1_9(b, loss):
    assert "S STAT" in noted(b) and "S STAT" in loss and "priority" not in one(b, "ServiceRequest") and "priority" not in one(b, "Task")


def text(*words: str):
    """In the note, and told to a person."""
    def check(b, loss):
        assert all(w in noted(b) for w in words) and ("passed on as text" in loss or "carried as text" in loss)
    return check


def obr_4(b, loss):
    text("Oral surgery")(b, loss)
    b, loss = order({})
    assert "Referral note" not in noted(b) and "names a service" not in loss


def obr_31(b, _):
    sr = one(b, "ServiceRequest")
    assert sr["code"] == {"text": "Loose teeth; Pain"} and sr["reasonCode"] == [{"text": "Loose teeth; Pain"}]


def nte_3(b, _):
    assert "Needs an interpreter" in noted(b)


def none_of(kind: str, check):
    def both(b, loss):
        assert not every(b, kind)
        check(b, loss)
    return both


def patient(element: str, want):
    def check(b, _):
        assert one(b, "Patient")[element] == want
    return check


def pid_5(b, loss):
    assert one(b, "Patient")["name"] == [{"family": "Brooks", "given": ["Angela"]}]
    assert "more than one name" in loss and "Smith Angie" in loss


def pid_19(b, loss):
    assert "PID-19 (a number, not repeated here)" in loss and "123456789" not in str(b) + loss


def coverage(element: str, want):
    def check(b, _):
        assert every(b, "Coverage")[0][element] == want
    return check


def klass(kind: str, want: str):
    def check(b, _):
        assert {c["type"]["coding"][0]["code"]: c["value"] for c in every(b, "Coverage")[0]["class"]}[kind] == want
    return check


def named_class(kind: str, want: dict):
    def check(b, _):
        found = next(c for c in every(b, "Coverage")[0]["class"] if c["type"]["coding"][0]["code"] == kind)
        assert {k: v for k, v in found.items() if k != "type"} == want
    return check


def period(b, _):
    assert every(b, "Coverage")[0]["period"] == {"start": "2026-02-01", "end": "2028-01-31"}


def in1_16(b, _):
    who = follow(b, every(b, "Coverage")[0]["subscriber"])
    assert who["resourceType"] == "RelatedPerson" and who["name"][0]["family"] == "Reed"


def in1_17(b, _):
    cov = every(b, "Coverage")[0]
    assert cov["relationship"]["coding"][0]["code"] == "child" and follow(b, cov["subscriber"])["relationship"][0]


def in1_36(b, _):
    cov = every(b, "Coverage")[0]
    assert cov["subscriberId"] == "M-5" == cov["identifier"][0]["value"] and cov["identifier"][0]["type"]["coding"][0]["code"] == "MB"


def other(b, loss):
    assert "PID-16: M Married" in loss and "OBR-13: On dialysis" in loss and "PID-20 (a number, not repeated here)" in loss and "DL-9" not in str(b) + loss


ROWS = {
    "ORC-2": ({"ORC-2": "R-77^^2.999.5^ISO", "OBR-2": "R-77^^2.999.5^ISO"}, "", orc_2),
    "ORC-9": ({"ORC-9": "20270201093000-0500"}, "", orc_9),
    "ORC-12": ({"ORC-12": "^Lee^Ann~^Roe^Bob"}, "", orc_12),
    "MSH-4": ({"MSH-4": "Kidney West^2.999.7^ISO"}, "", msh_4),
    "TQ1-7": ({"TQ1-7": "20270205"}, "", text("a first date", "20270205")),
    "TQ1-8": ({"TQ1-8": "20270210"}, "", tq1_8),
    "TQ1-9": ({"TQ1-9": "S^STAT"}, "", tq1_9),
    "TQ1-10": ({"TQ1-10": "before dialysis"}, "", text("a condition", "before dialysis")),
    "TQ1-11": ({"TQ1-11": "call first"}, "", text("an instruction", "call first")),
    "OBR-4": ({"OBR-4": "X1^Oral surgery^L"}, "", obr_4),
    "OBR-31": ({"OBR-31": "^Loose teeth~^Pain"}, "", obr_31),
    "NTE-3": ({}, "NTE|1||Needs an interpreter", nte_3),
    "DG1-3": ({}, "DG1|1||N18.6^End-stage renal disease^I10", none_of("Condition", text("Diagnosis: End-stage renal disease"))),
    "AL1-3": ({}, "AL1|1|DA|7980^Penicillin^RXNORM||Hives~Swelling", none_of("AllergyIntolerance", text("Allergy: Penicillin (Hives, Swelling)"))),
    "PID-3": ({"PID-3": "A-1^^^&2.999.6&ISO^MR"}, "", patient("identifier", [{"system": "urn:oid:2.999.6", "value": "A-1"}])),
    "PID-5": ({"PID-5": "Brooks^Angela~Smith^Angie"}, "", pid_5),
    "PID-7": ({"PID-7": "19680912"}, "", patient("birthDate", "1968-09-12")),
    "PID-8": ({"PID-8": "F"}, "", patient("gender", "female")),
    "PID-10": ({"PID-10": "2028-9^Asian^CDCREC"}, "", lambda b, _: race_like(b, "race") == {"system": CDC, "code": "2028-9", "display": "Asian"} or pytest.fail("race")),
    "PID-11": ({"PID-11": "1 Main St^^Dayton^OH^45402~9 Old Rd^^Troy^OH^45373"}, "",
               patient("address", [{"city": "Dayton", "state": "OH", "postalCode": "45402", "line": ["1 Main St"]}])),
    "PID-13": ({"PID-13": "^PRN^PH^^1^513^5550142~^WPN^PH^^1^513^5550199"}, "", patient("telecom", [{"system": "phone", "value": "513-5550142", "use": "home"}])),
    "PID-15": ({"PID-15": "es^Spanish^ISO639"}, "", lambda b, _: one(b, "Patient")["communication"][0]["language"]["coding"][0]["code"] == "es" or pytest.fail("language")),
    "PID-19": ({"PID-19": "123456789"}, "", pid_19),
    "PID-22": ({"PID-22": "2135-2^Hispanic^CDCREC"}, "", lambda b, _: race_like(b, "ethnicity")["code"] == "2135-2" or pytest.fail("ethnicity")),
    "IN1-2": ({"IN1-2": "^Gold Plan"}, "", klass("plan", "Gold Plan")),
    "IN1-3": ({"IN1-3": "P1^^^&2.999.8&ISO^XX"}, "", lambda b, _: follow(b, every(b, "Coverage")[0]["payor"][0])["identifier"][0]["value"] == "P1" or pytest.fail("payer")),
    "IN1-4": ({"IN1-4": "Acme Health"}, "", lambda b, _: follow(b, every(b, "Coverage")[0]["payor"][0])["name"] == "Acme Health" or pytest.fail("payer")),
    "IN1-8": ({"IN1-8": "G-1"}, "", named_class("group", {"value": "G-1"})),
    "IN1-9": ({"IN1-8": "G-1", "IN1-9": "Acme staff"}, "", named_class("group", {"value": "G-1", "name": "Acme staff"})),
    "IN1-12": ({"IN1-12": "20260201", "IN1-13": "20280131"}, "", period),
    "IN1-13": ({"IN1-12": "20260201", "IN1-13": "20280131"}, "", period),
    "IN1-16": ({"IN1-16": "Reed^Dana", "IN1-17": "PAR^Parent^HL70063"}, "", in1_16),
    "IN1-17": ({"IN1-16": "Reed^Dana", "IN1-17": "PAR^Parent^HL70063"}, "", in1_17),
    "IN1-36": ({"IN1-36": "M-5"}, "", in1_36),
    "Any other field": ({"PID-16": "M^Married", "PID-20": "DL-9", "OBR-13": "On dialysis"}, "", other),
}


@pytest.mark.parametrize("sent, want", [("P-9^Gold Plan", {"value": "P-9", "name": "Gold Plan"}), ("P-9", {"value": "P-9"}),
                                        ("^Gold Plan", {"value": "Gold Plan", "name": "Gold Plan"}), ('""^Gold Plan', {"value": "Gold Plan", "name": "Gold Plan"})])
def test_a_plan_has_its_number_and_its_name(sent, want):
    b, loss = order({"IN1-2": sent})
    named_class("plan", want)(b, loss)


@pytest.mark.parametrize("changes, said", [({"IN1-9": "Acme staff^L^77001"}, "77001"), ({"IN1-9": "^^^^^^^^^77001"}, "77001"), ({"IN1-2": "P-9^Gold^L^ALT-1"}, "ALT-1")])
def test_a_part_of_an_insurance_field_that_is_not_carried_is_told(changes, said):
    b, loss = order(changes)
    assert said in loss and said not in str(every(b, "Coverage"))


def test_every_row_of_the_table_has_a_test():
    rows = re.findall(r"^\| ([A-Z0-9]{3}-\d+|Any other field) \|", TABLE.read_text("utf-8"), re.M)
    assert rows and rows == list(dict.fromkeys(rows)) and set(rows) == set(ROWS)


@pytest.mark.parametrize("row", ROWS)
def test_a_row_of_the_table(row):
    changes, extra, check = ROWS[row]
    check(*order(changes, extra))


def test_nothing_is_said_about_an_order_that_360x_describes():
    _, loss = order({}, note=True)
    assert "does not read" not in loss and "more than one" not in loss


def test_two_values_where_one_is_read_are_told():
    _, loss = order({"IN1-36": "M-5~M-6", "ORC-12": "^Lee^Ann~^Roe^Bob", "PID-13": "^PRN^PH^^1^513^5550142~^WPN^PH^^1^513^5550199"})
    assert "5550199" in loss
    assert "M-6" in loss and "more than one ordering person" in loss and "Roe Bob" in loss


def test_a_social_security_number_is_never_repeated():
    second = "123456789^^^SSA&2.16.840.1.113883.4.1&ISO^SS"
    for changes in ({"IN1-36": f"M-5~{second}"}, {"IN1-2": f"P1~{second}"}, {"IN1-49": f"M-5~{second}"}, {"IN1-19": f"1 Main St~{second}"},
                    {"PID-3": f"A-1^^^&2.999.6&ISO^MR~{second}"}, {"PID-3": "A-1^^^&2.999.6&ISO^MR~123456789^^^&2.999.7&ISO^SS"},
                    {"ORC-12": f"^Lee^Ann~{second}"}, {"ORC-12": "123456789^Roe^Bob^^^^^^SSA&2.16.840.1.113883.4.1&ISO^L^^^SS"}, {"IN1-36": second}, {"PID-16": "M^123-45-6789"}):
        b, loss = order(changes)
        assert "123456789" not in json.dumps(b) + loss and "123-45-6789" not in json.dumps(b) + loss, changes


def test_an_empty_first_repetition_hides_nothing():
    b, _ = order({"PID-5": "~Brooks^Angela", "PID-13": "~^PRN^PH^^1^513^5550142", "ORC-12": "~^Roe^Bob", "OBR-16": ""})
    assert one(b, "Patient")["name"][0]["family"] == "Brooks" and "5550142" in str(one(b, "Patient")["telecom"])
    assert "Roe" in str([p for p in every(b, "Practitioner")])


def test_race_and_ethnicity_carry_the_official_names():
    b, _ = order({"PID-10": "2054-5^Black^CDCREC", "PID-22": "2186-5^No^CDCREC"})
    assert race_like(b, "race")["display"] == "Black or African American" and race_like(b, "ethnicity")["display"] == "Not Hispanic or Latino"
    b, loss = order({"PID-10": "2135-2^Hispanic^CDCREC"})       # an ethnicity where the race belongs: words only
    race = next(x for x in one(b, "Patient")["extension"] if x["url"].endswith("us-core-race"))
    assert [x["url"] for x in race["extension"]] == ["text"]


def test_the_rest_of_a_name_an_address_and_an_email():
    b, loss = order({"PID-5": "Brooks^Angela^May^Jr", "PID-11": "1 Main St^Apt 2^Dayton^OH^45402", "PID-13": "^PRN^PH^a@example.org^1^513^5550142",
                     "PID-3": "A-1^^^&2.999.6&ISO^MR~B-7^^^CLINIC^MR"})
    who = one(b, "Patient")
    assert who["name"][0]["given"] == ["Angela", "May"] and who["name"][0]["suffix"] == ["Jr"]
    assert who["address"][0]["line"] == ["1 Main St", "Apt 2"] and {"system": "email", "value": "a@example.org"} in who["telecom"]
    assert "B-7" in loss


def test_another_address_or_phone_in_the_order_than_in_the_note():
    _, loss = order({"PID-11": "9 Elm St^^Troy^OH^45373", "PID-13": "^PRN^PH^^1^617^5550199"}, note=True)
    assert "another address than the note" in loss and "9 Elm St" in loss and "another phone or email than the note" in loss
    assert "than the note:" not in order({}, note=True)[1]
    assert one(order({"PID-8": "~F"})[0], "Patient")["gender"] == "female"
