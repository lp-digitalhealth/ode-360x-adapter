# 360/ODE Adapter — OHIA Reference Implementation

> **New here?** Start with the [usage guide](../docs/ONBOARDING.md). This page is the reference for developers.

A bridging **edge server** between **IHE 360X** (closed-loop referral over Direct /
XDM / HL7 v2 / C-CDA) and **ODE Native** (FHIR R4 realization of the Clinical Order
Workflows framework, with oral-health profiles).

The adapter lets a medical EHR keep speaking 360X end to end while the dental system
speaks only modern FHIR. It is the implementation of the "Medical provider ⟷ dentist"
bridge described in the ODE architecture and the PSS-2779 scope statement.

> **Status: reference / Connectathon. Expect refactoring.** This implements the core
> closed-loop happy path with honest stubs at the edges; see *What is implemented vs.
> stubbed*. It is structured so the mapping logic is the readable centerpiece and the
> transport plumbing is swappable.

> **Plug and play.** The FHIR server and the IHE transport are swappable plugins
> behind three ports (plus two ARex content ports for attachments) — change a config
> value, not code, to move between HAPI and OnyxOS, or between a JSON test envelope and
> real Direct/XDM (the `direct` plugin is a scaffold; `xdm-zip` reads and writes the package itself). See
> [**ARCHITECTURE.md**](../ARCHITECTURE.md) at the repo root.

---

## Quick start

```bash
# zero external dependencies needed for the demo (pure stdlib)
python samples/demo.py
```

The demo runs a full cycle with no live FHIR server: inbound **PCC-55 Referral
Request** (C-CDA) → FHIR Bundle on ODE Native → dental completion → outbound
**PCC-57 Referral Outcome** (C-CDA), and prints the **loss notes** showing which
dental data could only be carried as narrative.

To run the HTTP service:

```bash
pip install -e ".[server,fhir]"
export ODE_ADAPTER_INBOUND_TOKEN=$(openssl rand -hex 32)   # without it every push is refused
export ODE_ADAPTER_STORE_KEEP_DAYS=90   # days to keep the record of a closed referral: your choice
uvicorn ode_adapter.app:app --reload
curl -s -X POST localhost:8000/360x/inbound \
     -H "Authorization: Bearer $ODE_ADAPTER_INBOUND_TOKEN" \
     -H 'Content-Type: application/json' \
     -d @samples/inbound_pcc55.json | python -m json.tool
curl -s localhost:8000/plugins | python -m json.tool   # see swappable plugins
```

To send a real package and get a FHIR file:

```bash
ODE_ADAPTER_FHIR_BACKEND=file ODE_ADAPTER_OUTPUT_DIR=./ode-out uvicorn ode_adapter.app:app
curl -s -X POST localhost:8000/360x/inbound -H "Authorization: Bearer $ODE_ADAPTER_INBOUND_TOKEN" \
     -H 'Content-Type: application/zip' --data-binary @package.zip
```

The build runs HL7's FHIR validator on such files, on those of referrals that the dentist places, and on what is written from answers and results that come in, against the ODE guide:
`tools/validate_output.py`. It needs Node.js, to read the demo page's example.

By default `ODE_ADAPTER_DRY_RUN=true` (the ODE client echoes bundles instead of
POSTing). Point at a real FHIR server and disable dry-run:

```bash
export ODE_ADAPTER_DRY_RUN=false
export ODE_ADAPTER_ODE_BASE_URL=https://your-ode-native.example.org/fhir
```

### FHIR backend plugins

Select the backend with `ODE_ADAPTER_FHIR_BACKEND` (default `generic-r4`).

| Backend | `ODE_ADAPTER_FHIR_BACKEND` | Notes | Extra env vars |
|---|---|---|---|
| File | `file` | writes one transaction Bundle for each referral, named by referral id; no server needed | `ODE_ADAPTER_OUTPUT_DIR` (default `./ode-out`) |
| Generic R4 | `generic-r4` | any conformant R4 server (e.g. HAPI); default | — |
| OnyxOS | `onyx` | server-specific PUT/upsert loading | — |
| Medplum | `medplum` | Medplum 5.1.x; OAuth2 SMART Backend Services auth + Medplum-safe search | `ODE_ADAPTER_MEDPLUM_CLIENT_ID`, `ODE_ADAPTER_MEDPLUM_CLIENT_SECRET`, `ODE_ADAPTER_MEDPLUM_TOKEN_URL` (optional; defaults to `<origin>/oauth2/token`) |
| OHIA test server | `ohia-test-server` | the connectathon server: shared bearer token, `/ode/receive/{useCase}` delivery with ARex image callback, receipts (see below) | `ODE_ADAPTER_ODE_BEARER_TOKEN`, `ODE_ADAPTER_ODE_DELIVERY`, `ODE_ADAPTER_ODE_USE_CASE` |

