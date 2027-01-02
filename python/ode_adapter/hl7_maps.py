"""The code tables of HL7's two mapping guides, read from HL7's own files.

  hl7/ccda-2.0.0/         C-CDA on FHIR 2.0.0 (package hl7.fhir.us.ccda), names CF-… and FC-…
  hl7/v2mappings-1.0.0/   HL7 v2 to FHIR 1.0.0 (package hl7.fhir.uv.v2mappings), names table-hl7…

The files are as HL7 published them (CC0), and hl7/SHA256SUMS shows it. Nobody edits them: a newer
version of a guide is a new folder.

Some senders write what C-CDA does not allow. HL7's tables do not have to cover that, and the bridge
should not fail on it: LENIENT says how it reads such codes, and nothing else may be added to a table.
The numbers are those of "When a sender breaks C-CDA" in spec/mapping/ccda-to-fhir.md.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

FOLDER = Path(__file__).parent / "hl7"

# number -> (HL7's table, how the bridge reads codes that are not in it)
LENIENT = {
    "L-1": ("CF-MedicationStatus", {"held": "on-hold", "cancelled": "cancelled", "new": "active", "normal": "active"}),
    "L-2": ("CF-TelecomType", {"https": "url", "sms": "sms"}),          # sms: HL7 says so in a comment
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
    """The same, code to code, with LENIENT."""
    codes = {code: target for code, (target, _) in names(name, into).items()}
    for about, more in LENIENT.values():
        codes |= more if about == name else {}
    return codes
