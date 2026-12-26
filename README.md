# ODE Reference Implementations

Reference implementations of the **360/ODE Adapter** — a pluggable edge server that
bridges **IHE 360X** (closed-loop referral over Direct/XDM/HL7v2/C-CDA) and **ODE
Native** (FHIR R4 / Clinical Order Workflows, with oral-health profiles).

This repository accompanies the HL7 FHIR **Oral Health Data Exchange (ODE)** IG. The
IG is the normative specification; this repo is the proof it works, runnable in a
container. *(Add the published IG URL here once available.)*

## Layout

| Path | What |
|---|---|
| `spec/` | **the language-neutral contract** — ports, mappings, conformance, use cases (source of truth) |
| `python/` | **the bridge** |
| `java/` | out of scope since December 2026, kept as it was (`java/STATUS.md`) |
| `dotnet/` | out of scope since December 2026, kept as it was; still sends the older messages (`dotnet/STATUS.md`) |
| `node/` | dual-persona browser demo UI that drives the bridge's HTTP API |
| `docker/` | `docker compose up` — FHIR server + adapter + demo UI (Connectathon-in-a-box) |
| `docs/` | FHIR server comparison and a HAPI/Firely run guide |
| `wiki/` | navigation / front door for implementers |
| `ARCHITECTURE.md` | ports and adapters, layers, repository structure |
| `PROGRAM-PLAN.md` | the roadmap and the 3-week sprint plan |

## Quick start

```bash
# Python reference, zero dependencies:
python python/samples/demo.py

# Everything in containers (FHIR server + adapter + demo UI):
export ODE_ADAPTER_INBOUND_TOKEN=$(openssl rand -hex 32)
export ODE_ADAPTER_STORE_KEEP_DAYS=90   # days to keep the record of a closed referral: your choice
docker compose -f docker/docker-compose.yml up --build
```

To run the interactive browser demo (bridge + UI), see
[`node/README.md`](node/README.md) — it has copy-paste run steps, including a
Windows/PowerShell variant.

## Principle

One contract, three languages. Every implementation satisfies `spec/`; if behavior
differs, `spec/` is right and the code is wrong. See `CONTRIBUTING.md`.

## License

Apache License 2.0. See [`LICENSE`](LICENSE).
