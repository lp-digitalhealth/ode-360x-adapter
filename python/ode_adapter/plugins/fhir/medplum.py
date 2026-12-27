"""Medplum backend — server-specific adaptation of the generic R4 backend.

Verified against Medplum 5.1.x. Medplum differs from a vanilla HAPI server in three
ways this plugin absorbs; everything else reuses :class:`GenericR4Backend`.

1. AUTH. Medplum requires OAuth2 SMART Backend Services auth on every request. This
   plugin runs the ``client_credentials`` grant (POST form-encoded client_id/secret
   to the token endpoint), caches the bearer token in-process using ``expires_in``
   (refreshing 60s early), sends ``Authorization: Bearer`` on every call, and on a
   401 refreshes once and retries the request once. The secret and token are never
   logged.

2. STRICT SEARCH. Medplum does not silently ignore unknown search params (so the
   ``referral-id`` param gives a 400)
   and rejects ``_include=*``. :meth:`find_by_referral` therefore searches by
   ``identifier`` only, with explicit (non-wildcard) includes.

3. WHAT ALREADY WORKS. POSTing the transaction Bundle to the FHIR base URL and the
   JSON-Patch status updates work as-is against Medplum; those methods are the
   generic backend's, with the auth header.

This is a pure transport adapter: it does not filter or transform Bundle contents.
The receiving Medplum server's access policy governs what it accepts.
"""
from __future__ import annotations

import time
from urllib.parse import urlsplit

from ... import config, cow
from ...config import settings
from ...ports import BackendError
from ...registry import register
from .generic_r4 import GenericR4Backend


@register("fhir", "medplum")
class MedplumBackend(GenericR4Backend):
    def __init__(self, base_url: str | None = None, dry_run: bool | None = None,
                 load_mode: str = "transaction",
                 client_id: str | None = None, client_secret: str | None = None,
                 token_url: str | None = None):
        super().__init__(base_url=base_url, dry_run=dry_run, load_mode=load_mode)
        self.client_id = client_id if client_id is not None else settings.medplum_client_id
        self.client_secret = (client_secret if client_secret is not None
                              else settings.medplum_client_secret)
        self.token_url = (token_url or settings.medplum_token_url
                         or self._derive_token_url(self.base_url))
        # In-process token cache. Never logged.
        self._token: str | None = None
        self._token_expiry: float = 0.0

    # -- auth ---------------------------------------------------------------- #
    @staticmethod
    def _derive_token_url(base_url: str) -> str:
        """<origin>/oauth2/token — the FHIR base is <origin>/fhir/R4, so the origin
        (scheme + host) is what carries the token endpoint."""
        parts = urlsplit(base_url)
        return f"{parts.scheme}://{parts.netloc}/oauth2/token"

    def _get_token(self, *, force: bool = False) -> str:
        """Return a cached bearer token, fetching a new one via client_credentials
        when missing, expired (60s early), or forced (after a 401)."""
        if not force and self._token and time.monotonic() < self._token_expiry:
            return self._token
        url, sent = self.token_url, {"grant_type": "client_credentials", "client_id": self.client_id,
                                     "client_secret": self.client_secret}
        resp = self._call("POST", url, data=sent, headers={"Content-Type": "application/x-www-form-urlencoded"})
        if resp.status_code != 200:                 # what the server says is not repeated: it can quote what was sent
            # Nor its status: a 404 here is not about a resource.
            raise BackendError(f"the server ({self.name}) gave no access token (HTTP {resp.status_code})")
        try:
            payload = {**resp.json()}
            payload["access_token"]
        except (ValueError, KeyError, TypeError):
            raise BackendError(f"the server ({self.name}) gave no access token") from None
        self._token = payload["access_token"]
        expires_in = float(payload.get("expires_in", 3600))
        self._token_expiry = time.monotonic() + max(expires_in - 60, 0)
        return self._token

    def _request(self, method: str, url: str, **kwargs):
        """Issue an authenticated request; on 401 refresh the token once and retry
        the request once."""
        headers = kwargs.pop("headers", None) or {}
        call = lambda **how: self._call(method, url, headers={"Authorization": f"Bearer {self._get_token(**how)}", **headers}, **kwargs)
        resp = call()
        return self._checked(call(force=True) if resp.status_code == 401 else resp, method, url)

    # -- reads (writes, and reading one resource: as generic) ------------------ #
    def find_by_referral(self, referral_id: str) -> list[dict]:
        """Live read of the resources written for this referral. Medplum-safe:
        searches by `identifier` only (no `referral-id` param, which Medplum 400s)
        and uses explicit, non-wildcard `_include`s (Medplum rejects `_include=*`).
        Entries are merged across resource types and deduped by resourceType/id."""
        if self.dry_run:
            return []
        ident = cow.token(config.SYS_REFERRAL_ID, referral_id)
        # `_include` values must be sent as repeated query params, not a single
        # comma-joined value; httpx serializes a list into repeated params.
        searches = (
            ("Task", {"identifier": ident,
                     "_include": ["Task:focus", "Task:patient"]}),
            ("ServiceRequest", {"identifier": ident,
                                "_include": "ServiceRequest:subject"}),
            ("Appointment", {"identifier": ident}),
            ("Communication", {"identifier": ident}),
        )
        out: list[dict] = []
        for rtype, params in searches:
            out += self._search(f"{self.base_url}/{rtype}", params)
        return self._with_what_they_name(out)
