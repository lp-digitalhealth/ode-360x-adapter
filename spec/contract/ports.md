# Ports contract

Every implementation exposes the same three ports (interfaces). Concrete plugins
implement them; the mapping core depends only on them. Method names are normative;
language-idiomatic casing is fine (`submit_referral_bundle` / `submitReferralBundle`
/ `SubmitReferralBundle`).

The edge server is **symmetric** (both 360X→FHIR and FHIR→360X for every
transaction); the normative content mapping is in
[../mapping/360x-cow-crosswalk.md](../mapping/360x-cow-crosswalk.md).

## FhirBackend — drives an ODE Native FHIR R4 server
| Method | Input | Output | Notes |
|---|---|---|---|
| submit_referral_bundle | transaction `Bundle` | transaction-response `Bundle` | `POST /` transaction Bundle (ODE contract). Carries a directional `ServiceRequest` (ODE profile per direction — see crosswalk §4) + `ODEReferralTask`. Expected supporting set: `Condition` (diagnoses, via `reasonReference`), the current medication list as an `ODEMedicationList` (`List`, LOINC `10160-0`) over US Core `MedicationRequest` (RxNorm; what the bridge writes, while another sender's list may also hold a `MedicationStatement`), and `AllergyIntolerance` — the medication list + allergy linked from `ServiceRequest.supportingInfo` |
| update_task_status | task id, status, reason?, business_status?, outputs? | `Task` | COW: also carries `businessStatus` (system `http://hl7.org/fhir/us/ode/CodeSystem/ode-referral-sub-status`) + `Task.output` |
| update_request_status | request id, status, reason? | `ServiceRequest` | COW: authorization lifecycle (`completed`/`revoked`) |
| get_task | task id | `Task` | |
| fetch_results (opt) | task id | result resources | reads `Task.output`, and each medicine on a medication list there; for outbound documents |
| read (opt) | `Type/id` | resource | reads what a medication list in an answer points to |
| find_by_referral (opt) | referral id | resources for the episode | read back from where the bridge wrote it; the bridge keeps no copy |
| watch_tasks (opt) | handler | — | Subscriptions or polling (out of scope per crosswalk) |

## IheCodec — packaging ⟷ envelope
| Method | Input | Output |
|---|---|---|
| unpack | bytes/dict | InboundEnvelope |
| pack | OutboundEnvelope | bytes/dict |

## IheOutboundTransport — send an outbound 360X message
| Method | Input | Output |
|---|---|---|
| send | packaged message | transport result |

## ContentFetcher — pull attachment content (ARex consumer)
| Method | Input | Output | Notes |
|---|---|---|---|
| pull | manifest id, ARex base, content entries (id, url, content type, size, SHA-256) | `PullResult` | Discovery, assertion, token (one per manifest), published manifest, objects, digest check. See [`../mapping/attachments.md`](../mapping/attachments.md) *Pulling*. Never raises for a gap the draft leaves open: returns **findings**. |

`PullResult`: `state` (`complete` | `stopped`), `stopped_because?`, `findings[]` (code,
message), `objects[]` (entry id, `status` — `saved` | `digest-mismatch` |
`size-mismatch` | `refused` | `not-pulled` | `http-<status>`, content type as
classified from the bytes, size, SHA-256, **bytes only when verified**).

## ContentPublisher — publish attachment content (ARex content server)
| Method | Input | Output | Notes |
|---|---|---|---|
| publish | referral id, requesting organization, receiver client id, objects (bytes, content type, name) | manifest `List` + content-entry `DocumentReference`s | Stores the bytes, computes size and SHA-256, mints ids and URLs under `bridge_public_base_url`, sets `arex-expires` and `status` `current`. |
| retract | manifest id | — | Retrieval fails at once. |
| (HTTP face) | — | — | `GET /arex/.well-known/smart-configuration`, `GET /arex/jwks.json`, `POST /arex/auth/token`, `GET /arex/List/{id}`, `GET /arex/Binary/{id}` per [`../mapping/attachments.md`](../mapping/attachments.md) *ARex content server*. |

## What the bridge keeps

The bridge passes clinical data on. It keeps one small record for each referral, which outlives a
restart. The key is the referral id **with** who assigned it.

- **MUST keep** what the next message needs: the ids, the two practices and their addresses, the
  patient segment (`PID`) and the orderer as first sent, whether the referral was accepted or a
  cancellation was asked for, the status, the appointment, and a fingerprint of the request.
- **MUST NOT keep** the message, the FHIR, the documents, or the loss notes, which quote medications
  and comments. (Images that the bridge itself serves by ARex are the exception:
  [`../mapping/attachments.md`](../mapping/attachments.md).)
- **MUST delete** the record a set time after the referral closes: completed, declined or cancelled.
- Two events about one referral are handled one after the other.
- The storage is replaceable.

## The audit log

An implementation that handles patient data keeps a log of what it did.

- **MUST log**, before the work starts, each message received and each request from the FHIR side; then
  each message sent, each FHIR write, also when the call failed and its outcome is unknown, how it ended, and who read the records or an image.
- **MUST NOT log** clinical content, the patient's name, or the words of an error or a loss note.
- **MUST** give the SHA-256 of each message (its bytes) and each Bundle (JSON with sorted keys, no
  spaces, and non-ASCII as `\u` escapes).
- **MUST NOT** do the work when the log can not be written, and **MUST NOT** change or delete an entry.

## Envelope shapes
**InboundEnvelope**: direct_message_id, submission_set_id, sender_direct_address,
recipient_direct_address, transaction, hl7v2, documents[] (id, mime_type, content).
**OutboundEnvelope**: transaction, sender_direct_address, recipient_direct_address,
hl7v2, documents[].

## Built-in plugin names (all languages should align)
- FhirBackend: `file`, `generic-r4`, `onyx`, `medplum`, `ohia-test-server`
  (see [`ohia-test-server.md`](ohia-test-server.md))
- IheCodec: `json-envelope`, `xdm-zip`
- IheOutboundTransport: `capture`, `direct`
- ContentFetcher: `arex`
- ContentPublisher: `arex-server`, `none` (inline attachments only)
