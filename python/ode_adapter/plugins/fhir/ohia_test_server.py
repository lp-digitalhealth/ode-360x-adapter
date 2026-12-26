"""`ohia-test-server` FhirBackend — drives the OHIA FHIR test server.

Contract: spec/contract/ohia-test-server.md (the server's own API_REFERENCE.md wins if
they disagree). Differs from `generic-r4` in three ways:

* AUTH   — every call carries `Authorization: Bearer <token>` (capital B; lowercase is
           refused with 401). The token is NEVER logged and never echoed in an error.
* DELIVERY — `ode_delivery`: receive (POST /ode/receive/{use_case}), hie
           (POST /hie/connie/fhir) or store (POST /fhir). With `receive` the response
           headers `X-Receipt-Id` / `Link: <...>; rel="receipt"` name the receipt (the
           result of the server's ARex callback to the bridge); the id is returned to the
           engine under the transient `_receipt` key of the response Bundle.
* PATHS  — the base URL is the server ROOT (no /fhir); the FHIR store lives at {root}/fhir.

Errors: 401 -> BackendError, 413/415/422 -> BackendBadInput (never retried),
502/5xx -> BackendError. Messages carry only the status and the server's diagnostics.
Dry-run (the default) performs no HTTP, like generic-r4.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from ... import answer_text, config, cow
from ...config import settings
from ...ports import BackendBadInput, BackendError
from ...registry import register
from .generic_r4 import GenericR4Backend

log = logging.getLogger("ode_adapter.ohia_test_server")

MAX_RECEIVE_BYTES = 10 * 1024 * 1024
DELIVERIES = ("receive", "hie", "store")
USE_CASES = ("uc03", "uc04a", "uc07")
_REF = re.compile(r"^(?:.*/)?([A-Z][A-Za-z]+)/([A-Za-z0-9\-.]{1,64})(?:/_history/\S+)?$")


@register("fhir", "ohia-test-server")
class OhiaTestServerBackend(GenericR4Backend):
    def __init__(self, base_url: str | None = None, dry_run: bool | None = None,
                 load_mode: str = "transaction", *, token: str | None = None,
                 delivery: str | None = None, use_case: str | None = None,
                 http: Any = None):
        super().__init__(base_url=base_url, dry_run=dry_run, load_mode=load_mode)
        root = self.base_url
        if root.endswith("/fhir"):          # tolerate a FHIR base; the contract wants the root
            root = root[:-len("/fhir")]
        self.root = root.rstrip("/")
        self.fhir_base = f"{self.root}/fhir"
        self._token = token if token is not None else settings.ode_native_bearer_token
        self.delivery = (delivery or settings.ode_delivery).lower()
        self.use_case = (use_case or settings.ode_use_case).lower()
        if self.delivery not in DELIVERIES:
            raise ValueError(f"ode_delivery must be one of {DELIVERIES}")
        if self.delivery == "receive" and self.use_case not in USE_CASES:
            raise ValueError(f"ode_use_case must be one of {USE_CASES}")
        self._http = http                   # injectable (tests): any httpx.Client-like
        self._receipts: dict[str, str] = {}  # referral id -> receipt id (find_by_referral)

    def __repr__(self) -> str:
        return (f"OhiaTestServerBackend(root={self.root!r}, delivery={self.delivery!r}, "
                f"dry_run={self.dry_run})")

    # -- HTTP ---------------------------------------------------------------- #
    def _scrub(self, text: str) -> str:
        return text.replace(self._token, "***") if self._token else text

    def _request(self, method: str, url: str, **kwargs):
        import httpx
        headers = dict(kwargs.pop("headers", None) or {})
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            if self._http is not None:
                resp = self._http.request(method, url, headers=headers,
                                          follow_redirects=False, **kwargs)
            else:
                with httpx.Client(timeout=settings.request_timeout_seconds,
                                  follow_redirects=False) as client:
                    resp = client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise BackendError(self._scrub(
                f"ohia-test-server unreachable ({type(exc).__name__})")) from None
        self._raise_for_status(resp, method, url)
        return resp

    def _raise_for_status(self, resp, method: str, url: str) -> None:
        code = resp.status_code
        if code < 400:
            return
        detail = self._diagnostics(resp)
        msg = self._scrub(f"ohia-test-server {method} {_path(url)} -> HTTP {code}"
                          f"{': ' + detail if detail else ''}")
        if code in (413, 415, 422):
            raise BackendBadInput(msg, code)      # nothing stored; never retry
        if code == 401:
            raise BackendError(self._scrub(
                f"ohia-test-server rejected the access token (HTTP 401) on "
                f"{method} {_path(url)}; check ode_native_bearer_token "
                "(header must be 'Authorization: Bearer <token>')."), code)
        raise BackendError(msg, code)

    @staticmethod
    def _diagnostics(resp) -> str:
        try:
            doc = resp.json()
        except Exception:
            return ""
        if isinstance(doc, dict):
            if doc.get("resourceType") == "OperationOutcome":
                bits = [i.get("diagnostics") or (i.get("details") or {}).get("text")
                        for i in doc.get("issue", [])]
                return "; ".join(b for b in bits if b)[:400]
            return str(doc.get("error") or "")[:400]
        return ""

    # -- writes -------------------------------------------------------------- #
    def _delivery_url(self) -> str:
        if self.delivery == "receive":
            return f"{self.root}/ode/receive/{self.use_case}"
        if self.delivery == "hie":
            return f"{self.root}/hie/connie/fhir"
        return f"{self.root}/fhir"

    def submit_referral_bundle(self, bundle: dict) -> dict:
        if self.dry_run:
            result = self._echo(bundle)
            rid = _referral_id(bundle)
            result["_receipt"] = {"id": f"dry-run-receipt-{rid or 'x'}",
                                  "delivery": self.delivery, "dry_run": True}
            if rid:
                self._receipts[rid] = result["_receipt"]["id"]
            return result
        body = json.dumps(bundle).encode("utf-8")
        if self.delivery in ("receive", "hie") and len(body) > MAX_RECEIVE_BYTES:
            raise BackendBadInput(
                f"bundle is {len(body)} bytes; the server accepts at most "
                f"{MAX_RECEIVE_BYTES} on receive/HIE routes (HTTP 413)", 413)
        resp = self._request("POST", self._delivery_url(), content=body,
                             headers={"Content-Type": "application/fhir+json",
                                      "Accept": "application/fhir+json"})
        result = resp.json()
        receipt = self._receipt_from(resp)
        if receipt:
            result["_receipt"] = receipt
            rid = _referral_id(bundle)
            if rid:
                self._receipts[rid] = receipt["id"]
        return result

    @staticmethod
    def _receipt_from(resp) -> dict | None:
        rid = resp.headers.get("X-Receipt-Id")
        link = None
        m = re.search(r'<([^>]+)>\s*;\s*rel="?receipt"?', resp.headers.get("Link", ""))
        if m:
            link = m.group(1)
            if not rid:
                rid = link.rstrip("/").rsplit("/", 1)[-1]
        return {"id": rid, "link": link} if rid else None

    @staticmethod
    def _task_patch(status, reason, business_status, outputs, owner, status_reason,
                    note, period_end) -> list[dict]:
        status_reason_val = status_reason or ({"text": reason} if reason else None)
        owner_val = {"reference": owner} if isinstance(owner, str) else owner
        patch = [{"op": "replace", "path": "/status", "value": status}]
        if status_reason_val:
            patch.append({"op": "add", "path": "/statusReason", "value": status_reason_val})
        if business_status:
            patch.append({"op": "add", "path": "/businessStatus",
                          "value": cow.business_status_concept(business_status)})
        if owner_val:
            patch.append({"op": "add", "path": "/owner", "value": owner_val})
        if note:
            patch.append({"op": "add", "path": "/note", "value": [{"text": note}]})
        if period_end:
            patch.append({"op": "add", "path": "/restriction",
                          "value": {"period": {"end": period_end}}})
        if outputs:
            patch.append({"op": "add", "path": "/output", "value": outputs})
        return patch

    def update_task_status(self, task_id: str, status: str,
                           reason: str | None = None,
                           business_status: str | None = None,
                           outputs: list[dict] | None = None,
                           *, owner: str | dict | None = None,
                           status_reason: dict | None = None,
                           note: str | None = None,
                           period_end: str | None = None) -> dict:
        if self.dry_run:
            return super().update_task_status(
                task_id, status, reason, business_status, outputs, owner=owner,
                status_reason=status_reason, note=note, period_end=period_end)
        patch = self._task_patch(status, reason, business_status, outputs, owner,
                                 status_reason, note, period_end)
        return self._request("PATCH", f"{self.fhir_base}/Task/{task_id}",
                             content=json.dumps(patch).encode(),
                             headers={"Content-Type": "application/json-patch+json",
                                      "Accept": "application/fhir+json"}).json()

    def update_request_status(self, request_id: str, status: str,
                              reason: str | None = None) -> dict:
        if self.dry_run:
            return super().update_request_status(request_id, status, reason)
        patch = [{"op": "replace", "path": "/status", "value": status}]
        return self._request("PATCH", f"{self.fhir_base}/ServiceRequest/{request_id}",
                             content=json.dumps(patch).encode(),
                             headers={"Content-Type": "application/json-patch+json",
                                      "Accept": "application/fhir+json"}).json()

    # -- reads --------------------------------------------------------------- #
    def get_task(self, task_id: str) -> dict:
        if self.dry_run:
            return super().get_task(task_id)
        return self._get(f"{self.fhir_base}/Task/{task_id}")

    def _get(self, url: str, **kwargs) -> dict:
        return self._request("GET", url, headers={"Accept": "application/fhir+json"},
                             **kwargs).json()

    @property
    def fhir_address(self) -> str:
        return self.fhir_base

    def read(self, address: str) -> dict | None:
        return None if self.dry_run else self._get(f"{self.fhir_base}/{address}")

    def fetch_results(self, task_id: str) -> list[dict]:
        """GET {base}/fhir/{Type}/{id} for each Task.output reference, and for each medication on a list among them."""
        if self.dry_run:
            return []
        task = self.get_task(task_id)
        out: list[dict] = []
        for o in task.get("output", []):
            ref = (o.get("valueReference") or {}).get("reference") or ""
            m = _REF.match(ref)
            if m and not ref.startswith("urn:"):
                out.append(self._get(f"{self.fhir_base}/{m.group(1)}/{m.group(2)}"))
        return answer_text.with_listed(out, self.read, self.fhir_address)

    def find_by_referral(self, referral_id: str) -> list[dict]:
        """Task and ServiceRequest by `identifier` (the server defines no `referral-id`
        search parameter). The ARex callback receipt is read separately with
        get_receipt (it is not a FHIR resource)."""
        if self.dry_run:
            return []
        ident = f"{config.SYS_REFERRAL_ID}|{referral_id}"
        seen: set[tuple[str, str]] = set()
        out: list[dict] = []
        for rtype in ("Task", "ServiceRequest"):
            bundle = self._get(f"{self.fhir_base}/{rtype}", params={"identifier": ident})
            for e in bundle.get("entry", []):
                res = e.get("resource") or {}
                key = (res.get("resourceType", ""), res.get("id", ""))
                if key not in seen:
                    seen.add(key)
                    out.append(res)
        return out

    def receipt_id_for(self, referral_id: str) -> str | None:
        return self._receipts.get(referral_id)

    def get_receipt(self, receipt_id: str, *, wait: bool = False) -> dict | None:
        """GET {base}/ode/receipts/{id}. state: pending | complete | failed |
        interrupted. A failed pull is a RESULT (read `findings`), not an HTTP error.
        `wait=True` (tests only) blocks until the callback finishes."""
        if self.dry_run:
            return {"id": receipt_id, "state": "dry-run", "findings": [], "objects": []}
        params = {"wait": "true"} if wait else None
        return self._get(f"{self.root}/ode/receipts/{receipt_id}", params=params)


def _path(url: str) -> str:
    return re.sub(r"^https?://[^/]+", "", url)


def _referral_id(bundle: dict) -> str | None:
    for e in bundle.get("entry", []):
        for ident in (e.get("resource") or {}).get("identifier", []) or []:
            if isinstance(ident, dict) and ident.get("system") == config.SYS_REFERRAL_ID:
                return ident.get("value")
    return None
