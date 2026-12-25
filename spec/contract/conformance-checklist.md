# Conformance checklist (all languages)

A feature is "done" in a language only when every box for it is checked. This is the
shared definition of done; CI runs the same conformance fixtures against each impl.

## Per-transaction (repeat for PCC-55…61)
- [ ] Parses/builds the v2 message per `mapping/transactions.md`
- [ ] Performs the correct Task state transition
- [ ] Inbound: produces a FHIR Bundle that validates against US Core + ODE profiles
- [ ] Outbound: produces a C-CDA that validates (schema + Schematron)
- [ ] Applies the loss profile where dental content is present
- [ ] Records episode correlation; tolerant of late/out-of-order delivery
- [ ] Keeps the record of a referral over a restart, without clinical content, and deletes it a set time after the referral closes (`ports.md`, *What the bridge keeps*)
- [ ] Keeps an audit log without clinical content; does no work that it can not log (`ports.md`, *The audit log*)
- [ ] Emits Provenance (and AuditEvent) across the boundary
- [ ] Passes the shared scenario fixture(s) for the transaction

## Per-port
- [ ] Implements all required methods in `contract/ports.md`
- [ ] Registers under the agreed plugin name
- [ ] Selectable by config without code change

## Per use-case (UC01, UC03, …)
- [ ] Runs end-to-end against a live FHIR server in a container
- [ ] Produces the expected resources/documents named in the use-case spec
- [ ] Scenario test green in CI

## Attachments (ARex) — see `mapping/attachments.md`
- [ ] Inbound: extracts embedded `observationMedia` (type, size, SHA-256) to DocumentReference / manifest entries
- [ ] Inbound, `arex` mode: publishes a manifest and serves it per *ARex content server* (token = one manifest, 300 s; 404 never 403; digest checked before serving)
- [ ] Outbound: pulls ARex content per *Pulling*; saves only digest-verified bytes; stops on `MANIFEST_NOT_CURRENT`, `TOKEN_REFUSED`
- [ ] Safety rules: https + public + same origin; no redirects; 20 objects / 10 MB / 50 MB limits
- [ ] Embed vs capability link by threshold; link TTL capped at manifest expiry; click audit-logged
- [ ] Findings use the shared code vocabulary; the manifest signature is reported `SIGNATURE_NOT_VERIFIED`, never claimed verified
- [ ] Loss notes name the retrieval path for every non-inline image

## `ohia-test-server` backend — see `contract/ohia-test-server.md`
- [ ] Bearer token on every call, never logged
- [ ] Delivers per `ode_delivery` (`receive` | `hie` | `store`); records the receipt id
- [ ] Reads the receipt; surfaces findings as loss notes
- [ ] Registers under the plugin name `ohia-test-server`; selectable by config

