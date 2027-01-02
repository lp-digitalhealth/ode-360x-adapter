# `spec/` — the language-neutral contract

**The bridge is Python only (owner decision, December 2026).** The Java and .NET code is out of scope and does not follow
this contract as it now stands.

This directory is the **single source of truth** for every implementation (Python,
Java, .NET). It is not code; it is the contract that all code must satisfy. A
contributor implementing a feature in any language implements it against `spec/`,
not by reading another language's source.

| File | What it defines |
|---|---|
| `contract/ports.md` | the ports every implementation exposes (FHIR backend, IHE codec and transport, ARex content fetcher and publisher) |
| `contract/ohia-test-server.md` | the `ohia-test-server` backend: token, delivery routes, receipts |
| `contract/conformance-checklist.md` | per-feature "definition of done" (all languages) |
| `api/ode-openapi.yaml` | the vendored ODE Native contract (OpenAPI) |
| `mapping/transactions.md` | 360X transaction ⟷ FHIR `Task` state + v2 bindings |
| `mapping/360x-cow-crosswalk.md` | the 360X ⟷ COW/FHIR crosswalk (`transactions.md` calls it normative) |
| `mapping/content.md` | C-CDA ⟷ FHIR section/entry mapping |
| `mapping/ccda-to-fhir.md` | the document, field by field, beside HL7's *C-CDA on FHIR* |
| `mapping/v2-to-fhir.md` | the order, field by field, beside HL7's *v2-to-FHIR* |
| `mapping/for-the-authors.md` | requests to the authors of HL7's guides, and where we knowingly do something else |
| `mapping/loss-profile.md` | dental data that degrades on the 360X bridge |
| `mapping/attachments.md` | supporting images/documents via ARex: the 3 cases, pulling, the content server |
| `use-cases/*` | runnable end-to-end scenarios (UC01, UC03, …) |
| `fixtures/` | canonical synthetic test data shared by all implementations (**not created yet**; sample data is in `python/samples/`) |

**Rule:** if behavior differs between languages, the `spec/` is right and the code
is wrong. Changes to behavior change `spec/` first, then the implementations.