The Medplum backend runs the `client_credentials` grant, caches the bearer token
in-process (refreshing 60s early), retries once on a 401, and sends
`Authorization: Bearer` on every call. The client secret and token are never logged.
It is a pure transport adapter — Bundle contents are not filtered or transformed; the
server's access policy governs what it accepts.

```bash
export ODE_ADAPTER_FHIR_BACKEND=medplum
export ODE_ADAPTER_ODE_BASE_URL=https://your-project.medplum.com/fhir/R4
export ODE_ADAPTER_MEDPLUM_CLIENT_ID=...        # SMART Backend Services client
export ODE_ADAPTER_MEDPLUM_CLIENT_SECRET=...    # keep out of logs / VCS
```

---

## `ohia-test-server` quick start

The `ohia-test-server` backend drives the OHIA FHIR test server
([contract](../spec/contract/ohia-test-server.md)). The adapter delivers the referral
(with images published under an ARex manifest the *bridge* serves), then the server
calls back to the bridge and pulls the images; you read the result as a **receipt**.

```bash
pip install -e ".[server,arex]"          # fastapi + cryptography + httpx

# 1. The stand-in (no network, nothing to configure): the whole loop in-process
python samples/demo_test_server.py

# 2. The real server. Replace the placeholders; never commit real values.
export ODE_ADAPTER_FHIR_BACKEND=ohia-test-server
export ODE_ADAPTER_DRY_RUN=false
export ODE_ADAPTER_ODE_BASE_URL="https://<server-host>"       # server ROOT: no /fhir
export ODE_ADAPTER_ODE_BEARER_TOKEN="<your-token>"            # never logged or echoed
export ODE_ADAPTER_ODE_USE_CASE=uc04a                         # uc03 | uc04a | uc07
export ODE_ADAPTER_BRIDGE_PUBLIC_BASE_URL="https://<bridge-host>"   # https, public
export ODE_ADAPTER_AREX_CLIENTS_FILE=./arex-clients.json      # registers the server (below)
export ODE_ADAPTER_AREX_PRIVATE_KEY=./bridge-arex-key.pem     # only to PULL from dental systems
python samples/demo_test_server.py --live --use-case uc04a --port 8000
# or run the service:  uvicorn ode_adapter.app:app   (the bridge's ARex server is at /arex)
```

Before the server can call back, **register it with the bridge** (client id
`ohia-test-server`, `RS384`, public key at `GET https://<server-host>/arex/jwks.json`,
identity at `GET https://<server-host>/ode/identity` with the token) in the clients
file, in the same shape as the server's own `clients.json`:

```json
{"clients": [{"clientId": "ohia-test-server",
              "requestingOrganization": "Organization/org-restorative-dental-tx",
              "organizationsByUseCase": {"uc04a": "Organization/org-barton-springs-dental"},
              "jwks": {"keys": [{"kty": "RSA", "kid": "ohia-server-1", "alg": "RS384",
                                 "n": "<modulus>", "e": "AQAB"}]}}]}
```

(`--live` fetches the identity and key for you.) Read the result:
`GET /episodes/{referral_id}/inbox` returns the receipt (`state`: `submitted` →
`pending` → `complete` | `failed` | `interrupted`, plus `findings` and per-object
status) with its loss notes. The loss notes of the conversion are in the answer to the message only.

Delivery (`ODE_ADAPTER_ODE_DELIVERY`): `receive` (default) `POST /ode/receive/{use_case}`
with the ARex callback and a receipt; `hie` `POST /hie/connie/fhir`; `store`
`POST /fhir` (stored, no ARex callback, no receipt). HTTP 422/413/415 for a Bundle
become a 422 at the bridge (never retried); any other refusal or fault is a 502 (the message never
contains the token).

---

## Attachments (ARex)

