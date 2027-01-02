"""A referral that is an HL7 v2 message alone, without a package or a document: the published order, as it is."""
from __future__ import annotations

import io
import re
import zipfile

import pytest

from kidney import MESSAGES, REFERRAL, adapter, envelope, need_messages, package, raw
from ode_adapter import app as app_module, registry

FOLDER = "01-request-coded"


@pytest.fixture(scope="module", autouse=True)
def _messages_are_there():
    need_messages()


def order(folder: str = FOLDER) -> bytes:
    return (MESSAGES / folder / "message.hl7").read_bytes()


def of(done: dict, kind: str) -> list[dict]:
    return [e["resource"] for e in done["bundle"]["entry"] if e["resource"]["resourceType"] == kind]


def without_the_document() -> bytes:
    """The published package, with its document lost: no file, and no entry for it."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(package(FOLDER))) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            data = old.read(name)
            if name.startswith("IHE_XDM") and name.endswith(".XML") and not name.endswith("METADATA.XML"):
                continue
            if name.endswith("METADATA.XML"):
                data = re.sub(rb'<rim:ExtrinsicObject (?:(?!</rim:ExtrinsicObject>|hl7-v2).)*mimeType="text/xml".*?</rim:ExtrinsicObject>', b"", data, flags=re.S)
                assert b"text/xml" not in data and b"hl7-v2+er7" in data
            new.writestr(name, data)
    return out.getvalue()


def test_the_order_alone_says_what_the_order_in_a_package_says():
    alone, whole = adapter().handle_inbound(order()), adapter().handle_inbound(envelope(FOLDER))
    assert (alone["referral_id"], alone["event"], alone["transaction"]) == (REFERRAL, "request", "PCC-55")
    (a,), (b,) = of(alone, "ServiceRequest"), of(whole, "ServiceRequest")
    assert a["occurrencePeriod"] == b["occurrencePeriod"] == {"end": "2027-02-16"}
    assert a["identifier"] == b["identifier"]
    assert a["reasonCode"][0]["text"].startswith("Oral evaluation before kidney transplant. Please examine")
    assert of(alone, "Patient")[0]["name"][0]["family"] == "Brooks"
    assert [c["payor"] for c in of(alone, "Coverage")] and len(of(alone, "Coverage")) == len(of(whole, "Coverage")) == 2
    assert {o["name"] for o in of(alone, "Organization")} >= {"The Kidney and Hypertension Center", "Northside Health Center"}


def test_nothing_clinical_is_made_up_and_the_reader_is_told():
    done = adapter().handle_inbound(order())
    for kind in ("Condition", "MedicationRequest", "AllergyIntolerance", "List", "DocumentReference"):
        assert of(done, kind) == []
    (sr,), (task,) = of(done, "ServiceRequest"), of(done, "Task")
    assert "supportingInfo" not in sr and "input" not in task            # FHIR has no empty lists
    assert "without a document" in done["loss_notes"][0] and "does not mean that the patient has none" in task["note"][0]["text"]


def test_what_the_order_says_of_allergies_and_diagnoses_is_carried_in_words():
    more = order().rstrip(b"\r\n") + b"\rDG1|1||N18.5^Chronic kidney disease, stage 5^I10\rAL1|1|DA|^Penicillin|MO|Hives\r"
    (sr,) = of(adapter().handle_inbound(more), "ServiceRequest")
    words = " ".join(n["text"] for n in sr["note"])
    assert "Chronic kidney disease, stage 5" in words and "Allergy: Penicillin (Hives)" in words
    done = adapter().handle_inbound(more)
    (allergy,) = of(done, "AllergyIntolerance")
    assert allergy["code"] == {"text": "Penicillin (Hives)"} and allergy["clinicalStatus"]
    assert "read the notes" in done["loss_notes"][0] and "There may be more" in done["loss_notes"][0]


def with_rows(*rows: str) -> dict:
    return adapter().handle_inbound(order().rstrip(b"\r\n") + "".join("\r" + r for r in rows).encode() + b"\r")


@pytest.mark.parametrize("row, shown", [
    ("AL1|1|DA|^NKDA", ["No known drug allergies (the order says: NKDA)"]), ("AL1|1|DA|^None", ["No known allergies (the order says: None)"]),
    ("AL1|1|DA|^No known drug allergies", ["No known drug allergies"]),
    ("AL1|1|FA|^^^^Peanut", ["Peanut"]), ("AL1|1|DA|^Penicillin~^Latex", ["Penicillin", "Latex"]), ("AL1|1|DA|PCN", ["PCN"]), ("IAM|1|DA|^Penicillin|MO|Hives", ["Penicillin (Hives)"]),
    ("AL1|1|DA|SULFA-TMP~^Latex", ["SULFA-TMP", "Latex"]), ("AL1|1|DA|PENICILLIN^Unknown", ["PENICILLIN"]), ("AL1|1|DA|^Unknown^L^123^Penicillin^L", ["Penicillin"]),
    ("AL1|1|FA|^No food allergies", ["No known food allergies (the order says: No food allergies)"]),
    ("AL1|1|DA|^Latex\rIAM|1|DA|^Latex", ["Latex"]), ("IAM|1|DA|^Latex||||||||||||||C^Confirmed or verified", ["Latex"]),
    ("IAM|1|DA|^Latex||||||||||||||55561003^Active^SCT", ["Latex"]), ("IAM|1|DA|^Latex|||A", ["Latex"]), ("IAM|1|DA|^Latex|||||||||||||| ?", ["Latex"]),
    ("IAM|1|DA||||||||^Penicillins", ["Penicillins"]), ("IAM|1|DA||MO|Hives|||||^Penicillins", ["Penicillins (Hives)"]), ("AL1|1|DA|UNK", []), ("AL1|1|DA|^12345", []),
    ("AL1|1|DA|^No known allergies to latex", ["No known allergies to latex"]), ("AL1|1", [])])
def test_how_an_order_names_an_allergy(row, shown):
    assert [a["code"]["text"] for a in of(with_rows(row), "AllergyIntolerance")] == shown


@pytest.mark.parametrize("row", ["AL1|1|DA|716186003^^SCT", "AL1|1|DA|RX7980^^L", "AL1|1|DA|^|MO|Hives", "AL1|1|DA|^Unknown", "AL1|1||^N/A",
                                 "IAM|1|DA|||||||1^Specific sensitivity"])
def test_an_allergy_that_can_not_be_read_is_told(row):
    done = with_rows(row)
    assert of(done, "AllergyIntolerance") == [] and any("names an allergy in a way" in x for x in done["loss_notes"])


def test_no_allergy_in_a_list_is_lost():
    done = with_rows("AL1|1|DA|7980^^RXNORM~^Latex")
    assert [a["code"]["text"] for a in of(done, "AllergyIntolerance")] == ["Latex"]
    assert any("can not read" in x and "7980" in x for x in done["loss_notes"])


@pytest.mark.parametrize("row", ["IAM|1|DA|^Penicillin|MO|Hives|D", "IAM|1|DA|^Penicillin|MO|Hives||||||||||||I^Confirmed but inactive",
                                 "IAM|1|DA|^Penicillin||||||||||||||E", "IAM|1|DA|^Penicillin||||||||||||||^Resolved"])
def test_an_allergy_that_is_over_is_not_shown_as_one(row):
    done = with_rows(row)
    assert of(done, "AllergyIntolerance") == []
    assert any("deleted or not active" in x and "Penicillin" in x for x in done["loss_notes"])


@pytest.mark.parametrize("code, word", [("U", "Unconfirmed"), ("P", "Pending"), ("S", "Suspect"), ("D", "Doubt raised")])
def test_an_allergy_in_doubt_is_shown_with_the_doubt(code, word):
    (allergy,) = of(with_rows(f"IAM|1|DA|^Penicillin|MO|Hives||||||||||||{code}"), "AllergyIntolerance")
    assert allergy["code"]["text"] == f"Penicillin (Hives; the order says: {word})" and allergy["verificationStatus"]["coding"][0]["code"] == "unconfirmed"


def test_remarks_about_an_allergy_are_quoted():
    done = with_rows("IAM|1|DA|^Penicillin|||||||||Since childhood, needed ICU||Reporter^Rita")
    assert "needed ICU" in str(of(done, "ServiceRequest")[0]["note"]) and "Rita" not in str(done)


def test_who_reported_an_allergy_is_not_passed_on():
    done = with_rows("IAM|1|DA|^Penicillin|||||||||||Reporter^Rita|9 Hill Rd")
    assert "Penicillin" in str(done["bundle"]) and "Rita" not in str(done) and "Hill Rd" not in str(done)


def test_private_numbers_and_harmless_segments_are_only_named():
    done = with_rows("PV1|1|O", "IN2||123456789", "GT1|1||Brooks^Dana||||||||||123456780", "NK1|1|Brooks^Lee")
    everything = str(done["bundle"]) + str(done["loss_notes"])
    assert "123456789" not in everything and "123456780" not in everything and "IN2" in everything
    assert "does not mean that the patient has none" in done["loss_notes"][0]


@pytest.mark.parametrize("change", [
    lambda m: b"\xef\xbb\xbf" + m, lambda m: b"\x0b" + m + b"\x1c\r", lambda m: m.replace(b"\r\n", b"\r").replace(b"\r", b"\n"),
    lambda m: b"\r\n" + m + b"\r\n\r\n", lambda m: m.decode().encode("utf-16")],
    ids=["byte order mark", "MLLP frame", "line feeds", "blank lines", "UTF-16"])
def test_the_ways_a_message_is_saved(change):
    done = adapter().handle_inbound(change(order()))
    assert done["referral_id"] == REFERRAL and of(done, "ServiceRequest")[0]["occurrencePeriod"]["end"] == "2027-02-16"


@pytest.mark.parametrize("name, written, says, guessed", [
    ("Núñez", "latin-1", b"", True), ("Núñez", "latin-1", b"8859/1", False), ("O’Brien", "cp1252", b"", True),
    ("Wałęsa", "iso8859-2", b"8859/2", False), ("Núñez", "utf-8", b"", False)])
def test_names_in_other_encodings(name, written, says, guessed):
    message = order().replace(b"Brooks^Angela", f"{name}^Angela".encode(written))
    first = message.split(b"\r")[0].split(b"|")
    first[17:] = [says, b"", b"", b"360X"]
    done = adapter().handle_inbound(b"\r".join([b"|".join(first), *message.split(b"\r")[1:]]))
    assert of(done, "Patient")[0]["name"][0]["family"] == name
    assert any("MSH-18" in x for x in done["loss_notes"]) == guessed


def test_what_stands_only_in_a_segment_that_360x_does_not_use_is_quoted():
    more = order().rstrip(b"\r\n") + b"\rOBX|1|TX|^Medications||Warfarin 5 mg daily\rOBX|2|ED|^Letter||^^PDF^Base64^" + b"QUJD" * 300 + b"\r"
    done = adapter().handle_inbound(more)
    words = " ".join(n["text"] for n in of(done, "ServiceRequest")[0]["note"])
    assert "Warfarin 5 mg daily" in words and "QUJD" not in words
    assert any("holds a file (OBX)" in x for x in done["loss_notes"])


@pytest.mark.parametrize("row, kept, file", [
    ("OBX|1|TX|^Meds||Warfarin 5 mg " + "=" * 220 + " latex", ("Warfarin 5 mg", "latex"), False),
    ("OBX|1|TX|^Meds||Warfarin 5 mg~" + "QUJD" * 100, ("Warfarin 5 mg",), True),
    ("OBX|1|ED|^Letter||^^PDF^Base64^" + "\\.br\\".join(["QUJD" * 19] * 9), ("Letter",), True),
    ("RXD|1|^Warfarin", ("Warfarin",), False)], ids=["a ruled line", "words beside a file", "a file in lines", "a drug"])
def test_words_are_kept_and_files_are_told(row, kept, file):
    done = with_rows(row)
    words = " ".join(n["text"] for n in of(done, "ServiceRequest")[0]["note"])
    assert all(w in words for w in kept) and "QUJDQUJD" not in words
    assert any("holds a file" in x for x in done["loss_notes"]) == file
    assert not any("does not read" in x for x in done["loss_notes"])       # it stands in the notes


def test_a_package_or_an_envelope_whose_document_is_missing_is_still_refused():
    for lost in (without_the_document(), envelope(FOLDER) | {"documents": []}):
        for before in ((), (order(),)):                  # also when the same order came alone before
            a = adapter()
            for message in before:
                a.handle_inbound(message)
            with pytest.raises(ValueError, match="came with no document"):
                a.handle_inbound(lost)


@pytest.mark.parametrize("two", [lambda m: m + m, lambda m: b"FHS|^~\\&|\rBHS|^~\\&|\r" + m], ids=["two messages", "a batch"])
def test_more_than_one_message_is_refused(two):
    with pytest.raises(ValueError, match="more than one patient|no MSH segment first"):
        adapter().handle_inbound(two(order()))


def test_the_same_order_again_writes_nothing():
    a = adapter()
    a.handle_inbound(order())
    assert a.handle_inbound(order())["action"] == "already_received"


def test_the_document_can_follow_with_the_very_same_order():
    a = adapter()
    a.handle_inbound(order())
    full = a.handle_inbound(envelope(FOLDER))                            # the order in it is the same, word for word
    assert "action" not in full and of(full, "MedicationRequest") and of(full, "DocumentReference")
    assert a.handle_inbound(envelope(FOLDER))["action"] == "already_received"
    assert a.handle_inbound(order())["action"] == "already_received"     # and the order alone takes nothing away again


def test_a_new_order_replaces_an_order_but_never_a_document():
    later = order().replace(b"20270216", b"20270210")
    a = adapter()
    a.handle_inbound(order())
    again = a.handle_inbound(later)
    assert of(again, "ServiceRequest")[0]["occurrencePeriod"]["end"] == "2027-02-10"
    assert any("takes the place of an order" in x for x in again["loss_notes"])
    for first in (envelope(FOLDER), (MESSAGES / FOLDER / "document.xml").read_bytes()):
        with pytest.raises(ValueError, match="came with a document before"):
            b = adapter()
            b.handle_inbound(first)
            b.handle_inbound(later)


def test_a_document_alone_does_not_replace_an_order_alone():
    a = adapter()
    a.handle_inbound(order())
    with pytest.raises(ValueError, match="send it with its order"):
        a.handle_inbound((MESSAGES / FOLDER / "document.xml").read_bytes())


def test_other_messages_can_come_alone_but_a_result_needs_its_document():
    a = adapter()
    a.handle_inbound(order())
    asked = next(f.name for f in MESSAGES.iterdir() if "cancel" in f.name and "|CA|" in raw(f.name))
    assert a.handle_inbound(order(asked))["action"] == "cancellation_requested"
    with pytest.raises(ValueError, match="missing C-CDA"):
        adapter(FOLDER).handle_inbound(order("07-outcome"))


def test_over_http(monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app_module, "adapter", adapter())
    monkeypatch.setattr(app_module.settings, "inbound_token", "t")
    client = TestClient(app_module.app)
    send = lambda token: client.post("/360x/inbound", content=order(), headers={"Content-Type": "application/hl7-v2", "Authorization": f"Bearer {token}"})
    assert send("wrong").status_code == 401
    assert send("t").status_code == 200 and send("t").json()["action"] == "already_received"
