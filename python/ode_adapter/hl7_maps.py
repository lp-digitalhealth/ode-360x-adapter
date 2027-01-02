"""The code tables of HL7's two mapping guides, read from HL7's own files.

  hl7/ccda-2.0.0/         C-CDA on FHIR 2.0.0 (package hl7.fhir.us.ccda), names CF-… and FC-…
  hl7/v2mappings-1.0.0/   HL7 v2 to FHIR 1.0.0 (package hl7.fhir.uv.v2mappings), names table-hl7…

The files are as HL7 published them (CC0), and hl7/SHA256SUMS shows it. Nobody edits them: a newer
version of a guide is a new folder.

What a guide lacks, or has wrong, stands in BEYOND and nowhere else. Each entry has a number, and
spec/mapping/for-hl7.md has the same number with the reason and a draft of the issue for HL7.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

FOLDER = Path(__file__).parent / "hl7"

# number -> (HL7's table, what we add to it or read differently)
BEYOND = {
    "CDA-1": ("CF-MedicationStatus", {"held": "on-hold", "cancelled": "cancelled", "new": "active", "normal": "active"}),
    "CDA-2": ("CF-ProcedureStatus", {"held": "on-hold", "suspended": "on-hold"}),
    "CDA-3": ("CF-TelecomType", {"https": "url", "sms": "sms"}),
    "V2-1": ("table-hl70202-to-contact-point-system", {"CP": "phone"}),
}


@lru_cache(maxsize=None)
def published(name: str) -> dict[str, list[tuple[str, str, str]]]:
    """HL7's table: code -> [(target system, target code, its name)]. A code for which HL7 has no target has an empty list."""
    (path,) = FOLDER.glob(f"*/ConceptMap-{name}.json")
    found: dict[str, list[tuple[str, str, str]]] = {}
    for group in json.loads(path.read_text("utf-8"))["group"]:
        for element in group["element"]:
            targets = found.setdefault(element.get("code"), [])
            targets += [(group.get("target") or "", t["code"], t.get("display") or "") for t in element.get("target", []) if t.get("code")]
    return found


def names(name: str, into: str = "") -> dict[str, tuple[str, str]]:
    """Code -> (target code, the name that HL7 gives it). Of two targets, it is the first: HL7 says in words when the other one is meant.

    `into`: the end of the target system's address. A table can lead into two systems, such as a phone's `system` and its
    `use`, and then it has to be given: their codes must not be mixed."""
    rows = {code: [t for t in targets if t[0].endswith(into)] for code, targets in published(name).items() if code}
    systems = {t[0] for targets in rows.values() for t in targets}
    if len(systems) != 1:
        raise ValueError(f"{name} leads into {sorted(systems) or 'no system'}: say which one")
    return {code: targets[0][1:] for code, targets in rows.items() if targets}


def table(name: str, into: str = "") -> dict[str, str]:
    """The same, code to code, with what BEYOND adds."""
    codes = {code: target for code, (target, _) in names(name, into).items()}
    for about, more in BEYOND.values():
        codes |= more if about == name and "contact-point-use" not in into else {}
    return codes
