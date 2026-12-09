# Ode.Adapter (.NET)

A faithful C# port of the Python reference 360X⟷ODE adapter. Same ports-and-adapters
design, same mapping behavior, dependency-free (`System.Text.Json` + `System.Xml.Linq`).

## Layout
```
Ode.Adapter.sln
src/Ode.Adapter/            class library (ports, core, plugins)
  Ports/                    IFhirBackend, IIheCodec, IIheOutboundTransport, envelopes,
                            IContentFetcher, IContentPublisher (+ ContentEntry, PullResult, Finding, PulledObject, ...)
  Config, Registry, Hl7v2, StateMachine, Stores, JsonX
  Cow, ReferralFhir         COW helpers + rich referral bundle builder
  CcdaToFhir, FhirToCcda, Engine
  Plugins/Fhir/             generic-r4, onyx, ohia-test-server
  Plugins/Arex/             arex (content fetcher), arex-server (content publisher + HTTP face), JOSE/sniff/address helpers
  Plugins/Ihe/              json-envelope, capture, http, xdm-zip*, direct*  (*scaffold)
src/Ode.Adapter.Host/       ASP.NET minimal API (mirrors app.py)
samples/Ode.Adapter.Demo/   console demo (mirrors demo.py)
tests/Ode.Adapter.Tests/    dependency-free console test runner (229 checks; ArexTests.cs holds the ARex + ohia-test-server ones)
```

## Build, run, test (requires .NET 8 SDK)
```bash
cd dotnet
dotnet build                                   # compile everything

dotnet run --project samples/Ode.Adapter.Demo  # inbound PCC-55 + outbound PCC-57 (dry-run)
dotnet run --project tests/Ode.Adapter.Tests   # PASS/FAIL; exits non-zero on failure
dotnet run --project src/Ode.Adapter.Host      # http://localhost:5000
```

Host endpoints: `POST /360x/inbound`, `POST /ode/task-event`, `POST /ode/referral`
(dental-initiated PCC-55), `POST /ode/appointment-event` (PCC-60/61), `GET /plugins`,
`GET /episodes`, `GET /episodes/{referralId}/inbox`, `GET /healthz`. Runs in dry-run by
default (no FHIR server needed); set `ODE_ADAPTER_DRY_RUN=false` and
`ODE_ADAPTER_ODE_BASE_URL` to drive a real server, and `ODE_ADAPTER_FHIR_BACKEND=onyx`
to select the OnyxOS backend.

See `STATUS.md` for parity details and what is intentionally not yet wired.

## ohia-test-server backend and ARex

Select the backend with `ODE_ADAPTER_FHIR_BACKEND=ohia-test-server` (contract: `spec/contract/ohia-test-server.md`).

| Env | Meaning |
|---|---|
| `ODE_ADAPTER_ODE_BASE_URL` | server root, e.g. `https://<server-host>` (a trailing `/fhir` is stripped) |
| `ODE_ADAPTER_ODE_BEARER_TOKEN` | `<your-token>`; sent as `Authorization: Bearer ...`, never logged or echoed |
| `ODE_ADAPTER_ODE_DELIVERY` | `receive` (default) / `hie` / `store` |
| `ODE_ADAPTER_ODE_USE_CASE` | `uc03` (default) / `uc04a` / `uc07` |
| `ODE_ADAPTER_DRY_RUN` | `true` (default): no HTTP at all |

ARex (see `spec/mapping/attachments.md`): `ODE_ADAPTER_ATTACHMENT_DELIVERY`, `ODE_ADAPTER_BRIDGE_PUBLIC_BASE_URL`
(`https://<bridge-host>`), `ODE_ADAPTER_AREX_CLIENT_ID`, `ODE_ADAPTER_AREX_PRIVATE_KEY` (PEM, RSA >= 2048 or EC P-384),
`ODE_ADAPTER_AREX_CLIENTS_FILE` (JSON registry of receivers: `[{"clientId","organizations":[...],"jwks":{"keys":[...]}}]`),
`ODE_ADAPTER_AREX_MANIFEST_TTL_DAYS` (30), `ODE_ADAPTER_AREX_ALLOW_INSECURE_TARGETS` (**test only**).
The Host serves the content server under `/arex` when the public base URL and the private key are set.
Registry names: fetcher `arex`; publisher `arex-server`, `none`.
