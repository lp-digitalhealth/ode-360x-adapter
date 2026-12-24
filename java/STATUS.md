# Java implementation — STATUS

> **Out of scope (owner decision, December 2026).** The bridge is Python only. This code stays as it was and is not
> maintained to parity. It still builds and reads the older messages, which are not correct 360X: do not use it with a
> 360X partner. Where the text below says "parity", it means parity with the Python code before December 2026.

**State: skeleton plus the attachment and test-server pieces. Community-owned. PRs welcome.**

## Exists

- Ports (`spec/contract/ports.md`): `FhirBackend` (with `updateRequestStatus`, COW-form
  `updateTaskStatus`, `findByReferral` added as default methods), `IheCodec`, `IheOutboundTransport`,
  envelope records, `ContentFetcher`, `ContentPublisher`, `PullResult` / `Finding` / `PulledObject`.
- `PluginRegistry` with built-in names: fhir `generic-r4`, `ohia-test-server`; content-fetcher `arex`;
  content-publisher `arex-server`, `none`.
- `GenericR4Backend` (minimal: transaction POST, JSON-Patch status updates, reads, `find_by_referral`
  by `identifier`, dry-run with no HTTP).
- `OhiaTestServerBackend` per `spec/contract/ohia-test-server.md`: `Authorization: Bearer` on every call,
  token scrubbed from every error message and never logged; delivery `receive` / `hie` / `store`;
  receipt id from `X-Receipt-Id` or the `Link` header (`lastReceiptId()`, `receiptIdFor(referralId)`),
  `readReceipt(id, wait)`; PATCH/GET against `{base}/fhir`; `find_by_referral` on Task and ServiceRequest;
  422 -> `BadInputException` (never retried), other errors -> `BackendException`; dry-run.
- `ArexFetcher`: discovery (base, then origin), RS384 / ES384 client assertion, one token per manifest,
  one retry on transport error with a new assertion, published-manifest check (stops on not-current or
  payload-expired), object pull with size + SHA-256 verification (bytes returned only when verified),
  https / public address / same origin / no redirects, 20 objects / 10 MB / 50 MB limits, test-only
  `allowInsecureTargets`, type sniffing by bytes (JPEG, PNG, PDF, text), shared finding codes.
- `ArexServer` (publisher): `publish()` builds the manifest `List` and content-entry `DocumentReference`s
  (JSON maps), stores bytes, computes digests; HTTP face with smart-configuration, `jwks.json`,
  `POST /auth/token`, `GET /List/{id}`, `GET /Binary/{id}` (Range, `fhir+json`), `retract()`, expiry.
  Assertion rules: RS384 / ES384 only, iss = sub = registered client, exact audience, exp within 5 min,
  single-use jti, RSA >= 2048, one identical `401 invalid_client`; exactly one `arex-manifest`
  authorization_details; 300 s single-manifest tokens; 404, never 403.

## Verified

`cd java && mvn test` -> 52 tests, 0 failures (ArexFetcherTest 21, ArexServerTest 15,
OhiaTestServerBackendTest 10, SmallTests 6), all in-process on loopback; no external network.
Covers: pull against a fake dental ARex server (RS384, ES384, bad key, not-current manifest, digest and
size mismatch not returned, private address refused with zero requests, redirect not followed, off-origin
entry, limits, retry); publisher HTTP face (assertion failures all identical, replay, 404 rules, retract,
expiry, token lifetime, Range); fetcher-from-publisher round trip; backend token header on every call, receipt
capture, no token in errors / stdout / `java.util.logging`.

## Not verified / not built

- Not run against the live OHIA test server or any real ARex server; no TLS (https) path was exercised
  (tests use `http` with the insecure flag).
- Not built: the mapping engine, the 360X transactions, C-CDA mapping, `IheCodec` / `IheOutboundTransport`
  implementations, `onyx` and `medplum` backends, `watch_tasks`, capability links (case 3), CDA media
  extraction, loss notes, reading receipt findings into loss notes.
- Manifest signature verification (undefined in the draft).
