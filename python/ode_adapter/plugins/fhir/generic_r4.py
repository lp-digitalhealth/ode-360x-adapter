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

WITH_NUMBER = ("Task", "ServiceRequest", "Appointment", "Communication")     # these carry the referral's number
MOST_PAGES, MOST_READS = 100, 500           # far more than a referral has: a server that never ends must not hold the bridge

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
        raise BackendError(said, code, gone=_says_gone(resp))

    def _request(self, method: str, url: str, **kwargs):
        return self._checked(self._call(method, url, **kwargs), method, url)

    def _json(self, method: str, url: str, **kwargs) -> dict:
        return self._body(self._request(method, url, **kwargs), method)

    def _body(self, resp, method: str) -> dict:
        if method in ("PATCH", "PUT") and not getattr(resp, "content", b"?"):
            return {}                                       # done, and the server has nothing to say about it
        try:
            found = resp.json()
        except ValueError:
            found = None
        if not isinstance(found, dict):
            raise BackendError(f"the FHIR server ({self.name}) gave an answer to {method} that is not FHIR")
        return found

    def _stored(self, answer: dict) -> dict:
        """The answer to a transaction, if nothing in it was refused. A transaction is stored whole or not at all, but a
        server can treat it as a batch."""
        refused = [e["response"] for e in answer.get("entry") or [] if str((e.get("response") or {}).get("status", ""))[:1] in ("4", "5")]
        if refused:
            why = _said(refused[0].get("outcome"))
            raise BackendError(f"the FHIR server ({self.name}) refused {len(refused)} of the {len(answer['entry'])} parts, "
                               f"and may have stored the others{': ' + why if why else ''}")
        return answer

    # -- writes -------------------------------------------------------------- #
    def submit_referral_bundle(self, bundle: dict) -> dict:
        if self.dry_run:
            return self._echo(bundle)
        return self._stored(self._json("POST", self.base_url, json=bundle, headers={"Content-Type": "application/fhir+json"}))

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
        return self._json("PATCH", f"{self.fhir_address}/Task/{task_id}",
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
        return self._json("PATCH", f"{self.fhir_address}/ServiceRequest/{request_id}",
                          json=[{"op": "replace", "path": "/status", "value": status}],
                          headers={"Content-Type": "application/json-patch+json"})

    # -- reads --------------------------------------------------------------- #
    def get_task(self, task_id: str) -> dict:
        if self.dry_run:
            return {"resourceType": "Task", "id": task_id, "status": "requested"}
        return self._json("GET", f"{self.fhir_address}/Task/{task_id}")

    @property
    def fhir_address(self) -> str:
        return self.base_url

    def read(self, address: str) -> dict | None:
        return None if self.dry_run else self._json("GET", f"{self.fhir_address}/{address}")

    def find_by_referral(self, referral_id: str) -> list[dict]:
        """Live read: the resources the bridge wrote for this referral. In dry-run nothing was written, so there is
        nothing to read. By `identifier`, which every R4 server knows; then what those resources name."""
        if self.dry_run:
            return []
        ident = {"identifier": cow.token(config.SYS_REFERRAL_ID, referral_id)}
        out: list[dict] = []
        for rtype in WITH_NUMBER:
            url = f"{self.fhir_address}/{rtype}"
            try:
                out += self._search(url, ident | {"_revinclude": "Provenance:target"})
            except BackendError as exc:
                if exc.status is None or exc.status == 401 or exc.status >= 500 and exc.status != 501:
                    raise
                if exc.gone and rtype not in ("Task", "ServiceRequest"):
                    continue                            # a server that does not know the type has none
                out += self._search(url, ident)         # one that does not know `_revinclude`
        return self._with_what_they_name(out)

    def _search(self, url: str, params: dict) -> list[dict]:
        """All pages. The next page is asked for at this server's own address, whatever name it calls itself."""
        found = []
        fresh = {"headers": {"Accept": "application/fhir+json", "Cache-Control": "no-cache"}}   # HAPI gives the last answer again for a minute
        page = self._json("GET", url, params=params, **fresh)
        for _ in range(MOST_PAGES):
            found += [e["resource"] for e in page.get("entry", [])
                      if e.get("resource") and (e.get("search") or {}).get("mode") != "outcome"]
            following = next((x.get("url") for x in page.get("link", []) if x.get("relation") == "next"), None)
            if not following:
                return found
            where = urlsplit(following)
            here = url if where.path.rstrip("/").endswith("/" + url.rsplit("/", 1)[1]) else self.fhir_address
            page = self._json("GET", f"{here}?{where.query}", **fresh)
        raise BackendError(f"the FHIR server ({self.name}) gave more than {MOST_PAGES} pages for one referral")

    def _with_what_they_name(self, found: list[dict]) -> list[dict]:
        """Each resource once, and what the referral's own resources name: results, diagnoses, medicines, insurance.
        FHIR has no `_include` for most of these. Never what names them, and never another Task or request: a worklist of
        the dental system holds the referrals of all patients. The referral's own were found by its number."""
        out = {f"{r.get('resourceType')}/{r.get('id')}": r for r in found}
        todo, reads = [r for r in out.values() if r.get("resourceType") in WITH_NUMBER], 0
        while todo:
            for address in _references(todo.pop(0)):
                address = address.removeprefix(f"{self.fhir_address}/").split("/_history/")[0]
                if (address in out or not re.fullmatch(r"[A-Z][A-Za-z]+/[A-Za-z0-9\-.]{1,64}", address)
                        or address.split("/")[0] in WITH_NUMBER):
                    continue
                reads += 1
                if reads > MOST_READS:
                    raise BackendError(f"one referral on the FHIR server ({self.name}) names more than {MOST_READS} resources")
                try:
                    out[address] = self.read(address)
                except BackendError as exc:
                    if not exc.gone and exc.status != 403:     # deleted since then, or not for the bridge to see
                        raise
                    continue
                if address.split("/")[0] in ("List", "PractitionerRole", "Coverage"):
                    todo.append(out[address])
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
        return _said(resp.json())
    except Exception:
        return ""


def _says_gone(resp) -> bool:
    try:
        return resp.status_code in (404, 410) and resp.json().get("resourceType") == "OperationOutcome"
    except Exception:
        return False


def _said(outcome) -> str:
    try:
        issues = outcome.get("issue") or []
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
