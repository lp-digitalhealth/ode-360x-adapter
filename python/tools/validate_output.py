#!/usr/bin/env python3
"""Runs HL7's FHIR validator on the files the bridge writes, against the ODE guide.

    python tools/validate_output.py --test-data ../../ohia-test-data --guide ../../ode-ig --jar validator_cli.jar

Every referral request of the reference 360X messages (2026-CMS-Connectathon/360x) goes through
the bridge with the `file` backend, as the package that is really sent where there is one. Each
file must have no error. So must a harder, made-up note with the first order (`unlike_the_reference.xml`:
facts that are over, negated, or partly in a table; the insurance of a parent, a prescriber, and the numbers and names of a plan and a group), alone and with the first order's own note beside it. The referrals that a dentist places are checked too: the example of the
demo page (read from `node/lib/payloads.js`, so Node.js is needed), and the made-up ones in `PLACED`. So is what a FHIR server and a folder hold
after each answer, result and cancellation (`ANSWERS`), also when the bridge does not know the referral, and after a
doctor's answers to a referral that the dentist placed (`TO_THE_DENTIST`). A copy broken on purpose must have one: it shows that the guide's own
rules were applied, not skipped. The guide must have been built first (`sushi .` in its folder).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "tests")]

import ode_adapter.plugins  # noqa: E402,F401
from ode_adapter import hl7v2, registry  # noqa: E402
from ode_adapter.engine import Adapter  # noqa: E402
from ode_adapter.plugins.fhir.file_out import FileBackend  # noqa: E402
from ode_adapter.plugins.fhir.generic_r4 import GenericR4Backend  # noqa: E402
from hapi_stand_in import BASE, StandIn  # noqa: E402

PACKAGES = ["hl7.fhir.us.core#6.1.0", "hl7.fhir.uv.cow#1.0.0-ballot"]
BROKEN = "broken-on-purpose"
HARDER = HERE / "unlike_the_reference.xml"
PAGE = HERE.parents[1] / "node" / "lib" / "payloads.js"
_PATIENT = {"mrn": "M-1", "given": "Test", "family": "Patient"}
_TO = {"organization": "Clinic", "organization_oid": "2.999.2"}
# What a dentist can place with POST /ode/referral. The NPIs are fictional, from ohia-test-data.
PLACED = {
    "dentist-all-fields": {
        "direction": "dental-to-medical", "needed_by": "2095-03-01",
        "patient": _PATIENT | {"birthDate": "1961-08-24", "gender": "female", "phone": "555-0100",
                               "address": {"line": "1 Example St", "city": "Example", "state": "OH", "postalCode": "45000"}},
        "coverage": {"payer": "Example Health Plan", "member_id": "X-1", "group": "G-1", "plan": "P-1", "relationship": "spouse"},
        "referring_provider": {"name": "Dr. Samuel Okafor, DDS", "given": "Samuel", "family": "Okafor", "npi": "2100000258", "specialty": "General Dentistry",
                               "organization": "Dental practice", "phone": "555-0101"},
        "rendering_provider": _TO | {"name": "Helen Voss MD", "npi": "2100000241", "specialty": "Nephrology", "phone": "555-0102"},
        "service": {"code": "306206005", "system": "snomed", "display": "Please see this patient"},
        "diagnoses": [{"display": "Swollen gums"}, {"code": "E11.9", "system": "icd10", "display": "Diabetes, type 2"},
                      {"code": "12345", "system": "house codes", "display": "Dry mouth"}],
        "medications": [{"code": "855332", "system": "rxnorm", "display": "Warfarin, the 5 mg one"}, {"display": "A water pill"}],
        "reason_text": "The gums do not heal.", "supporting_info": "No improvement in 3 months."},
    "dentist-few-fields": {
        "direction": "dental-to-medical", "patient": _PATIENT, "referring_provider": {"name": "The dentist's own name"},
        "reason_text": "Please look at the ulcer."},
    "dentist-no-reason": {"direction": "dental-to-medical", "patient": _PATIENT, "referring_provider": {"npi": "2100000258"}},
    "dentist-odd-fields": {     # an NPI with a wrong check digit, no person, no member number, words for a relationship
        "direction": "dental-to-dental", "patient": _PATIENT, "referring_provider": {"name": "Maria Garcia Lopez", "npi": "2100000259"},
        "rendering_provider": _TO | {"specialty": "Oral surgery"}, "coverage": {"payer": "Example Dental Plan", "relationship": "stepchild"},
        "service": {"code": "D7210", "system": "cdt", "display": "Surgical extraction"}, "medications": [{"code": "0093-7146-56"}]},
}


def convert(folder: Path, out: Path) -> None:
    adapter = Adapter(fhir=FileBackend(output_dir=str(out / folder.name)),
                      codec=registry.create("codec", "json-envelope"),
                      outbound=registry.create("transport", "capture"))
    package = folder / "package.zip"
    adapter.handle_inbound(package.read_bytes() if package.exists() else {
        "direct_message_id": "", "submission_set_id": "", "sender_direct_address": "", "recipient_direct_address": "",
        "hl7v2": (folder / "message.hl7").read_bytes().decode("utf-8"),
        "documents": [{"id": "letter.txt", "mime_type": "text/plain", "content": (folder / "letter.txt").read_text("utf-8")}]})
    (written,) = (out / folder.name).iterdir()
    written.replace(out / f"{folder.name}.json")
    (out / folder.name).rmdir()


# What was received before each answer or cancellation. Alone, the bridge does not know the referral: it writes other notes then.
ANSWERS = {"04-accept": ["01-request-coded"], "05-appointment-booked": ["01-request-coded", "04-accept"],
           "06-interim-result": ["01-request-coded", "04-accept"], "07-outcome": ["01-request-coded", "04-accept"],
           "08a-decline": ["01-request-coded"], "08b-decline-after-accept": ["01-request-coded", "04-accept"],
           "08c-appointment-rescheduled": ["01-request-coded", "04-accept", "05-appointment-booked"],
           "08d-appointment-cancelled": ["01-request-coded", "04-accept", "05-appointment-booked"],
           "08e-no-show": ["01-request-coded", "04-accept", "05-appointment-booked"],
           "08f-cancel-request": ["01-request-coded", "04-accept"], "08g-cancel-confirmed": ["01-request-coded", "04-accept", "08f-cancel-request"]}


ONLY_A_STATUS = ("04-accept", "08a-decline", "08b-decline-after-accept")       # a file does not follow the status of a known referral

# The doctor's answers to a referral that the dentist placed. No published message does that, so the bridge's own messages are used.
TO_THE_DENTIST = {"accept": ["accept"], "decline": ["decline"], "visit": ["accept", "appointment-booked"],
                  "visit-moved": ["accept", "appointment-booked", "appointment-moved"], "no-show": ["accept", "appointment-booked", "no-show"],
                  "result": ["accept", "interim", "outcome"]}


# The published answer has no coded procedure or result. The codes are those of the example in HL7's guide, and a usual laboratory test.
_NAMES = 'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
_PROCEDURE = ('<entry><procedure classCode="PROC" moodCode="EVN"{}><id root="2.999.1.9" extension="{}"/><code code="80146002" codeSystem="2.16.840.1.113883.6.96" '
              'displayName="Excision of appendix"/><statusCode code="{}"/>{}</procedure></entry>')
_RESULT = ('<entry><observation classCode="OBS" moodCode="EVN"><code code="4548-4" codeSystem="2.16.840.1.113883.6.1" displayName="Hemoglobin A1c"/>'
           '<statusCode code="{}"/><effectiveTime value="20270210"/><value xsi:type="PQ" value="7.1" unit="%"/></observation></entry>')
_DAY = '<effectiveTime value="20270210"/>'
CODED = (f'<component><section {_NAMES}><code code="47519-4" codeSystem="2.16.840.1.113883.6.1"/><text>Procedures</text>'
         + _PROCEDURE.format("", 1, "completed", _DAY) + _PROCEDURE.format(' negationInd="true"', 2, "completed", _DAY)
         + _PROCEDURE.format("", 3, "cancelled", "") + "</section></component>"
         f'<component><section {_NAMES}><code code="30954-2" codeSystem="2.16.840.1.113883.6.1"/><text>Results</text>'
         + _RESULT.format("completed") + _RESULT.format("active") + "</section></component>")


def convert_answer_to_the_dentist(messages: Path, events: list[str], out: Path, name: str) -> list[Path]:
    who = re.compile(r"<recordTarget>.*?</recordTarget>", re.S)
    mine = ('<recordTarget><patientRole><id root="2.999.1.1" extension="M-1"/><patient><name><given>Test</given><family>Patient</family></name>'
            '<administrativeGenderCode code="F" codeSystem="2.16.840.1.113883.5.1"/><birthTime value="19610824"/></patient></patientRole></recordTarget>')

    def receive(adapter: Adapter) -> None:
        adapter.handle_referral_initiation(referral_id="Q-1", rich=PLACED["dentist-all-fields"])
        about = adapter.store.get("Q-1").context
        for event in events:
            documents = []
            if event in ("interim", "outcome"):
                note = (messages / ("06-interim-result" if event == "interim" else "07-outcome") / "document.xml").read_text("utf-8")
                documents = [{"id": "note.xml", "mime_type": "text/xml", "content": who.sub(mine, note, count=1).replace(
                    "<structuredBody>", "<structuredBody>" + (CODED if event == "outcome" else ""), 1)}]
            if event.startswith("appointment") or event == "no-show":
                message = hl7v2.build_appointment(event, about, appointment_id=("A-1", "2.999.2.3"), start="2095-02-01T10:00:00-05:00",
                                                  end="2095-02-01T11:00:00-05:00" if event == "appointment-moved" else None, provider=None, notes=["A note"])
            else:
                message = hl7v2.build_status(event, about, reason="No time" if event == "decline" else None, notes=["A note"])
            adapter.handle_inbound({"direct_message_id": "", "submission_set_id": "", "sender_direct_address": "", "recipient_direct_address": "",
                                    "hl7v2": message, "documents": documents})
    return whatever_is_written(receive, out, name)


def convert_answer(messages: Path, folder: str, before: list[str], out: Path, name: str) -> list[Path]:
    """What a FHIR server holds after an answer, with the Task as it was changed; and the file of the `file` backend, if it writes one."""
    def receive(adapter: Adapter) -> None:
        for message in (*before, folder):
            adapter.handle_inbound((messages / message / "package.zip").read_bytes())

    written = whatever_is_written(receive, out, name)
    if len(written) == 1 and not (before and folder in ONLY_A_STATUS):
        sys.exit(f"the `file` backend wrote nothing from {name}")
    return written


def whatever_is_written(receive, out: Path, name: str) -> list[Path]:
    def bridge(fhir) -> Adapter:
        return Adapter(fhir=fhir, codec=registry.create("codec", "json-envelope"), outbound=registry.create("transport", "capture"))

    server = StandIn()
    with mock.patch("httpx.Client", server.client):
        receive(bridge(GenericR4Backend(base_url=BASE, dry_run=False)))
    if not server.held:
        sys.exit(f"the bridge wrote no FHIR from {name}")
    held = out / f"{name}.json"
    held.write_text(json.dumps({"resourceType": "Bundle", "type": "collection", "entry": [
        {"fullUrl": f"{BASE}/{address}", "resource": resource} for address, resource in server.held.items()]}), "utf-8")
    with tempfile.TemporaryDirectory() as work:
        receive(bridge(FileBackend(output_dir=work)))
        updates = [f for f in sorted(Path(work).iterdir()) if ".update-" in f.name]
        copies = [out / f"{name}.file-{n}.json" for n, _ in enumerate(updates, 1)]
        for f, copy in zip(updates, copies):
            copy.write_bytes(f.read_bytes())
    return [held, *copies]


def convert_document_alone(folder: Path, out: Path) -> Path:
    """The same note, sent without its order."""
    adapter = Adapter(fhir=FileBackend(output_dir=str(out)), codec=registry.create("codec", "json-envelope"),
                      outbound=registry.create("transport", "capture"))
    done = adapter.handle_inbound((folder / "document.xml").read_bytes())
    return (out / done["file"]).replace(out / f"{folder.name}-document-alone.json")


def convert_order_alone(folder: Path, out: Path) -> Path:
    """The same order, sent without its note. It names an allergy and a diagnosis itself."""
    adapter = Adapter(fhir=FileBackend(output_dir=str(out)), codec=registry.create("codec", "json-envelope"),
                      outbound=registry.create("transport", "capture"))
    done = adapter.handle_inbound((folder / "message.hl7").read_bytes().rstrip() + b"\rDG1|1||N18.5^Chronic kidney disease, stage 5^I10\rAL1|1|DA|^Penicillin|MO|Hives\r")
    return (out / done["file"]).replace(out / f"{folder.name}-order-alone.json")


def convert_harder(folder: Path, out: Path, name: str, *more: dict) -> Path:
    adapter = Adapter(fhir=FileBackend(output_dir=str(out)), codec=registry.create("codec", "json-envelope"),
                      outbound=registry.create("transport", "capture"))
    order = (folder / "message.hl7").read_bytes().decode("utf-8")
    mine, parents = "||||SEL^Self^HL70063|", "|||Brooks^Dana|PAR^Parent^HL70063|19481103"
    plan = ("IN1|1|^Humana Medicare Advantage|HUMANA^^^&2.999.360.8.3&ISO^XX|Humana||||||",
            "IN1|1|P-9^Humana Medicare Advantage|HUMANA^^^&2.999.360.8.3&ISO^XX|Humana||||G-7|Kidney Center staff|")
    if mine not in order or plan[0] not in order:
        sys.exit("the insurance in the first order has changed")
    done = adapter.handle_inbound({
        "direct_message_id": "", "submission_set_id": "", "sender_direct_address": "", "recipient_direct_address": "",
        "hl7v2": order.replace(mine, parents, 1).replace(*plan, 1),
        "documents": [{"id": HARDER.name, "mime_type": "text/xml", "content": HARDER.read_text("utf-8")}, *more]})
    return (out / done["file"]).replace(out / f"{name}.json")


def from_the_page() -> dict:
    """The referral that the demo page's dentist sends when nobody changes a field."""
    script = f"process.stdout.write(JSON.stringify(require({json.dumps(str(PAGE))}).dentalInitiate('DEMO').body))"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


