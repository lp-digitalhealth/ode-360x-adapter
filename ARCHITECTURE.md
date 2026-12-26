# Architecture & Repository Structure

This is a **plug-and-play** edge server. The C-CDA↔FHIR mapping core never depends
on a specific FHIR server or a specific 360X transport — it depends on
**ports** (interfaces: three for the FHIR server and the 360X edge, plus two ARex
content ports for attachments), and concrete **plugins** are selected at runtime. Swapping
HAPI for OnyxOS, or a JSON test envelope for real Direct/XDM, is a config change,
not a code change.

The adapter is **symmetric / bidirectional**: it bridges a 360X edge (medical EHR,
HL7 v2 + C-CDA) and an ODE Native edge (dental PMS, FHIR R4). It handles both
directions of travel and both roles — receiving a referral and *initiating* one —
and it ingests the peer's reply transactions back onto the COW `Task` state.

> **Python only (owner decision, December 2026).** `dotnet/` and `java/` are out of scope: kept as they were and not
> in step. Both refuse every 360X message.

> **This is a software repository, not a FHIR IG.** It holds several *independent*
> implementations of the same design — Python, .NET (C#), and Java scaffolds — each
> self-contained in its own tree and buildable on its own. They are held together not
> by shared code but by the shared contract in `spec/`. This document describes the
> architecture they all follow, using the Python reference for concrete file names.
> The repo is *separate* from the FHIR Implementation Guide repositories, which are authored
> in FSH/SUSHI and published through the HL7 IG Publisher / packages.fhir.org. The
> adapter *consumes* the IG's profiles (see the ODE contract in `spec/`); it is not
> balloted with them.

---

## Ports and adapters

```mermaid
flowchart LR
    subgraph CORE["Mapping core (no external deps)"]
        ENG["engine.py"]
        L2["state_machine.py"]
        L3["ccda_to_fhir / fhir_to_ccda"]
        COW["cow.py + referral_fhir.py"]
        ENG --- L2 --- L3 --- COW
    end

    subgraph PORTS["Ports (ode_adapter/ports.py)"]
        P1["FhirBackend"]
        P2["IheCodec"]
        P3["IheOutboundTransport"]
        P4["ContentFetcher / ContentPublisher"]
    end

    subgraph FHIRP["FHIR plugins"]
        G["generic-r4 (HAPI/any R4)"]
        O["onyx (OnyxOS)"]
        M["medplum"]
        T["ohia-test-server"]
    end
    subgraph IHEP["IHE plugins"]
        J["json-envelope (default)"]
        X["xdm-zip"]
        D["direct (scaffold)"]
        C["capture (default outbound)"]
        H["http"]
    end
    subgraph AREXP["ARex plugins"]
        AF["arex (fetcher)"]
        AP["arex-server / none (publisher)"]
    end

    ENG --> P1 --> FHIRP
    ENG --> P2 --> IHEP
    ENG --> P3 --> IHEP
    ENG --> P4 --> AREXP
```

The engine imports `FhirBackend`, `IheCodec`, `IheOutboundTransport` (and the
`ContentFetcher` / `ContentPublisher` content ports) — never a concrete class. Plugins register themselves with the registry and are chosen by
name from config.

### The ports (`ode_adapter/ports.py`)

| Port | Responsibility | Built-in plugins |
|---|---|---|
| `FhirBackend` | drive an ODE Native FHIR R4 server: `submit_referral_bundle`, `update_task_status` (status + businessStatus + owner/statusReason/note/period + output), `update_request_status`, `get_task`, `find_by_referral` | `generic-r4`, `onyx`, `medplum`, `ohia-test-server` |
| `IheCodec` | package ↔ envelope (XDM/XDR/JSON) | `json-envelope`, `xdm-zip` (Python: working; .NET: scaffold) |
| `IheOutboundTransport` | send an outbound 360X message | `capture`, `direct`, `http` |
| `ContentFetcher` | pull attachment content (ARex consumer): `pull` | `arex` |
| `ContentPublisher` | publish attachment content (ARex content server): `publish`, `retract` | `arex-server`, `none` |

### Selecting plugins

By environment variable (or `ode_adapter/config.py`):

```bash
export ODE_ADAPTER_FHIR_BACKEND=onyx          # generic-r4 | onyx | medplum | ohia-test-server | <yours>
export ODE_ADAPTER_IHE_CODEC=xdm-zip          # json-envelope | xdm-zip | <yours>
export ODE_ADAPTER_IHE_TRANSPORT=direct       # capture | direct | http | <yours>
export ODE_ADAPTER_ODE_BASE_URL=https://ode-native.example.org/fhir
export ODE_ADAPTER_DRY_RUN=false
```

`GET /plugins` reports the selected and available plugins at runtime.

### Adding a plugin

Implement a port and register it — no core changes:

```python
from ode_adapter.ports import FhirBackend
from ode_adapter.registry import register

@register("fhir", "my-ehr")
class MyEhrBackend(FhirBackend):
    def submit_referral_bundle(self, bundle): ...
    def update_task_status(self, task_id, status, *, reason=None,
                           business_status=None, outputs=None, owner=None,
                           status_reason=None, note=None, period_end=None): ...
    def update_request_status(self, request_id, status, *, reason=None): ...
    def get_task(self, task_id): ...
    def find_by_referral(self, referral_id): ...   # optional; default []
```

In-repo plugins are imported by `ode_adapter/plugins/__init__.py`. **Third-party**
plugins ship in their own package and register via a Python entry point group
`ode_adapter.plugins` (the registry loads it lazily); no fork required.

---

## Layers

Layer 1 (transport/envelope), Layer 2 (workflow state), Layer 3 (semantic mapping).

- **`hl7v2.py`**: reads and builds the 360X messages (`OMG^O19`, `OSU^O51`, `SIU`). `EVENTS` says
  which message means what; see `spec/mapping/transactions.md`.
- **`xdm.py`**: inbound/outbound envelope models.
- **`state_machine.py`**: what each message means for the `Task` and the `ServiceRequest`
  (`REPLIES`), and which message a `Task` change sends (`task_event`).
- **`ccda_to_fhir.py`** — inbound C-CDA → FHIR transaction Bundle. Referral Note →
  Patient, referring **and** rendering providers, Condition, MedicationRequest,
  AllergyIntolerance, Coverage, an **ODEMedicationList** (`List`), a directional
  ServiceRequest, and a Task. Consultation Note (reply) → ClinicalImpression /
  CarePlan / Procedure / Observation / DocumentReference.
- **`fhir_to_ccda.py`** — outbound FHIR → C-CDA. **The loss profile lives here**:
  CDT / tooth numbering / periodontal findings have no structured C-CDA home, so
  they are rendered as flagged narrative (and reported as `loss_notes`). Builds both
  the Consultation Note (outcome/interim) and the rich Referral Note.
- **`cow.py`** — the scoped Clinical Order Workflows helpers: `businessStatus`
  concepts, `Task.output` wrapping, dental profiles, the `ODEMedicationList`, and the
  non-document reply resources (Appointment, Communication, interim and
  outcome Observations, the cancellation Task).
- **`referral_fhir.py`** — a structured referral intake → a rich FHIR transaction
  Bundle (Patient, Coverage, referring/rendering providers, Conditions, medications,
  directional ServiceRequest, Task, Provenance) — enough to diagnose, treat, and bill.

## Data flows (the two faces, both directions)

```mermaid
flowchart TB
    subgraph IN["Inbound  (peer 360X -> adapter)"]
      A1["PCC-55 Referral Request"] --> A2["ccda_to_fhir -> Bundle -> submit"]
      A3["PCC-58 request to cancel"] --> A4["cancellation Task (requested)"]
      A5["answers"] --> A6["REPLIES -> COW Task/Request + inbox"]
    end
    subgraph OUT["Outbound  (adapter -> peer 360X)"]
      B1["ODE Task change"] --> B2["task_event -> v2 (+C-CDA) -> send"]
      B3["Dental-initiated referral"] --> B4["referral_fhir + fhir_to_ccda -> PCC-55"]
      B5["Scheduling event"] --> B6["build_appointment -> PCC-60/61"]
    end
```

The engine methods: `handle_inbound` (request, request to cancel, or answer),
`handle_task_event` (outbound reply from an ODE Task change), `handle_referral_initiation`
(dental-initiated PCC-55), and `handle_appointment_event` (PCC-60/61). Reply
ingestion caches the FHIR it wrote on the episode so a harness "inbox"
(`GET /episodes/{referral_id}/inbox`) can show what a PMS/EHR would read.

## ODE Native contract conformance

Outbound FHIR conforms to the ODE Native contract (`spec/api/ode-openapi.yaml`,
`spec/mapping/360x-cow-crosswalk.md`):

- **Directional `ServiceRequest.meta.profile`** — `ode-medical-to-dental-referral`,
  `ode-dental-to-dental-referral`, or `ode-dental-to-medical-referral`, keyed by the
  referral `direction`.
- **Must-support coding** — medical-side receivers (medical→dental, dental→medical)
  do not carry CDT: CDT codings are dropped (text preserved); CPT/HCPCS for
  services. ICD-10 for diagnoses is must-support only for medical→dental: a dentist's diagnosis is text. Dental→dental keeps CDT.
- **`ODEMedicationList`** — a base-FHIR `List` (status `current`, mode `snapshot`,
  LOINC `10160-0`) aggregating the current-medication `MedicationRequest`s that the bridge writes, referenced
  from `ServiceRequest.supportingInfo`. Another sender's list may also hold a `MedicationStatement`.
- **`ODEReferralTask`** — the Task profile, with `businessStatus` drawn from
  `http://hl7.org/fhir/us/ode/CodeSystem/ode-referral-sub-status` (`received`, `accepted`,
  `declined`, `interim-results`, `outcome-final`, `appointment-booked`, …).
- **`referral-id`** — the loop key (`urn:ohia:referral-id`), used as the token search
  parameter for `find_by_referral` (with an `identifier` fallback).

---

## Repository structure

A polyglot monorepo of independent implementations that share only the `spec/`
contract. The **Python** package is the tested reference; **`dotnet/`** is a
dependency-free C# implementation at parity for the core referral loop (it has no
`medplum` backend and its engine does not handle attachments — see `dotnet/STATUS.md`);
**`java/`** holds the ports, the `generic-r4` and `ohia-test-server` backends and the
ARex fetcher/publisher, with no mapping engine (see `java/STATUS.md`); **`node/`** hosts
the dual-persona demo UI. Each language tree builds and
runs on its own.

