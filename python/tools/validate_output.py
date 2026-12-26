#!/usr/bin/env python3
"""Runs HL7's FHIR validator on the files the bridge writes, against the ODE guide.

    python tools/validate_output.py --test-data ../../ohia-test-data --guide ../../ode-ig --jar validator_cli.jar

Every referral request of the reference 360X messages (2026-CMS-Connectathon/360x) goes through
the bridge with the `file` backend, as the package that is really sent where there is one. Each
file must have no error. So must a harder, made-up note with the first order (`unlike_the_reference.xml`:
facts that are over, negated, or partly in a table; the insurance of a parent, a prescriber, and the numbers and names of a plan and a group), alone and with the first order's own note beside it. A copy broken on purpose must have one: it shows that the guide's own
rules were applied, not skipped. The guide must have been built first (`sushi .` in its folder).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent)]

import ode_adapter.plugins  # noqa: E402,F401
from ode_adapter import registry  # noqa: E402
from ode_adapter.engine import Adapter  # noqa: E402
from ode_adapter.plugins.fhir.file_out import FileBackend  # noqa: E402

PACKAGES = ["hl7.fhir.us.core#6.1.0", "hl7.fhir.uv.cow#1.0.0-ballot"]
BROKEN = "broken-on-purpose"
HARDER = HERE / "unlike_the_reference.xml"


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