def place(rich: dict, out: Path, name: str) -> Path:
    adapter = Adapter(fhir=FileBackend(output_dir=str(out)), codec=registry.create("codec", "json-envelope"),
                      outbound=registry.create("transport", "capture"))
    adapter.handle_referral_initiation(referral_id=name, rich=rich)
    return out / f"{name}.json"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--test-data", type=Path, required=True)
    p.add_argument("--guide", type=Path, required=True)
    p.add_argument("--jar", type=Path, required=True)
    p.add_argument("--out", type=Path, help="keep the files and the report here")
    a = p.parse_args()
    messages = a.test_data / "2026-CMS-Connectathon" / "360x" / "uc08-kidney"
    folders = sorted(f for f in messages.iterdir() if f.is_dir() and "-request-" in f.name and f.name[:2] in ("01", "02", "03"))
    resources = a.guide / "fsh-generated" / "resources"
    if len(folders) != 5 or not list(resources.glob("StructureDefinition-*.json")):
        sys.exit("the reference messages or the built guide are not there")
    out = a.out or Path(tempfile.mkdtemp())
    out.mkdir(parents=True, exist_ok=True)
    for folder in folders:
        convert(folder, out)
    files = [*(out / f"{f.name}.json" for f in folders), convert_harder(folders[0], out, HARDER.stem)]
    files.append(convert_harder(folders[0], out, "two_notes", {
        "id": "document.xml", "mime_type": "text/xml", "content": (folders[0] / "document.xml").read_text("utf-8")}))
    files += [convert_document_alone(f, out) for f in folders if (f / "document.xml").exists()]
    files.append(convert_order_alone(folders[0], out))
    files += [place(rich, out, name) for name, rich in {"dentist-demo-page": from_the_page(), **PLACED}.items()]
    published = {f.name for f in messages.iterdir() if f.is_dir() and f not in folders}
    if published != set(ANSWERS):
        sys.exit(f"the answers in the reference messages have changed: {sorted(published ^ set(ANSWERS))}")
    for folder, before in ANSWERS.items():
        files += convert_answer(messages, folder, before, out, folder)
        files += convert_answer(messages, folder, [], out, f"{folder}-unknown-referral")
    for name, events in TO_THE_DENTIST.items():
        files += convert_answer_to_the_dentist(messages, events, out, f"to-the-dentist-{name}")
    broken = json.loads(files[0].read_text("utf-8"))
    for e in broken["entry"]:
        if e["resource"]["resourceType"] in ("ServiceRequest", "Task"):
            e["resource"]["identifier"] = [{"system": "urn:example", "value": "no referral id"}]
    (out / f"{BROKEN}.json").write_text(json.dumps(broken), "utf-8")

    report = out / "report.json"
    report.unlink(missing_ok=True)
    command = ["java", "-Xmx3g", "-jar", str(a.jar), *map(str, files), str(out / f"{BROKEN}.json"), "-version", "4.0.1",
               "-ig", str(resources), *(x for ig in PACKAGES for x in ("-ig", ig)), "-output", str(report)]
    run = subprocess.run(command, capture_output=True, text=True)
    (out / "validator.log").write_text(run.stdout + run.stderr, "utf-8")
    if not report.exists():
        print(run.stdout[-4000:], run.stderr[-4000:])
        return 1
    result = json.loads(report.read_text("utf-8"))
    outcomes = [e["resource"] for e in result["entry"]] if result["resourceType"] == "Bundle" else [result]
    if len(outcomes) != len(files) + 1:
        print(f"{len(files) + 1} files were given and {len(outcomes)} were reported")
        return 1
    failed = False
    for name, outcome in zip([*(f.stem for f in files), BROKEN], outcomes):
        issues = outcome.get("issue", [])
        errors = [i for i in issues if i["severity"] in ("error", "fatal")]
        warnings = [i for i in issues if i["severity"] == "warning"]
        wrong = not any("referralId" in json.dumps(i) for i in errors) if name == BROKEN else bool(errors)
        failed |= wrong
        print(f"{'FAILED' if wrong else 'ok    '} {name}: {len(errors)} errors, {len(warnings)} warnings"
              + (" (errors expected)" if name == BROKEN else ""))
        for i in (errors + warnings if name != BROKEN else errors if wrong else []):
            print(f"         {i['severity']}: {(i.get('expression') or ['?'])[0]}: {(i.get('details') or {}).get('text') or i.get('diagnostics')}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
