# Contributing

This is a multi-language reference project. OHIA members and the community are
welcome. The golden rule: **implement against `spec/`, not against another
language's code.**

## How to pick up work
1. Find an unchecked box in `spec/contract/conformance-checklist.md` or a
   `good-first-issue`.
2. Implement it in `python/`. Java and .NET are out of scope (owner decision, December 2026).
3. Validate against the shared `spec/` fixtures and the conformance checklist.
   (`spec/fixtures/` does not exist yet; the sample data is under `python/samples/`.)
4. Open a PR. CI (`.github/workflows/ci.yml`) currently runs the Python, Java and
   .NET jobs on every push and pull request; it has no per-language path filter.

## Behavior changes
Change `spec/` first (it is the source of truth), then update implementations to
match. A PR that changes behavior in one language without updating `spec/` will be
asked to update the contract.

## Per-language state
See `java/STATUS.md` and `dotnet/STATUS.md`; `python/` has no `STATUS.md` — its state
is in `python/README.md` and `python/TODO.md`. The bridge is
Python only; Java and .NET are out of scope and are not kept in step.