```
ode-360x-adapter/
├── README.md                  overview, layout, quick start
├── ARCHITECTURE.md            this file (ports/adapters + repo structure)
├── CHANGELOG.md  CONTRIBUTING.md  CHANGE_MANAGEMENT.md  PROGRAM-PLAN.md
├── STRUCTURE.txt  LICENSE
├── docker/                    container assets for the test harness
├── docs/                      fhir-servers.md, running-a-fhir-server.md
├── spec/                      the normative ODE contract (source of truth)
│   ├── api/                   ode-openapi.yaml (vendored ODE Native contract)
│   ├── contract/              ports.md, ohia-test-server.md, conformance-checklist.md
│   ├── mapping/               360x-cow-crosswalk.md (360X <-> COW/FHIR), transactions.md,
│   │                          content.md, loss-profile.md, attachments.md
│   └── use-cases/             Connectathon scenarios
│
├── python/                    ★ the tested reference implementation
│   ├── ode_adapter/
│   │   ├── config.py          settings + plugin selection + systems/profiles
│   │   ├── ports.py           ★ FhirBackend / IheCodec / IheOutboundTransport /
│   │   │                        ContentFetcher / ContentPublisher
│   │   ├── registry.py        ★ plugin registry (name -> class, entry points)
│   │   ├── engine.py          orchestration; depends only on ports
│   │   ├── state_machine.py   Layer 2: what each message means, both ways
│   │   ├── ccda_to_fhir.py    Layer 3 inbound:  C-CDA -> FHIR Bundle
│   │   ├── fhir_to_ccda.py    Layer 3 outbound: FHIR -> C-CDA + loss profile
│   │   ├── cow.py             COW helpers (businessStatus, med list, reply resources)
│   │   ├── referral_fhir.py   structured intake -> rich FHIR referral Bundle
│   │   ├── hl7v2.py           Layer 1: minimal v2 parse/build (+ reply fields)
│   │   ├── xdm.py             Layer 1: envelope models (in/out)
│   │   ├── stores.py          the record of each referral (memory or SQLite) + directory
│   │   ├── audit.py           the audit log
│   │   ├── attachments.py     attachments through the engine (inbound + outbound)
│   │   ├── capability_links.py  signed, expiring capability links
│   │   ├── arex_common.py  arex_jwt.py  arex_client.py  arex_server.py   ARex consumer + content server
│   │   ├── app.py             FastAPI: the two faces + /plugins + /episodes/*/inbox
│   │   │                        + /attachments/{token} + /arex/*
│   │   └── plugins/           ★ swappable implementations
│   │       ├── fhir/          generic_r4 (default), onyx, medplum, ohia_test_server
│   │       └── ihe/           json_envelope + capture, xdm_zip, direct_smtp*, http*
│   ├── samples/               referral_request.xml, demo.py, demo_test_server.py,
│   │                          inbound_pcc55.json
│   ├── tools/                 the stub 360X peer (core, sender, FastAPI server)
│   └── tests/                 test_adapter.py, test_stub_*.py (also self-contained
│                              runners), test_medplum.py, test_ohia_test_server.py,
│                              test_arex_*.py, test_attachments_*.py, ... (pytest)
│
├── dotnet/                    independent C# implementation (parity detail: dotnet/STATUS.md)
│   ├── src/Ode.Adapter/ ...   Config, Cow, ReferralFhir, CcdaToFhir, FhirToCcda,
│   │                          Engine, StateMachine, Stores, Hl7v2, Plugins/{Fhir,Ihe,Arex}
│   ├── src/Ode.Adapter.Host/  ASP.NET minimal API
│   └── samples/  tests/       console demo, console test runner
├── node/                      dual-persona demo UI (stdlib http, zero deps)
│   ├── server.js  lib/payloads.js  public/app.js
├── java/                      ports, plugins (generic-r4, ohia-test-server), arex; no engine
│                              (java/STATUS.md)
└── wiki/                      Home.md (navigation)
```

★ = the seams that make it plug and play.  (* = scaffold)

### Layering rule

Dependencies point inward: `plugins → ports → core`. The core (`engine`,
`state_machine`, `ccda_to_fhir`, `fhir_to_ccda`, `cow`, `referral_fhir`) must never
import a plugin or a concrete server/transport. Keep that rule and the adapter stays
portable — which is why each independent implementation can follow the same
module-for-module shape while sharing no code.