Implements [`spec/mapping/attachments.md`](../spec/mapping/attachments.md). The bridge
plays both ARex roles:

| Case | What the bridge does | Code |
|---|---|---|
| 1 inbound (physician → dentist) | extracts `observationMedia` (type from the bytes, size, SHA-256; inbound ceiling + loss note), then per `attachment_delivery`: **`arex`** — publishes a manifest `List` + content-entry `DocumentReference`s on its own content server, puts them in the referral Bundle (`PUT`, urls under `bridge_public_base_url`), links them to the ServiceRequest (`supportingInfo`), Task (`input`) and patient; **`inline`** — `DocumentReference.attachment.data` | `ccda_to_fhir.py`, `attachments.py`, `arex_server.py` |
| 2 outbound, small | pulls via ARex (verified), embeds as `observationMedia` | `arex_client.py`, `fhir_to_ccda.py` |
| 3 outbound, large | mints a signed expiring **capability link** (HMAC, TTL = min(`capability_link_ttl_days`, manifest expiry)); `GET /attachments/{token}` pulls via ARex at click time, verifies, **streams** the bytes (never redirects), audit-logs each retrieval; retracted/expired → explanatory page (410) | `capability_links.py`, `engine.retrieve_attachment`, `app.py` |

Ports: `ContentFetcher` (plugin `("fetcher","arex")`) and `ContentPublisher`
(`("publisher","arex-server")` or `("publisher","none")`). The consumer follows
*Pulling* (discovery, RS384/ES384 assertion, one token per manifest, published-manifest
check, size + SHA-256 before anything is kept) and the safety rules (https, public
address, ARex origin only, **no redirects**, 20 objects / 10 MB / 50 MB); gaps are
named findings (shared codes with the test server). The manifest signature is **not
verified** and is always reported as `SIGNATURE_NOT_VERIFIED`. The content server
serves `/arex/.well-known/smart-configuration`, `/arex/jwks.json`,
`POST /arex/auth/token` (`private_key_jwt`; every assertion failure is the same
`401 invalid_client`), `GET /arex/List/{id}`, `GET /arex/Binary/{id}` (raw, FHIR
`Binary`, `Range`); a token (300 s) opens one manifest only; not entitled = 404, never
403; digests are checked before serving; expiry and retraction end retrieval.

Core stays zero-dependency: signing/verifying needs `cryptography` and the transport
`httpx` (extra `arex`), imported lazily with a clear error if missing.
`pip install -e ".[server,arex]"`.

### Configuration

All settings are environment variables with the prefix `ODE_ADAPTER_`.

| Setting (`Settings` field) | Env suffix | Default | Meaning |
|---|---|---|---|
| `ode_native_bearer_token` | `ODE_BEARER_TOKEN` | — | test-server shared token; never logged |
| `ode_delivery` | `ODE_DELIVERY` | `receive` | `receive` \| `hie` \| `store` |
| `ode_use_case` | `ODE_USE_CASE` | `uc03` | `uc03` \| `uc04a` \| `uc07` (for `receive`) |
| `attachment_delivery` | `ATTACHMENT_DELIVERY` | `inline` (`arex` when the backend is `ohia-test-server`) | case 1 mode |
| `attachment_embed_max_bytes` | `ATTACHMENT_EMBED_MAX_BYTES` | 524288 | embed if ≤, else link (outbound) |
| `attachment_inbound_max_bytes` | `ATTACHMENT_INBOUND_MAX_BYTES` | 524288 | inbound ceiling |
| `capability_link_ttl_days` | `CAPABILITY_LINK_TTL_DAYS` | 7 | link lifetime (capped at manifest expiry) |
| `capability_link_secret` | `CAPABILITY_LINK_SECRET` | random per process | HMAC key; set it or links die on restart |
| `bridge_public_base_url` | `BRIDGE_PUBLIC_BASE_URL` | — | base for capability links **and** ARex content URLs; https + public in `arex` mode |
| `arex_client_id` | `AREX_CLIENT_ID` | the adapter id | the bridge's ARex client id |
| `arex_private_key` | `AREX_PRIVATE_KEY` | — | PEM file path or PEM text; never logged; public half at `/arex/jwks.json` |
| `arex_kid` | `AREX_KID` | RFC 7638-style thumbprint | `kid` of the signing key |
| `arex_manifest_ttl_days` | `AREX_MANIFEST_TTL_DAYS` | 30 | `arex-expires` on published manifests |
| `arex_allow_insecure_targets` | `AREX_ALLOW_INSECURE_TARGETS` | `false` | **test only**: allow `http` + non-public addresses |
| `arex_clients_file` | `AREX_CLIENTS_FILE` | — | JSON registry of ARex clients allowed to pull (shape above) |
| `arex_data_dir` | `AREX_DATA_DIR` | `./arex-data` | where published bytes and manifests are stored |
| `arex_receiver_client_id` | `AREX_RECEIVER_CLIENT_ID` | `ohia-test-server` | which registered client receives case-1 manifests |
| `content_fetcher` / `content_publisher` | `CONTENT_FETCHER` / `CONTENT_PUBLISHER` | `arex` / `arex-server` when delivery is `arex`, else `none` | plugin selection |

