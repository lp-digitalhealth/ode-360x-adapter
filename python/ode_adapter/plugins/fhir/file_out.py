"""`file` backend: writes each referral as one FHIR transaction Bundle, instead of calling a server.

`<referral id>.json` in ODE_ADAPTER_OUTPUT_DIR. The same referral sent again replaces its file.
Later resources about a referral (a cancellation request, an answer) go beside it, as
`<referral id>.update-1.json` and so on: the referral's own file is never changed by them.
A referral id is unique only within the practice that gave it. The files of a second practice with the same
id are named `<referral id>@<practice>.json` and `<referral id>@<practice>.update-1.json`.
A change of status only (`update_task_status`) is returned, not written.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
from pathlib import Path

from ... import config
from ...registry import register
from .generic_r4 import GenericR4Backend

log = logging.getLogger("ode_adapter.file")


@register("fhir", "file")
class FileBackend(GenericR4Backend):
    def __init__(self, base_url: str | None = None, dry_run: bool | None = None,
                 output_dir: str | None = None):
        super().__init__(base_url=base_url, dry_run=True)       # it never calls a server
        self.folder = Path(output_dir or config.settings.output_dir)

    def submit_referral_bundle(self, bundle: dict) -> dict:
        request = _first(bundle, "ServiceRequest")
        about = request or next((e["resource"] for e in bundle["entry"] if _number(e["resource"])), {})
        number, whose = _number(about) or "unknown", _authority(about)
        name = _safe(number)
        self.folder.mkdir(parents=True, exist_ok=True)
        holds = lambda resources: any(_number(r) == number for r in resources)
        files = self._files(name, "")
        if (any(holds(found) and not _same_practice(found, whose) for _, found in files)            # another practice's
                or request and any(f == f"{name}.json" and not holds(found) for f, found in files)):    # another number's
            name = f"{name}@{_safe(whose or 'other')}"          # "@": in no id's name
        path = self.folder / f"{name}.json"
        if not request:
            n = 1
            while (path := self.folder / f"{name}.update-{n}.json").exists():
                n += 1
        self._write(path, bundle)
        return self._echo(bundle) | {"_file": path.name}

    reads_from = "file"
    writes_status = False

    def find_by_referral(self, referral_id: str) -> list[dict]:
        """What is in the files of this referral: the request first, then each update."""
        out: list[dict] = []
        for _, resources in self._files(_safe(referral_id), "(?:@.*?)?"):
            if any(_number(r) == referral_id for r in resources):   # a name can look like another's update
                out.extend(resources)
        return out

    def _files(self, name: str, practice: str) -> list[tuple[str, list[dict]]]:
        found = []
        for path in self.folder.glob("*.json"):
            m = re.fullmatch(re.escape(name) + practice + r"(?:\.update-(\d+))?\.json", path.name)
            if m:
                found.append((int(m[1] or 0), path.name, path))
        return [(n, _resources(path)) for _, n, path in sorted(found)]

    def _write(self, path: Path, bundle: dict) -> None:
        """All or nothing: a reader never sees half a file."""
        handle, temporary = tempfile.mkstemp(dir=self.folder, suffix=".part")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                json.dump(bundle, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def _first(bundle: dict, kind: str) -> dict | None:
    return next((e["resource"] for e in bundle.get("entry", [])
                 if e["resource"]["resourceType"] == kind), None)


def _identifiers(resource: dict | None) -> list[dict]:
    found = (resource or {}).get("identifier") or []
    return found if isinstance(found, list) else [found]


def _number(resource: dict) -> str | None:
    return next((i["value"] for i in _identifiers(resource) if i.get("system") == config.SYS_REFERRAL_ID), None)


def _authority(resource: dict | None) -> str | None:
    """Who gave the referral's number. An appointment also has a number of its own, from someone else."""
    number = _number(resource or {})
    return next((i["system"].removeprefix("urn:oid:") for i in _identifiers(resource)
                 if i.get("system", "").startswith("urn:oid:") and i.get("value") == number),
                next((i["assigner"].get("display") for i in _identifiers(resource)
                      if i.get("system") == config.SYS_REFERRAL_ID and i.get("assigner")), None))


def _same_practice(resources: list[dict], whose: str | None) -> bool:
    """A file with a request can be replaced: its practice must be the same, also when it is not known. Another
    file only gets a neighbor: one of an earlier version, which does not say whose it is, stays with the referral."""
    request = next((r for r in resources if r.get("resourceType") == "ServiceRequest"), None)
    if request:
        return _authority(request) == whose
    return next((a for a in map(_authority, resources) if a), whose) == whose


def _resources(path: Path) -> list[dict]:
    try:
        return [e["resource"] for e in json.loads(path.read_text("utf-8"))["entry"]]
    except (ValueError, KeyError, TypeError) as exc:
        log.error("%s can not be read and is left out: %s", path.name, type(exc).__name__)
        return []


def _safe(text: str) -> str:
    """A file name, never a path: the id comes from outside. Two ids never share a name."""
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", text)[:80].lstrip(".")
    return name if name == text else f"{name}-{hashlib.sha256(text.encode()).hexdigest()[:8]}"
