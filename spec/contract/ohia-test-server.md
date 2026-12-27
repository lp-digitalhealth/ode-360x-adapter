# The `ohia-test-server` FhirBackend

A `FhirBackend` plugin (name **`ohia-test-server`**) that drives the **OHIA FHIR test
server** ([`lp-digitalhealth/ohia-fhir-test-server`](https://github.com/lp-digitalhealth/ohia-fhir-test-server)).
It is a concrete ODE Native target for connectathon testing: a token-protected HAPI
R4 store plus receive endpoints that pull attachments with ARex. The server's own
reference is `docs/using-the-reference-server/API_REFERENCE.md` in that repository; if
this page and the server disagree, the server's published behavior is right and this
page is the defect.

It satisfies the same [`FhirBackend`](ports.md) methods as `generic-r4`. It differs in
**authentication**, **where a referral is delivered**, and **how attachments travel**.

## Configuration

| Setting | Env | Default | Meaning |
|---|---|---|---|
| `ode_native_base_url` | `ODE_ADAPTER_ODE_BASE_URL` | — | The server **root** (`https://<server-host>`), **no** `/fhir`, no trailing slash. |
| `ode_native_bearer_token` | `ODE_ADAPTER_ODE_BEARER_TOKEN` | — | The shared access token. **Never logged**, never echoed in an error. Sent as `Authorization: Bearer <token>` (capital `B`; lowercase is rejected with `401`). |
| `ode_delivery` | `ODE_ADAPTER_ODE_DELIVERY` | `receive` | `receive` → `POST /ode/receive/{use_case}`; `hie` → `POST /hie/connie/fhir` (the UC03 HIE seat); `store` → `POST /fhir` (a plain transaction: stored, **no** ARex callback). |
| `ode_use_case` | `ODE_ADAPTER_ODE_USE_CASE` | `uc03` | `{useCase}` for `receive`: `uc03`, `uc04a` or `uc07`. |
| `attachment_delivery` | | `arex` | See [`../mapping/attachments.md`](../mapping/attachments.md). The test server **pulls** (ARex); `inline` also works for small objects. |

## Method mapping

| Port method | HTTP | Notes |
|---|---|---|
| `submit_referral_bundle` | per `ode_delivery`: `POST {base}/ode/receive/{use_case}` · `POST {base}/hie/connie/fhir` · `POST {base}/fhir` | `Content-Type: application/fhir+json`, body a **transaction Bundle** (≤ 10 MB on receive/HIE). Returns HAPI's `transaction-response` Bundle. With `receive`, the response headers `Link: <…/ode/receipts/{id}>; rel="receipt"` and `X-Receipt-Id` name the **receipt**; keep the id on the episode. The reply does **not** wait for the ARex callback. |
| `update_task_status` | `PATCH {base}/fhir/Task/{id}` with a JSON Patch (`application/json-patch+json`) | Same patch body as `generic-r4`. |
| `update_request_status` | `PATCH {base}/fhir/ServiceRequest/{id}` | |
| `get_task` | `GET {base}/fhir/Task/{id}` | |
| `fetch_results` | `GET {base}/fhir/{Type}/{id}` for each `Task.output` reference | |
| `find_by_referral` | `GET {base}/fhir/Task?identifier=urn:ohia:referral-id\|<id>` and the same on `ServiceRequest`, `Appointment` and `Communication`; then what these name (results, diagnoses, medicines) | Returns **FHIR resources only**. The server defines no `referral-id` search parameter; use `identifier`. |
| `receipt_id_for(episode)` / `read_receipt(id)` (backend-specific, not on the `FhirBackend` port) | `GET {base}/ode/receipts/{id}` | A receipt is **not** a FHIR resource; it is never returned from `find_by_referral`. The engine keeps the receipt id on the episode and the episode inbox shows the receipt beside the resources. |
| `watch_tasks` | not supported | The server delivers no Subscription notifications; the bridge stays message-driven. |

## Receipts and the ARex callback

After a `receive` delivery the server pulls the images **from the bridge**. The result
is a **receipt** (`GET {base}/ode/receipts/{id}`): `state` is `pending`, then `complete`
(finished — successfully or not; read `findings` and `objects`), `failed` or
`interrupted`. A failed pull is a **result**, not an HTTP error. An implementation
SHOULD record the receipt id, expose its state in the episode inbox, and surface
non-empty `findings` as loss notes. `?wait=true` waits and returns the receipt as plain
JSON; use it in tests only.

## What the bridge must provide so the callback works

The test server is an ARex **client** of the bridge. For `attachment_delivery=arex`:

1. **A public `https` content URL.** `bridge_public_base_url` MUST be `https` and
   resolve to a public address; the server refuses `http`, private and loopback
   addresses, URLs off the ARex base's origin, and redirects.
2. **Register the server's identity at the bridge.** The server signs as client id
   `ohia-test-server` (`GET {base}/ode/identity`, shared token), `RS384`, public key at
   `GET {base}/arex/jwks.json` (open). The bridge's ARex client registry MUST hold that
   client, bound to the organization the server plays for the use case
   (`Organization/org-barton-springs-dental` for `uc04a`, `Organization/org-restorative-dental-tx`
   for `uc07`; `uc03` receivers are listed in the server's HIE configuration).
3. **The manifest's requesting organization** MUST be the organization the server plays, or
   the server records `REQUESTING_ORG_MISMATCH`.
4. **Manifest and content entries are in the Bundle** (profiles `arex-manifest` and
   `arex-content-entry`), the manifest `status` `current`, `arex-expires` in the future,
   and every content URL under the bridge's ARex base.
5. The bridge serves what [`../mapping/attachments.md`](../mapping/attachments.md)
   (*ARex content server*) lists, with the 300-second, single-manifest tokens.

## Known behavior to design around

- **One shared store.** Everyone with the token reads and writes the same HAPI. Use
  referral ids that identify the bridge's test (the server rewrites nothing on receive).
  Resource ids reused across use cases overwrite each other; do not send the sample
  data's fixed ids unless you mean to.
- **No profile validation.** Resources are stored as sent. A pass at the server is not
  an ODE conformance result; the bridge's own validation is separate.
- **No Subscription delivery.** `HAPI-0011` refuses a `Subscription` without the
  `backport-filter-criteria` extension; do not send one.
- **Limits.** Receive and HIE bodies ≤ 10 MB (`413`); the pull handles ≤ 20 objects,
  10 MB each, 50 MB total.
- **Errors.** `401` token; `415` content type; `422` not a transaction Bundle or
  unknown use case (nothing stored); `502` HAPI refused it (read `diagnostics`). Map
  them to the bridge's existing errors (`422` → bad input; `502` → backend failure);
  never retry a `422`.
- **Coverage, billing rail and inextricable linkage** never travel in 360X (see
  [`../mapping/loss-profile.md`](../mapping/loss-profile.md)); the bridge does not
  invent them on the FHIR side.

## Conformance

- [ ] Sends the token on every `/fhir`, `/ode` and `/hie` call and never logs it.
- [ ] Delivers per `ode_delivery`; records the receipt id from `X-Receipt-Id`.
- [ ] Reads the receipt and reports `findings` as loss notes.
- [ ] Supplies a reachable ARex content server and manifest for embedded media (see attachments).
- [ ] Passes the shared scenario fixtures against a stand-in server (a recorded or fake server is enough for CI; a live server is for connectathon runs).
