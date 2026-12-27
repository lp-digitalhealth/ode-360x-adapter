"""Generic FHIR R4 backend — works with any conformant R4 server (e.g. HAPI).

Default plugin. In dry-run it echoes the bundle with synthetic ids so the adapter
runs with no live server.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from ... import config, cow
from ...config import settings
from ...ports import BackendBadInput, BackendError, FhirBackend
from ...registry import register


@register("fhir", "generic-r4")
class GenericR4Backend(FhirBackend):
    def __init__(self, base_url: str | None = None, dry_run: bool | None = None,
                 load_mode: str = "transaction"):
        self.base_url = (base_url or settings.ode_native_base_url).rstrip("/")
        self.dry_run = settings.dry_run if dry_run is None else dry_run
        self.load_mode = load_mode  # "transaction" (POST bundle) by default

    @property
    def reads_from(self) -> str:
        return "dry-run" if self.dry_run else "fhir-server"

    # -- HTTP ---------------------------------------------------------------- #
    def _call(self, method: str, url: str, **kwargs):
        """One request. A server that does not answer is a BackendError, as is one that refuses (`_checked`)."""
        import httpx
        try:
            with httpx.Client(timeout=settings.request_timeout_seconds) as client:
                return client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise BackendError(f"the FHIR server ({self.name}) can not be reached ({type(exc).__name__})") from None

    def _checked(self, resp, method: str, url: str):
        code = resp.status_code
        if 200 <= code < 300:
            return resp
        why = _diagnostics(resp)
        said = f"the FHIR server ({self.name}) answered {method} {re.sub(r'^https?://[^/]+|[?].*$', '', url)} with HTTP {code}{': ' + why if why else ''}"
        if method == "POST" and code in (400, 413, 415, 422):       # a transaction is stored whole, or not at all
            raise BackendBadInput(f"{said}. Nothing was stored", code)
        raise BackendError(said, code)

    def _request(self, method: str, url: str, **kwargs):
        return self._checked(self._call(method, url, **kwargs), method, url)

    def _json(self, method: str, url: str, **kwargs) -> dict:
        try:
            found = self._request(method, url, **kwargs).json()
        except ValueError as exc:
            if isinstance(exc, BackendBadInput):
                raise
            raise BackendError(f"the FHIR server ({self.name}) gave an answer that is not JSON") from None
        return found if isinstance(found, dict) else {}

    # -- writes -------------------------------------------------------------- #
    def submit_referral_bundle(self, bundle: dict) -> dict:
        if self.dry_run:
            return self._echo(bundle)
        return self._json("POST", self.base_url, json=bundle, headers={"Content-Type": "application/fhir+json"})

    def update_task_status(self, task_id: str, status: str,
                           reason: str | None = None,
                           business_status: str | None = None,
                           outputs: list[dict] | None = None,
                           *, owner: str | dict | None = None,
                           status_reason: dict | None = None,
                           note: str | None = None,
                           period_end: str | None = None) -> dict:
        status_reason_val = status_reason or ({"text": reason} if reason else None)
        owner_val = ({"reference": owner} if isinstance(owner, str) else owner)
        if self.dry_run:
            task = {"resourceType": "Task", "id": task_id, "status": status}
            if status_reason_val:
                task["statusReason"] = status_reason_val
            if business_status:
                task["businessStatus"] = cow.business_status_concept(business_status)
            if owner_val:
                task["owner"] = owner_val
            if note:
                task["note"] = [{"text": note}]
            if period_end:
                task["restriction"] = {"period": {"end": period_end}}
            if outputs:
                task["output"] = outputs
            return task
        now = self.get_task(task_id) if note or outputs else {}         # what is there stays
        return self._json("PATCH", f"{self.base_url}/Task/{task_id}",
                          json=self._task_patch(now, status, status_reason_val, business_status, outputs, owner_val, note, period_end),
                          headers={"Content-Type": "application/json-patch+json"})

    @staticmethod
    def _task_patch(now: dict, status, status_reason, business_status, outputs, owner, note, period_end) -> list[dict]:
        """JSON Patch for a Task that is `now` on the server. Notes and outputs are added to those that it has."""
        patch = [{"op": "replace", "path": "/status", "value": status}]
        for path, value in (("/statusReason", status_reason),
                            ("/businessStatus", business_status and cow.business_status_concept(business_status)),
                            ("/owner", owner),
                            ("/restriction", period_end and {"period": {"end": period_end}})):
            if value:
                patch.append({"op": "add", "path": path, "value": value})
        for path, there, more in (("/note", now.get("note"), [{"text": note}] if note else []),
                                  ("/output", now.get("output"), outputs or [])):
            if there:
                patch += [{"op": "add", "path": f"{path}/-", "value": value} for value in more if value not in there or path == "/note"]
            elif more:
                patch.append({"op": "add", "path": path, "value": more})
        return patch

    def update_request_status(self, request_id: str, status: str,
                              reason: str | None = None) -> dict:
        if self.dry_run:
            sr = {"resourceType": "ServiceRequest", "id": request_id, "status": status}
            if reason:
                sr["_status_reason"] = reason
            return sr
        return self._json("PATCH", f"{self.base_url}/ServiceRequest/{request_id}",
                          json=[{"op": "replace", "path": "/status", "value": status}],
                          headers={"Content-Type": "application/json-patch+json"})

    # -- reads --------------------------------------------------------------- #
    def get_task(self, task_id: str) -> dict:
        if self.dry_run:
            return {"resourceType": "Task", "id": task_id, "status": "requested"}
        return self._json("GET", f"{self.base_url}/Task/{task_id}")

    @property
    def fhir_address(self) -> str:
        return self.base_url

    def read(self, address: str) -> dict | None:
        return None if self.dry_run else self._json("GET", f"{self.base_url}/{address}")

    def find_by_referral(self, referral_id: str) -> list[dict]:
        """Live read: the resources the bridge wrote for this referral. In dry-run nothing was written, so there is
        nothing to read. By `identifier`, which every R4 server knows, with what they point to and what points to
        them if the server can do that; and what a Task or a ServiceRequest names."""
        if self.dry_run:
            return []
        ident = {"identifier": f"{config.SYS_REFERRAL_ID}|{referral_id}"}
        out: list[dict] = []
        for rtype in ("Task", "ServiceRequest", "Appointment", "Communication"):
            url = f"{self.base_url}/{rtype}"
            try:
                out += self._search(url, ident | {"_include": "*", "_revinclude": "*"})
            except BackendError as exc:
                if exc.status is None or exc.status == 401 or exc.status >= 500 and exc.status != 501:
                    raise
                out += self._search(url, ident)         # a server that does not know the wildcards
        return self._with_what_they_name(out)

    def _search(self, url: str, params: dict) -> list[dict]:
        """All pages. The next page is asked for at this server's own address, whatever name it calls itself."""
        found, asked = [], set()
        page = self._json("GET", url, params=params)
        while True:
            found += [e["resource"] for e in page.get("entry", [])
                      if e.get("resource") and (e.get("search") or {}).get("mode") != "outcome"]
            following = next((x.get("url") for x in page.get("link", []) if x.get("relation") == "next"), None)
            if not following or following in asked:
                return found
            asked.add(following)
            where = urlsplit(following)
            here = url if where.path.rstrip("/").endswith("/" + url.rsplit("/", 1)[1]) else self.base_url
            page = self._json("GET", f"{here}?{where.query}")

    def _with_what_they_name(self, found: list[dict]) -> list[dict]:
        """Each resource once, and what a Task, a ServiceRequest or a List names that the search did not bring: FHIR has no
        `_include` for results (`Task.output`), diagnoses, medicines and allergies."""
        out = {f"{r.get('resourceType')}/{r.get('id')}": r for r in found}
        todo = list(out.values())
        while todo:
            res = todo.pop(0)
            if res.get("resourceType") not in ("Task", "ServiceRequest", "List", "PractitionerRole", "Coverage"):
                continue
            for address in _references(res):
                address = address.split("/_history/")[0]
                if address in out or not re.fullmatch(r"[A-Z][A-Za-z]+/[A-Za-z0-9\-.]{1,64}", address):
                    continue
                try:
                    out[address] = self.read(address)
                    todo.append(out[address])
                except BackendError as exc:
                    if exc.status not in (403, 404, 410):     # deleted since then, or not for the bridge to see
                        raise
        return list(out.values())

    # -- helpers ------------------------------------------------------------- #
    @staticmethod
    def _echo(bundle: dict) -> dict:
        entries = []
        for i, e in enumerate(bundle.get("entry", [])):
            res = dict(e["resource"])
            rtype = res["resourceType"]
            res["id"] = f"{rtype.lower()}-{i + 1}"
            entries.append({"response": {"status": "201 Created",
                                         "location": f"{rtype}/{res['id']}"},
                            "resource": res})
        return {"resourceType": "Bundle", "type": "transaction-response",
                "entry": entries}


def _diagnostics(resp) -> str:
    """What the server says is wrong, if it says it in FHIR."""
    try:
        issues = resp.json().get("issue") or []
        said = [i.get("diagnostics") or (i.get("details") or {}).get("text") for i in issues]
    except Exception:
        return ""
    return "; ".join(x for x in said if x)[:400]


def _references(what) -> list[str]:
    if isinstance(what, list):
        return [a for x in what for a in _references(x)]
    if not isinstance(what, dict):
        return []
    own = [what["reference"]] if isinstance(what.get("reference"), str) else []
    return own + [a for x in what.values() for a in _references(x)]
