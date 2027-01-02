# Symmetric 360X Edge Server — Mirror Reply Simulators (Node harness UI)

A browser harness that exercises **every 360X ⟷ COW transaction through the live
bridge**, in **both directions**, via two mirror personas over one shared payload
library ([`lib/payloads.js`](lib/payloads.js)):

- **Dental PMS** — the PMS (FHIR) **initiates** a referral; you **simulate the 360X
  replies** the medical peer sends. Replies flow through the bridge, are written to
  FHIR, and the PMS reads them back in its **Inbox**.
- **Medical EHR** — the EHR (360X) **initiates**; you **simulate the dental FHIR
  replies**; the bridge emits the **360X the EHR would ingest**.

Switch personas with the toggle. Every built/converted payload is **exportable** as
files (HL7 v2, C-CDA, 360X envelope, FHIR body, or a combined manifest) for offline
testing with real medical systems.

> **Zero dependencies.** Pure Node standard library — no `npm install`. The Node
> layer never re-implements mapping logic; it only builds each transaction's wire
> payload and forwards it to the bridge's HTTP API.

See the normative mapping in
[`spec/mapping/360x-cow-crosswalk.md`](../spec/mapping/360x-cow-crosswalk.md).

## Architecture

```
browser (persona toggle · initiate · reply simulators · inbox · export)
      |  fetch /api/*
      v
node/server.js                 <- static UI + thin proxy + export (lib/payloads.js)
      |  builds 360X envelope / FHIR body
      v
Python bridge HTTP API         <- the real implementation
   POST /ode/referral             (dental initiate:  FHIR -> 360X PCC-55)
   POST /360x/inbound             (inbound: 360X -> FHIR; incl. reply ingestion)
   POST /ode/task-event           (outbound: FHIR -> 360X status/outcome)
   POST /ode/appointment-event    (outbound: FHIR -> 360X SIU PCC-60/61)
   GET  /episodes/:id/inbox       (the FHIR the PMS/EHR reads back)
   GET  /episodes /plugins /healthz
```

## Run it

**Option A — everything in Docker (live FHIR loop):**

```bash
export ODE_ADAPTER_INBOUND_TOKEN=$(openssl rand -hex 32)
export ODE_ADAPTER_STORE_KEEP_DAYS=90   # days to keep the record of a closed referral: your choice
docker compose -f docker/docker-compose.yml up --build
# UI:   http://localhost:4000     bridge: :8000     HAPI FHIR: :8080/fhir
```

This runs the bridge with `DRY_RUN=false`, so conversions are **written to HAPI**, later status
changes too, and the Inbox reads them back.

**Option B — run the pieces directly (files, no FHIR server needed):**

```bash
# 1) bridge
cd python && pip install -e ".[server,fhir]" && ODE_ADAPTER_FHIR_BACKEND=file uvicorn ode_adapter.app:app --port 8000
# 2) UI (another terminal)
cd node && npm start        # or: node server.js
```

**Windows (PowerShell)** — run each command on its own line (PowerShell has no `&&`
chaining) and invoke uvicorn as a module (the `uvicorn` script is often not on
`PATH`):

```powershell
# 1) bridge  (first run only: pip install -e ".[server,fhir]")
cd python
$env:ODE_ADAPTER_FHIR_BACKEND = "file"
python -m uvicorn ode_adapter.app:app --port 8000

# 2) UI  (another terminal)
cd node
node server.js
```

Open <http://localhost:4000>. The Inbox reads the files the bridge wrote (in
`python/ode-out`). To read from a FHIR server, use `ODE_ADAPTER_FHIR_BACKEND=generic-r4` with
`ODE_ADAPTER_DRY_RUN=false`, and point `ODE_ADAPTER_ODE_BASE_URL` at it.

## Configuration

| Env var | Default | Purpose |
|---|---|---|
| `PORT` | `4000` | port for this UI server |
| `ADAPTER_URL` | `http://127.0.0.1:8000` | base URL of the running bridge |

## Transactions (both personas)

| 360X | HL7 v2 | Dental persona (PMS initiates) | Medical persona (EHR initiates) |
|---|---|---|---|
| PCC-55 request | `OMG^O19` | **Initiate** → bridge emits PCC-55 | **Initiate** → bridge writes FHIR Task |
| PCC-55 accept | `OSU^O51` (OK/IP) | simulate reply → Task accepted | simulate dental accept → emit OSU |
| PCC-55 decline (PCC-56 after an accept) | `OSU^O51` (UA/CA) | simulate reply → Task rejected (failed after an accept), Request stays active | simulate dental decline → emit OSU |
| PCC-59 interim | `OSU^O51` (SC/A) + doc | simulate reply → interim `Task.output` | simulate dental interim → emit note |
| PCC-57 outcome | `OSU^O51` (SC/CM) + doc | simulate reply → Task+Request completed | simulate dental outcome → emit note (**loss profile**) |
| PCC-58 request to cancel | `OSU^O51` (CA/CA) | ask → bridge emits OSU | ask → bridge writes a cancellation Task |
| PCC-60 appointment | `SIU^S12` | simulate reply → `Appointment` (booked) | simulate dental booking → emit SIU |
| PCC-61 no-show | `SIU^S26` | simulate reply → `Communication` | simulate dental no-show (book first) → emit SIU |

Each reply carries the COW `businessStatus` from the crosswalk
(`referral-sent` → `accepted`/`declined` → `interim-results` → `outcome-final`,
plus `appointment-booked`/`appointment-noshow`).

## Export

Use the **Export payload** chips on any run, or hit the endpoint directly:

```
GET /api/export?persona=dental&action=pcc57-outcome&referralId=REF-1001&part=all
#   part = all | envelope | hl7 | cda | fhir
```

Returns a downloadable file so you can inspect or replay the payload offline.

## Notes

- The clinicians are fictional. Their names and NPIs are from `ohia-test-data` (`2026-CMS-Connectathon/npi`).
- The build checks the FHIR of the dentist's example referral with HL7's validator
  (`python/tools/validate_output.py`). It reads the example from `lib/payloads.js`.
- The sample Referral Note C-CDA is read from
  `../python/samples/referral_request.xml` so the harness and the Python reference
  never drift.
- Both personas share `lib/payloads.js`, so **what you export is exactly what gets
  pushed live** through the bridge.
