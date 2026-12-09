# Changelog

## Unreleased — ARex attachments and the `ohia-test-server` backend (#2)
- **Spec:** `spec/mapping/attachments.md` now moves attachments by ARex (draft v0.2.0)
  instead of a CDex `$submit-attachment` push; the bridge is both an ARex content
  consumer and a content server. New `spec/contract/ohia-test-server.md`; new
  `ContentFetcher` and `ContentPublisher` ports; conformance checklist and loss profile
  updated (billing rail, coverage, linkage and claims do not travel in 360X).
- **Python:** `ohia-test-server` backend, ARex client and content server, inbound media
  extraction, capability links, outbound embed-or-link. 216 tests pass.
- **Java:** ports, `generic-r4` and `ohia-test-server` backends, ARex fetcher and
  publisher. 52 tests pass. The engine is still not built.
- **.NET:** the same pieces. 237 checks pass. Engine attachment handling is not built.
- Nothing was run against the live test server; see each language's `STATUS.md`.

## 0.2.0 — stub peer, attachments contract, docs, tests
- **Two-way stub 360X peer** (`python/tools/`): receiver core (`stub_360x_core.py`)
  + sender (`stub_360x_sender.py`) + thin FastAPI server (`stub_360x_server.py`).
  Drives the adapter from the medical side (PCC-55/58) and receives its outbound
  messages (PCC-56/57/58/59). CLI included.
- **`http` outbound transport** plugin so the adapter can POST outbound 360X to a
  receiver (the stub or a real endpoint).
- **Attachments contract** (`spec/mapping/attachments.md`): supporting images via
  embed vs. bridge-hosted capability link; the three physician/dentist cases;
  DocumentReference (provider-to-provider), DICOM/WADO-RS, security model.
- **Tests** (`python/tests/`): 45 passing — adapter recheck (26), stub receiver (10),
  stub sender (9), driven by real adapter output.
- **Docs** (`docs/`): free FHIR server comparison (`fhir-servers.md`) and a
  beginner-friendly HAPI/Firely run guide (`running-a-fhir-server.md`).

## 0.1.0 — initial drop
- Monorepo layout: `spec/` (contract), `python/` (reference), `java/` + `dotnet/`
  (skeletons), `docker/`, `wiki/`, `PROGRAM-PLAN.md`.
- `spec/` contract: ports, 360X↔Task + C-CDA↔FHIR mappings, loss profile,
  conformance checklist, UC01 + UC03 use-case specs.
- Python reference: ports-and-adapters core; PCC-55 inbound + PCC-57 outbound
  working end-to-end; plugins generic-r4/onyx and json-envelope/capture.
- Containers (HAPI + Python adapter), CI scaffold, CONTRIBUTING.