### What is NOT verified

- **No live test server was available.** Everything is tested against in-process
  stand-ins written from the server's docs and Java source (`tests/arex_support.py`);
  `--live` in the demo and the live paths of the `ohia-test-server` backend are
  untested against the real thing.
- No real DNS/TLS/network: the public-address rule is tested with a stub resolver;
  DNS rebinding between the check and the connection is **not** closed.
- The manifest signature is not verified (the draft defines the signing form, FHIR Canonical JSON; the check is not built).
- The `arex-manifest` `authorization_details` type is the test server's own choice.
- PDFs and other non-image types are embedded as `observationMedia` as the spec says;
  C-CDA's observationMedia value set is images, so a strict receiver may not render them.
- Every use of a link, and every image served, is in the audit log (*The audit log*, below).

---

## Architecture

Three translation layers, in increasing order of difficulty. **Orientation: the
adapter sits on the dental edge** — the medical EHR is the 360X Referral Initiator;
the dental system (ODE Native) is the Referral Recipient / COW Fulfiller.

| Layer | Module | Job | Difficulty |
|---|---|---|---|
| 1 — Transport bridge | `xdm.py`, `hl7v2.py`, `plugins/ihe/*` | Direct/XDM/v2 ↔ FHIR REST | mechanical |
| 2 — Workflow state | `state_machine.py` | 360X transactions ↔ `Task` state machine | clean ~1:1 |
| 3 — Content transform | `ccda_to_fhir.py`, `fhir_to_ccda.py` | C-CDA ↔ FHIR (+ dental) | degraded (the hard part) |
| Ports / plugins | `ports.py`, `registry.py`, `plugins/*` | swappable FHIR backend + IHE transport | — |
| Correlation / directory | `stores.py` | episode state, addressing | stateful |
| Orchestration | `engine.py` | ties it together, both directions | — |

### Direction of travel

- **Medical places the referral:** inbound request and request to cancel; outbound accept or
  decline, appointments, interim result, outcome, cancellation confirmed.
- **Dental places the referral:** the mirror of the above.

---

## The two faces (HTTP API)

| Endpoint | Stands in for | Purpose |
|---|---|---|
| `POST /360x/inbound` | a Direct/XDM receiver | accept an XDM package (`application/zip`) or its content as a JSON envelope, drive ODE Native. **Always needs the shared token.** `/ode/*` and `/episodes*` need the same one, but only if it is set. Do not publish them |
| `POST /ode/task-event` | a FHIR Subscription callback | accept an ODE Task change, emit outbound 360X |
| `POST /ode/referral` | a dental PMS placing a referral | structured intake → FHIR Bundle → outbound `PCC-55` |
| `POST /ode/appointment-event` | a scheduling event | emit outbound `PCC-60` / `PCC-61` |
| `GET /plugins` | — | the selected and available plugins |
| `GET /episodes` | — | the record the bridge keeps of each referral |
| `GET /episodes/{id}/inbox` | a PMS/EHR inbox | the FHIR, read back from the FHIR server or the file; the delivery **receipt** and its loss notes |
| `GET /attachments/{token}` | a human click | capability link (case 3): pull via ARex now, verify, stream |
| `/arex/*` | an ARex content server | discovery, `jwks.json`, token, `List`, `Binary` (when the publisher is `arex-server`) |
| `GET /healthz` | — | liveness |

The `InboundEnvelope` is the unpacked output of a Direct message (v2 + C-CDA);
a production deployment replaces the HTTP endpoint with a Direct/HISP front end and
leaves the mapping logic unchanged.

