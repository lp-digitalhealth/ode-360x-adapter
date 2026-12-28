# The 360X bridge

The **360/ODE Adapter**: a pluggable edge server that
bridges **IHE 360X** (closed-loop referral over Direct/XDM/HL7v2/C-CDA) and **ODE
Native** (FHIR R4 / Clinical Order Workflows, with oral-health profiles).

This repository accompanies the HL7 FHIR **Oral Health Data Exchange (ODE)** IG. The
IG is the specification; this repository shows it at work. *(Add the published IG URL here once available.)*

## Where to start

| You want to | Read |
|---|---|
| Install the bridge, send it a referral, or read what comes out | [**docs/ONBOARDING.md**](docs/ONBOARDING.md) |
| Download it, or see what is new | [Releases](https://github.com/lp-digitalhealth/ode-360x-adapter/releases), [CHANGELOG.md](CHANGELOG.md) |
| Show a team how to install it | [docs/INSTALL_PRESENTATION.md](docs/INSTALL_PRESENTATION.md) |
| Know how it is built and why, or change it | [**ARCHITECTURE.md**](ARCHITECTURE.md) |
| Look up every setting and address | [`python/README.md`](python/README.md) |
| See what each message and field becomes | [`spec/mapping/`](spec/mapping) |

## Layout

| Path | What |
|---|---|
| `spec/` | **what the bridge does with each message and field**: ports, mappings, conformance, use cases |
| `python/` | **the bridge** |
| `java/` | out of scope since December 2026, kept as it was; refuses every 360X message (`java/STATUS.md`) |
| `dotnet/` | out of scope since December 2026, kept as it was; refuses every 360X message (`dotnet/STATUS.md`) |
| `node/` | dual-persona browser demo UI that drives the bridge's HTTP API |
| `docker/` | `docker compose up` — FHIR server + adapter + demo UI (Connectathon-in-a-box) |
| `docs/` | the usage guide, a FHIR server comparison and a HAPI/Firely run guide |
| `wiki/` | navigation / front door for implementers |
| `ARCHITECTURE.md` | parts, messages, data, installation, security, decisions |
| `PROGRAM-PLAN.md` | the roadmap and the 3-week sprint plan |

## Quick start

```bash
# A demonstration, nothing to install:
python python/samples/demo.py

# Everything in containers (FHIR server + adapter + demo UI):
export ODE_ADAPTER_INBOUND_TOKEN=$(openssl rand -hex 32)
export ODE_ADAPTER_STORE_KEEP_DAYS=90   # days to keep the record of a closed referral: your choice
docker compose -f docker/docker-compose.yml up --build
```

To run the interactive browser demo (bridge + UI), see
[`node/README.md`](node/README.md) — it has copy-paste run steps, including a
Windows/PowerShell variant.

The containers above use HAPI, a real FHIR server: the referral, its later status changes and
the inbox are all on it.

## One bridge, in Python

Only `python/` is maintained and tested against `spec/` (owner decision, December 2026).
`dotnet/` and `java/` do not follow `spec/`: they are kept as they were, and refuse every
360X message. If `python/` and `spec/` differ, `spec/` is right and the code is wrong. See
`CONTRIBUTING.md`.

## License

Apache License 2.0. See [`LICENSE`](LICENSE).
