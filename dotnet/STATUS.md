# .NET implementation — status

> **Out of scope (owner decision, December 2026).** The bridge is Python only. This code stays as it was and is not
> maintained to parity. It refuses every 360X message, because what it used to build is not correct 360X: do not use it with a
> 360X partner. Where the text below says "parity", it means parity with the Python code before December 2026.

**Reference-complete core, full parity with the Python reference** (core referral loop;
not at parity for attachments in the engine or the `medplum` backend — see *Not built*
below). Faithful port of
the tested Python reference (`python/ode_adapter/`). Dependency-free: `System.Text.Json`
+ `System.Xml.Linq` only — no FHIR SDK, mirroring the Python approach (FHIR resources
are `JsonObject`s).

> Verified with .NET SDK 8.0.428 (installed under a scratch directory): `dotnet build` in `dotnet/`
> succeeds with 0 warnings / 0 errors, and `dotnet run --project tests/Ode.Adapter.Tests` reports
> **237 passed, 0 failed** (98 earlier checks + 139 new ARex / ohia-test-server checks). The demo
> runs; the Host was started and its `/plugins` and `/arex/*` routes answered (curl).

## In parity
- Ports: `IFhirBackend` (extended `UpdateTaskStatus` + `UpdateRequestStatus` +
  `FindByReferral`), `IIheCodec`, `IIheOutboundTransport` (+ envelope types).
- Inbound PCC-55 → FHIR transaction Bundle: Patient (+address/phone), referring
  provider (author) **and** rendering provider (informationRecipient) as
  Practitioner/PractitionerRole/Organization, Condition, MedicationRequest,
  AllergyIntolerance, Coverage (payers), an **ODEMedicationList** (`List`), a
  directional ServiceRequest, Task (`ode-referral-task`, businessStatus `received`),
  Provenance. PCC-58 cancellation → Task revoke.
- Reply ingestion (`InboundReply`): PCC-56 accept/decline (owner/statusReason/note/
  period), PCC-57 outcome, PCC-59 interim, PCC-60 appointment, PCC-61 no-show — with
  the COW Task/Request state change, `Task.output`, and the harness inbox cache.
- Dental-initiated PCC-55 (`HandleReferralInitiation`) via `ReferralFhir` + rich
  Referral Note C-CDA, and outbound `HandleAppointmentEvent` (PCC-60/61).
- Outbound state machine: accepted/in-progress→PCC-56(IP); rejected/failed→PCC-56(CA);
  interim→PCC-59; completed→PCC-57(doc); cancelled→PCC-58. Reply content rides the
  degraded v2 (ORC-12/15/16, NTE, SCH-11/12).
- ODE-contract conformance: directional `ServiceRequest.meta.profile`, must-support
  CDT drop for medical-side receivers, `hl7.org/fhir/us/ode` businessStatus system,
  `referral-id` token search (`FindByReferral`).
- Loss profile (CDT/tooth/perio → narrative + loss notes) in `FhirToCcda`.
- Plugins: `generic-r4`, `onyx`, `json-envelope`, `capture`, `http` (+ `xdm-zip`,
  `direct` scaffolds). Config-driven selection via `Adapter.FromConfig()`.
- Host endpoints: `/360x/inbound`, `/ode/task-event`, `/ode/referral`,
  `/ode/appointment-event`, `/episodes`, `/episodes/{id}/inbox`, `/plugins`, `/healthz`.
- Console demo, console test runner (98 checks), ASP.NET minimal-API host.

## Added: ports, ohia-test-server, ARex (this change)
- Ports `IContentFetcher` / `IContentPublisher` with `ContentEntry`, `PullResult`, `Finding`, `PulledObject`
  (bytes only when verified), `ContentObject`, `PublishResult`. Registry kinds `fetcher`, `publisher`.
- `ohia-test-server` backend: bearer token on every call (scrubbed from errors), delivery `receive|hie|store`,
  receipt id from `X-Receipt-Id` or `Link rel="receipt"`, PATCH/GET under `{base}/fhir`, `FindByReferral`
  via `identifier` (FHIR resources only; receipt via `ReceiptIdFor` + `ReadReceipt`), `FetchResults`, `ReadReceipt`, `ReceiptLossNotes`,
  dry-run with no HTTP, 401/422/502 mapped to `OdeBackendException.Kind`.
- `arex` fetcher: discovery, RS384/ES384 assertion, one token per manifest, published-manifest check,
  size + SHA-256 verification, https/public/same-origin/no-redirect (address re-checked at connect time),
  20 objects / 10 MB / 50 MB, shared finding codes, byte sniffing, `SIGNATURE_NOT_VERIFIED` always reported.
- `arex-server` publisher: `Publish`, `Retract`, expiry, and the HTTP face (`ArexServer.Handle`, mapped by
  the Host under `/arex`; `ArexHttpListenerHost` for standalone/tests).

## Not built / not verified
- Engine wiring: nothing in `Engine` yet extracts `observationMedia`, calls the publisher/fetcher, applies the
  embed-vs-link threshold, mints capability links, or records the receipt id on the `Episode`
  (the backend keeps `LastReceiptId` / `ReceiptIdFor(referralId)`). Config settings for these exist.
- No `medplum` backend (Python has `plugins/fhir/medplum.py`), and no `/attachments/{token}` Host route.
- Manifest signature verification (the draft defines none); IHE imaging/WADO-RS; DICOM `ImagingStudy`.
- Not run against the live OHIA test server or any real https/public host; the public-address and
  DNS paths were exercised only for IP literals and `.invalid`, and the https+TLS path was not exercised
  (tests use `http://127.0.0.1` with the test-only insecure flag).
- The standalone `src/Ode.Adapter.Ports/` mirror was updated but is not in the solution, so not compiled.
- `/arex` Host routes checked by hand with curl (discovery, jwks, 401s), not by a Host-level test.
- ARex client/receiver state (manifests, tokens, jti) is in memory: a restart drops it.

## Not yet wired (same as Python)
- Real XDM/Direct transport (`xdm-zip` / `direct` throw NotImplemented).
- HTTP/onyx-upsert and live `FindByReferral` paths are written but exercised only
  against a live HAPI / OnyxOS server (dry-run uses the per-episode inbox cache).

## Notes
- The standalone `src/Ode.Adapter.Ports/` project is not in the solution (dead code);
  the active `IFhirBackend` lives in `src/Ode.Adapter/Ports/Ports.cs`.