---

## What the bridge keeps

The bridge passes clinical data on: to your FHIR server or file, and in its answer to the caller.
Your system keeps the clinical record. For each referral the bridge keeps only what it needs to
match the next message and to write one.

| Kept | Not kept |
|---|---|
| Referral, message and FHIR IDs | The message as received (only a fingerprint, to know it when it comes again) |
| The two practices, their addresses, who ordered the referral | The FHIR, the documents and the images* |
| The patient segment (`PID`) as first sent: 360X repeats it in every message | Diagnoses, medications, allergies, notes, results |
| Status, appointment, times | The loss notes: they quote medications and comments. **Keep them from the answer** |

\* With attachments by ARex, the bridge serves the images itself, from `ODE_ADAPTER_AREX_DATA_DIR`.

| Setting | Default | |
|---|---|---|
| `ODE_ADAPTER_STORE_FILE` | `./ode-data/referrals.sqlite3` | The SQLite file. Empty: in memory only, and lost at a restart |
| `ODE_ADAPTER_STORE_KEEP_DAYS` | `90` | Days to keep a record after its referral closes (completed, declined or cancelled). Choose it during setup. A new value also applies to the records already there. The bridge does not start if it is not a number, or below 0 |

- **It identifies patients.** The file is not encrypted: keep it on an encrypted disk. Only the user
  that the bridge runs as can read it; on Windows, set that on its folder.
- **To back it up, stop the bridge first.** The file is locked while the bridge runs.
- **One bridge for each file.** A second process on the same file does not start. Do not use
  `--workers`.
- An answer `500` that says "could not save its record" means that the work **was done**. Do not send
  it again before you have checked.
- Old records are deleted when the bridge starts and whenever it is used, not by a clock. A referral
  that never closes is never deleted.
- After a record is deleted, a late message about that referral is treated as one that the bridge
  does not know.
- **Your own database:** subclass `CorrelationStore` (`stores.py`), replace its storage methods,
  and pass it to `Adapter(store=...)`.

---

## The audit log

What the bridge did, one JSON object on each line, in `ODE_ADAPTER_AUDIT_FILE` (default
`./ode-data/audit.jsonl`; empty: no log).

| `action` | When |
|---|---|
| `360x-received` | A message came in, before it is read |
| `referral-asked`, `task-changed`, `appointment-changed` | Your system asked for something, before it is done |
| `fhir-handed-on` | FHIR went to the server or the file. With `result: unknown`: the call failed, and may have arrived |
| `360x-sent` | A message went out. `unknown` as above |
| `finished` | How it ended: `ok`; `refused`, and nothing left the bridge; or `failed` |
| `records-viewed`, `inbox-viewed` | Someone read the records or an inbox |
| `image-link-opened`, `image-link-used`, `image-served` | Someone asked for an image, or for the list of images, and the outcome |
| `sign-in-refused` | A wrong token: at most two entries a minute, with a `count`; the second one counts all addresses together. A hard stop loses the count of the last minute |

- Entries with the same `work` belong together. They carry the referral and message IDs, the sender
  and receiver, and the number of loss notes.
- **No clinical content and no patient name.** An error's words can quote the message, so only its
  kind and its place in the code are logged. The answer to the caller has the words.
- **`sha256` proves that a copy is the same.** Keep the messages and the FHIR yourself: the bridge
  does not. `python -m ode_adapter.audit <file>` gives the fingerprints of a file: compare the first
  with a message, the second with a Bundle or another JSON message. The answer to a referral request
  holds its Bundle; for a later message, take the Bundle from the file, or as your server received it.
- **No log, no work.** If an entry can not be written, the bridge answers `503` and does nothing. If
  that happens after the work is done, it answers `500` and says so.
- `Adapter(...)` in your own code has no log unless you pass `audit=AuditLog(path)`.
- The bridge only adds to the file and never deletes it. How long to keep it is your policy. It can be
  moved away (rotated) while the bridge runs.
- The file does not prove that nobody changed it: copy it to a system that the bridge can not write to.
- The bridge has one token, so the log does not say **which person** did something. Your own log must.

---

## Layer 2 — Workflow state mapping (clean ~1:1)

