# ODE Reference Implementations — Wiki

The front door for implementers and contributors.

## Navigation
- **Start here**: what this is, and how it relates to the FHIR IG → `Overview` (page not written yet)
- **Architecture**: ports & adapters, the three layers → `/spec/` and `/ARCHITECTURE.md`
- **The contract** (all languages): `/spec/contract/`, `/spec/mapping/`
- **Run it**: `Quick-Start` (page not written yet) → `docker/docker-compose.yml`
- **Use cases**: `/spec/use-cases/` (UC01 head & neck cancer, UC03 pediatric)
- **By language**: `python/` (reference) · `java/` · `dotnet/` · `node/` (demo UI)
- **Contribute**: `/CONTRIBUTING.md`, conformance checklist, good-first-issues
- **The IG**: link to the published HL7 FHIR IG (ODE) ← add URL when published

## Status at a glance

**Python only (owner decision, December 2026).** Java and .NET are out of scope; their columns say what was there.

| Capability | Python | Java | .NET |
|---|---|---|---|
| Ports/contract | ✅ | ✅ (interfaces) | ✅ (interfaces) |
| PCC-55 inbound | ✅ | ☐ | code + checks present (`dotnet/STATUS.md`) |
| PCC-57 outbound | ✅ | ☐ | code + checks present (`dotnet/STATUS.md`) |
| PCC-56/58/59/60/61 | ✅ via the HTTP faces (not Subscription-driven; PCC-58 inbound sets only the Task) | ☐ | code + checks present (`dotnet/STATUS.md`) |
| Real XDM / Direct | ✅ XDM, ⏳ Direct (scaffold) | ☐ | ☐ (scaffolds) |
| `ohia-test-server` backend, ARex fetcher/publisher | ✅ (not run against the live server) | ✅ (not run against the live server) | code + checks present, engine attachment handling not built (`dotnet/STATUS.md`) |
| `medplum` backend | ✅ | ☐ | ☐ |
| Container | ✅ | ☐ | ☐ |

The Java column has no mapping engine (`java/STATUS.md`). Detail per language:
`python/README.md` + `python/TODO.md`, `java/STATUS.md`, `dotnet/STATUS.md`.

> This file can be pushed to the GitHub Wiki or rendered via GitHub Pages.