The transactions, messages and codes are in
[../spec/mapping/transactions.md](../spec/mapping/transactions.md); what they mean for the Task and
the ServiceRequest is in [../spec/mapping/360x-cow-crosswalk.md](../spec/mapping/360x-cow-crosswalk.md).

`tests/test_360x_messages.py` compares the bridge with the 16 reference messages of
`ohia-test-data`. It looks in `ODE_TEST_DATA_DIR`, or for a checkout beside this repository; without
one it is skipped on your machine, and fails in CI.

Set `ODE_ADAPTER_ORGANIZATION_NAME` and `ODE_ADAPTER_ORGANIZATION_OID` to the dental practice's own.
The default OID is in `2.999`, the range for examples.

---

## Layer 3 — Content mapping (C-CDA ↔ FHIR)

Documents map onto C-CDA on FHIR document profiles, then decompose into US Core + ODE
resources. Inbound medical content reuses the published **C-CDA ↔ US Core** section
mappings:

| C-CDA section (LOINC) | FHIR resource |
|---|---|
| Problems (11450-4) | `Condition` |
| Medications (10160-0) | `MedicationRequest` |
| Allergies (48765-2) | `AllergyIntolerance` |
| Results (30954-2) | `Observation` / `DiagnosticReport` |
| Procedures (47519-4) | `Procedure` |
| Reason for referral (42349-1) | `ServiceRequest.reasonCode` |
| Plan of treatment (18776-5) | `CarePlan` / `ServiceRequest` |

### The loss profile (the asymmetry that matters)

Inbound medical content bridges cleanly. **Outbound dental content does not** — C-CDA
has no structured slot for it, so `fhir_to_ccda.py` renders it into a flagged
narrative section and emits **loss notes** rather than dropping it:

| Dental data | ODE Native | On the 360X bridge |
|---|---|---|
| CDT procedures (`http://www.ada.org/cdt`) | `Procedure.code` | narrative only |
| Tooth numbering (Universal / FDI ISO 3950) | `bodySite` (ODE ext.) | narrative only |
| Periodontal observations | ODE perio `Observation` | narrative only |
| Radiographs / images | `DocumentReference` (ARex content entry) / `Media` | embedded or linked attachment; manifest, digest and retrieval metadata reduced to a loss note |

This asymmetry is the architectural argument for **ODE Native end-to-end**: the
dentist-to-dentist and FHIR-HIE paths avoid the loss entirely.

---

## What is implemented vs. stubbed

**Implemented (and demonstrated by `samples/demo.py`):**
- Inbound `PCC-55` → C-CDA Referral Note parse → FHIR transaction Bundle (Patient,
  Practitioner, Organization, Condition, MedicationRequest, AllergyIntolerance,
  ServiceRequest, Task=requested, Provenance) → submit to ODE Native.
- Outbound `PCC-57` Referral Outcome → C-CDA Consultation Note from Task + result
  resources, with the dental loss profile applied and loss notes surfaced.
- Episode correlation across both directions; tolerant handling of an orphan `PCC-58`.

- Attachments (ARex): inbound `observationMedia` extraction and delivery (inline or
  ARex manifest), outbound pull/embed/capability link, the bridge's ARex content server,
  the `ohia-test-server` backend with receipts (see **Attachments (ARex)** and its
  *What is NOT verified*).

- Every 360X message in both directions (`POST /ode/task-event`, `/ode/appointment-event`,
  `/ode/referral`, `/360x/inbound`): covered by `tests/test_360x_messages.py` and
  `tests/test_adapter.py`.
- FHIR backends `generic-r4`, `onyx`, `medplum`, `ohia-test-server`; `http` outbound
  transport.

**Stubbed / extension points (clearly marked in code):**
- Outbound messages are driven by the HTTP endpoints above, not by real ODE Task events (no
  FHIR Subscription).
- Direct/SMTP/MIME/XDM transport — replaced by a JSON envelope; add a HISP front end.
- C-CDA parsing is pragmatic (one resource per coded entry); implement the full
  C-CDA on FHIR mapping and validate against US Core + ODE profiles.
- Directory is a static map; back it with a real provider directory.
- The audit log is a file; no FHIR `AuditEvent` is written (Provenance is).

---

## Production hardening checklist

- Idempotency on redelivered Direct msgs (only a repeated request is recognized today).
- Full Direct/XDM receiver and sender (MDN handling, XDM ZIP, metadata).
- Complete C-CDA on FHIR transform with profile validation (HL7 validator / HAPI).
- ODE dental profiles for tooth numbering, periodontal observations, CDT procedures.
- Copy the audit log to a system that the bridge can not write to.
- Out-of-order / delayed-decline reconciliation against open and recently-closed episodes.
- Security: Direct trust anchors; SMART/OAuth2 on the FHIR face; PHI handling.

## Conformance (draft)

A conformant 360/ODE Adapter SHALL: implement the 360X Referral Initiator/Recipient
actors on its 360X face and the ODE Native Placer/Fulfiller actors on its FHIR face;
map every supported 360X transaction to the corresponding `Task` transition; transform
content via C-CDA on FHIR and the published C-CDA ↔ US Core mappings; apply ODE dental
profiles and conform to the published loss profile (recording untranslatable content as
narrative/attachment, never dropping it); maintain episode correlation and tolerate
delayed/out-of-order messages; and record `Provenance`/`AuditEvent` across the boundary.

## Pinned dependencies (confirm at pin time)

| Dependency | Target |
|---|---|
| Clinical Order Workflows (COW) | balloted version (O&O, co-sponsor) |
| C-CDA on FHIR | v2.0.0 line (for C-CDA ↔ US Core mappings) |
| US Core | 6.1 |
| IHE 360X | Rev. 1.2 (2021-04-14) + US national extension |

## Module map

```
ode_adapter/
  config.py         versions, terminology systems, LOINC codes, plugin selection
  ports.py          FhirBackend / IheCodec / IheOutboundTransport / ContentFetcher / ContentPublisher
  attachments.py    attachments through the engine (inbound case 1, outbound cases 2/3)
  arex_common.py    ARex profiles/extensions, content sniffing, URL safety guard (stdlib)
  arex_jwt.py       RS384/ES384 JWS (needs the `arex` extra, imported lazily)
  arex_client.py    ARex consumer = ContentFetcher "arex"
  arex_server.py    ARex content server = ContentPublisher "arex-server" + HTTP router
  capability_links.py  signed, expiring capability links (stdlib HMAC)
  registry.py       plugin registry (name -> class; entry points)
  xdm.py            Layer 1 transport: XDM envelope model (in/out)
  hl7v2.py          Layer 1 transport: minimal v2 parse/build
  state_machine.py  Layer 2: 360X transaction <-> Task state
  cow.py            COW helpers (businessStatus, medication list, reply resources)
  referral_fhir.py  structured referral intake -> FHIR referral Bundle
  request_to_fhir.py  Layer 3 inbound: referral request, any form -> FHIR Bundle
  ccda_to_fhir.py   Layer 3 inbound:  consultation note -> FHIR; shared C-CDA readers
  fhir_to_ccda.py   Layer 3 outbound: FHIR result -> C-CDA + loss profile
  stores.py         correlation store + directory
  engine.py         orchestration (depends only on ports)
  app.py            FastAPI: the two faces + /plugins
  plugins/
    fhir/generic_r4.py   any conformant R4 server (default)
    fhir/onyx.py         OnyxOS (server-specific loading)
    fhir/medplum.py      Medplum 5.1.x (OAuth2 backend services + strict search)
    fhir/ohia_test_server.py  OHIA test server (bearer token, receive/hie/store, receipts)
    ihe/json_envelope.py default codec + capture transport
    ihe/xdm_zip.py       XDM package (ZIP), read and written
    ihe/direct_smtp.py   Direct/SMTP send (scaffold)
    ihe/http_transport.py  POST outbound 360X to an HTTP receiver ("http")
samples/
  referral_request.xml   sample C-CDA Referral Note (oral evaluation before radiation)
  demo.py                runnable end-to-end demo (no server needed)
  demo_test_server.py    referral + images to the test server (stand-in; --live for the real one)
  inbound_pcc55.json     generated by demo; use with curl
tools/                   the stub 360X peer (see tools/README.md)
tests/                   pytest suite (needs the `server` and `arex` extras, pytest, PyJWT)
```

See [**ARCHITECTURE.md**](../ARCHITECTURE.md) (repo root) for the ports/plugins design
and the full repo structure.

## Test data

Synthetic patient data throughout. Per OHIA test-data rules, real NPIs may be paired
with synthetic patient data; never use real patient data in this reference.
