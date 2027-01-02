# 360X ⟷ COW crosswalk (the keystone mapping)

This is the **single source of truth** for how the edge server translates between
**IHE 360X** (HL7 v2 + C-CDA over Direct/XDM) and **HL7 Clinical Order Workflows
(COW)** on FHIR R4. The bridge code in every language implements *this table*; the
provisional dental COW profile and the FHIR state alignment derive from it.

## Scope rule (read this first)

**COW is scoped to ONLY what 360X supports for this use case.** This crosswalk does
not adopt all of COW — it adopts exactly the subset that the seven 360X referral
transactions (PCC-55…61) exercise. COW capabilities that 360X does not carry for a
1:1 closed-loop referral are **intentionally out of scope** (listed at the bottom)
so that round-tripping 360X ⟷ COW ⟷ 360X is lossless on the workflow axis.

The server is **symmetric**: each transaction has a *360X→COW* direction (a 360X
message arrives, the bridge writes COW/FHIR) and a *COW→360X* direction (a FHIR
state change occurs, the bridge emits a 360X message). Which direction is "inbound"
depends on who initiated:

- **Dental-initiated:** dental PMS (FHIR) places the referral; the medical peer (360X)
  replies. The bridge does COW→360X for the request/cancel and 360X→COW for the replies.
- **Medical-initiated:** medical EHR (360X) places the referral; the dental side (FHIR)
  replies. The mirror of the above.

## 1. Transaction crosswalk

| 360X message | v2 message | COW / FHIR representation | Request.status | Task.status | Task.businessStatus | Task.output |
|---|---|---|---|---|---|---|
| **PCC-55** Referral Request | `OMG^O19` (NW) + doc | create directional `ServiceRequest` (ODE profile per direction: see §4) + `ODEReferralTask` (`code=fulfill`), `Task.input` = referral package (DocumentReference + supporting clinical resources: `Condition`, `MedicationRequest`, `ODEMedicationList`, `AllergyIntolerance`), `ServiceRequest.supportingInfo` → the `ODEMedicationList` (+ allergy) | `active` | `requested` | `received` | (none) |
| **PCC-55** accept | `OSU^O51` (OK/IP) | update `Task` (+ `Task.owner` = the practice, `Task.note`) | `active` | `accepted` | `accepted` | (none) |
| **PCC-55** decline | `OSU^O51` (UA/CA) | update `Task` (+ `Task.statusReason`, `Task.note`) | `active` | `rejected` | `declined` | (none) |
| **PCC-56** decline after an accept | `OSU^O51` (UA/CA) | the same | `active` | `failed` | `declined` | (none) |
| **PCC-59** Interim Consultation Note | `OSU^O51` (SC/A) + doc | update `Task`, attach interim resources | `active` | `in-progress` | `interim-results` | interim resources |
| **PCC-57** Referral Outcome | `OSU^O51` (SC/CM) + doc | update `Task`, attach outcome resources, close the Request | `completed` | `completed` | `outcome-final` | ClinicalImpression, Procedure, CarePlan, Observation, DocumentReference |
| **PCC-58** request to cancel | `OSU^O51` (CA/CA) | create an `ODEReferralCancellationTask` (`code=abort`, `focus` = the coordination Task, `statusReason`) | (unchanged) | (unchanged) | (unchanged) | (none) |
| **PCC-58** cancellation confirmed | `OSU^O51` (CR/CA) | close both | `revoked` | `cancelled` | `cancelled` | (none) |
| **PCC-60** appointment booked or moved | `SIU^S12`, `SIU^S13` | `Appointment` (`booked`); a move updates the same one | `active` | `in-progress` | `appointment-booked` | Appointment |
| **PCC-60** appointment cancelled | `SIU^S15` | the same `Appointment` (`cancelled`) | `active` | `in-progress` | `accepted` (the guide has no code for it) | Appointment |
| **PCC-61** no-show | `SIU^S26` | `Communication` (no-show) linked to the Task | `active` | `in-progress` | `appointment-noshow` | Communication |

Notes:
- The **referral id** is the loop key. On the v2 side it travels in `ORC-2` (placer
  order number) with its assigning authority, and in `SCH-26` for an appointment; on the FHIR side it is `ServiceRequest.identifier` and
  `Task.identifier` with system `urn:ohia:referral-id`.
- `businessStatus` codes above are the **ODE referral sub-status** value set
  (`http://hl7.org/fhir/us/ode/CodeSystem/ode-referral-sub-status`) — the CodeSystem the ODE
  Native contract ([../api/ode-openapi.yaml](../api/ode-openapi.yaml)) uses. `received`
  and `scheduled` are the contract's example codes; the remaining codes are the
  additional 360X-driven states this bridge tracks. (PCC-55 intake stamps `received`.)
- **Who changes the Request.** Under COW only the party that placed the referral closes its
  `ServiceRequest`. The bridge does it when it stands in for a 360X initiator, who has no FHIR,
  and on the initiator's own copy when the outcome or a confirmed cancellation arrives.
- **After a decline the order stays `active`.** The practice that placed it may send it to somebody else, or close it in its own system.
  A referral to another practice needs a new number. The bridge then writes a new order, and does not close the one that was declined.

### 1a. Reply content payloads (not just a status flip)

Each reply carries a real content payload. It is **lossless on the FHIR (COW) side**
(what the initiator reads from its inbox) and **degraded on the 360X v2 side** (free
text / a single provider field where v2 has no structured home):

| Reply | Content (FHIR) | What 360X carries |
|---|---|---|
| **Accept** | `Task.owner`, `Task.note`, `Task.restriction.period.end` | no field for who accepted or the expected date. Sent as comments (`NTE`), with a loss note |
| **Decline** | `Task.statusReason` (coded, `urn:ohia:cow:decline-reason`), `Task.note` | the reason in words (`ORC-16`); comment in `NTE` |
| **Interim result** | `ClinicalImpression`, `CarePlan`, `Observation`, `DocumentReference` | C-CDA Consultation Note |
| **Outcome** | outcome resources | C-CDA Consultation Note. The bridge never adds a result the sender did not state |
| **Appointment** | `Appointment.start`, `end`, practitioner, type, location | `TQ1-7`, `TQ1-8`, `AIP-3`; type and location in `NTE`. A missing end time is reported, never made up. In the FHIR it says that it is not known (`data-absent-reason`) |
| **No-show** | `Communication` with reason and reschedule note | `NTE` |

## 2. Segment / element crosswalk

| 360X element | FHIR element |
|---|---|
| `MSH-9` message type | (selects the transaction; not persisted) |
| `MSH-4` / `MSH-6` | the sending and receiving practice (`Task.owner` on an accept) |
| `ORC-1` with `ORC-5` | what happened (table 1) |
| `ORC-2` / `SCH-26` referral id | `ServiceRequest.identifier` / `Task.identifier` (`urn:ohia:referral-id`) |
| `ORC-12` ordering provider (request, request to cancel) | `requester` |
| `ORC-16` reason, in words | `Task.statusReason.text` |
| `NTE` comment | `Task.note` / `Communication` payload (no-show) |
| `SCH-2` appointment id | `Appointment.identifier` |
| `TQ1-7` / `TQ1-8` in an appointment | `Appointment.start` / `Appointment.end` |
| `AIP-3` | `Appointment.participant` (practitioner) |
| C-CDA Medications section (`10160-0`) | `MedicationRequest` (RxNorm) aggregated into an `ODEMedicationList` (`List`, LOINC `10160-0`), referenced by `ServiceRequest.supportingInfo` |
| C-CDA document (per `content.md`) | decomposed resources (see `content.md`) |

C-CDA section ⟷ resource decomposition is defined in
[content.md](content.md); the loss profile (dental content with no structured C-CDA
home) is defined in [loss-profile.md](loss-profile.md). The workflow-state mapping is
summarized in [transactions.md](transactions.md).

## 3. COW subset adopted (in scope)

- `Task` as the Coordination Task (`code=fulfill`, `intent=order`, `focus`→Request,
  `for`→Patient).
- `Task.status` values: `requested`, `accepted`, `in-progress`, `completed`,
  `rejected`, `failed`, `cancelled`.
- `Task.businessStatus` from the ODE referral sub-status value set above (granular
  360X-driven progress).
- `Task.input` (the referral package) and `Task.output` (results/outcome resources).
- **Referral supporting clinical resources** — the referral package carries, and the
  order references, the clinical context needed to diagnose/treat/bill: `Condition`
  (diagnoses, via `ServiceRequest.reasonReference`), the current medication list as an
  **`ODEMedicationList` (`List`, LOINC `10160-0`) whose entries reference US Core
  `MedicationRequest` (RxNorm)** (what the bridge writes; another sender's list may also
  hold a `MedicationStatement`, and a receiver looks in both), and `AllergyIntolerance` (both via
  `ServiceRequest.supportingInfo`). These decompose from / recompose to the C-CDA
  Problems (`11450-4`), Medications (`10160-0`) and Allergies (`48765-2`) sections (see
  [content.md](content.md)).
- `Task.owner`: who accepted the referral. 360X names the practice (`MSH-4`), not the person.
  No full COW baton-passing or reassignment.
- `ODEReferralCancellationTask` for a request to cancel, which the recipient confirms or refuses.
- `Task.statusReason` — coded reason on decline (`urn:ohia:cow:decline-reason`).
- `Task.note` — acknowledgment / decline comment / free-text reply notes.
- `Task.restriction.period.end` — the expected timeframe an accept commits to.
- `Request.status` (`ServiceRequest`) lifecycle: `active` → `completed` / `revoked`,
  separate from `Task.status`: the order says that the work is allowed, the Task how it goes.

## 4. ODE directional referral profiles (what native ODE servers expect)

The referral order carries a directional ODE profile on `ServiceRequest.meta.profile`,
one per direction that involves dental (mirrors the ODE Native contract in
[../api/ode-openapi.yaml](../api/ode-openapi.yaml)). The bridge stamps the profile and
enforces the direction's coding must-support — the rule is: **code each referral for the
world the *receiving clinician* acts and bills in.**

| Direction | `ServiceRequest.meta.profile` | Must-support coding |
|---|---|---|
| **medical → dental** | `…/ode-medical-to-dental-referral` | ICD-10-CM `reasonCode` + CPT/HCPCS `code`; **no CDT** (tooth *should*) |
| **dental → dental** | `…/ode-dental-to-dental-referral` | CDT `code` + tooth `bodySite`; reason as text, SNOMED CT optional; medical codes not required |
| **dental → medical** | `…/ode-dental-to-medical-referral` | CPT/HCPCS `code` when one applies; **no CDT**; reason as text, SNOMED CT and ICD-10-CM optional; screening result in `supportingInfo` |

When the dental side places a referral, a profile is claimed only if what it requires is there. Else the order claims US Core's
ServiceRequest, with a loss note: dental → dental without the tooth (the intake has no field for it), and dental → medical
without a finding or a reason. In dental → medical, `supportingInfo` points to the dentist's findings; without one, it has the
dentist's words as `display`.

Canonical profile base: `http://hl7.org/fhir/us/ode/StructureDefinition/…`.
The workflow object is `ODEReferralTask` (`…/ode-referral-task`, base FHIR `Task`) and the
medication list is `ODEMedicationList` (`…/ode-medication-list`, base FHIR `List`). For
medical-side receivers (medical→dental, dental→medical) the bridge drops any CDT coding
from `ServiceRequest.code` while keeping its text, so the requested service stays legible
without carrying a code system the receiver can't bill.

## 5. COW capabilities intentionally OUT of scope (not exercised by 360X here)

These are valid COW features the crosswalk deliberately omits because the 360X 1:1
closed-loop referral does not carry them; the server may add them later without
breaking this crosswalk:

- **`Task.performer` baton / reassignment** — `Task.owner` is used only to record the
  accepting provider's identity (see in-scope); 360X has two fixed actors, so there is
  no fulfiller hand-off or ownership transfer.
- **Multiple Coordination Tasks per Request / bidding** (`code=request-fulfillment`,
  fulfiller selection) — 360X referrals are point-to-point.
- **FHIR Subscriptions / `watch_tasks`** — the bridge is message-driven; polling/notify
  is a deployment concern, not part of the crosswalk.
- **`Task.partOf` sub-tasks** — no sub-task decomposition in 360X.

- **Notifications, authorization hints, and the guide's message header.** 360X has its own messages.
- **Proposals:** another service instead of the one that was asked for, or a request from the recipient to cancel the order.

## 6. Compared with the guide, point by point

Compared in January 2027 with [Clinical Order Workflows 1.0.0-ballot](https://hl7.org/fhir/uv/cow/2025May/), the only version published. It is a draft for a ballot, and its pages
on this are informative. What differs is taken as our mistake, until an author of the guide says otherwise.

**Same:** as the guide. **Corrected:** the bridge differed until this comparison. **Question:** in [for-the-authors.md](for-the-authors.md). **Ours:** we know it, and say why.

| Point | The guide | The bridge | |
|---|---|---|---|
| `Task.identifier`, `code`, `focus` | each is required; `focus` is the order | the referral's number, `fulfill`, the ServiceRequest | Same |
| `Task.intent` | `order` | `order` | Same |
| Request placed | order `active`, Task `requested` | the same | Same |
| The chosen practice, before it answers | the Task names a performer; in R4 that is `owner` | on `ServiceRequest.performer`. `Task.owner` only after an accept | Question: Q-2 |
| Accepted | order `active`, Task `accepted` | the same | Same |
| Declined before any work | order `active`, Task `rejected` | the same. Until now the order was `revoked` | Corrected |
| Accepted, and then not able to do it | order `active`, Task `failed` | the same. Until now `revoked` and `rejected` | Corrected |
| Interim result | order `active`, Task `in-progress`, output | the same | Same |
| Outcome | both `completed`, output | the same | Same |
| A visit is booked, moved or cancelled, or the patient did not come | no state for it | Task `in-progress`, the Appointment or Communication in `output` | Question: Q-3 |
| Detailed status (`businessStatus`) | example codes, "not intended to be used as is" | codes of the ODE guide, provisional | Question: Q-4 |
| Reasons (`statusReason`, `Communication.reasonCode`) | no codes | the sender's words. Codes of our own only for a few known reasons, provisional | Question: Q-4 |
| Request to cancel, sent by who placed the order | a Task `requested`, `abort`, `focus` on the coordination Task | the same | Same |
| Order during a request to cancel | one sentence changes it at once, others leave it to the practices | unchanged until the recipient confirms, as 360X says | Ours: nothing is cancelled before the answer |
| Cancelling before the work has begun | the Task may be set to `cancelled` at once | 360X always asks first | Ours: 360X has no other message |
| Answer to a request to cancel | that Task becomes `accepted` or `rejected` | the same | Same |
| Cancellation confirmed | order `revoked`, Task `cancelled` | the same | Same |
| The dental side asks to cancel | a cancellation Task | the dental system sets its coordination Task to `cancelled`, and the bridge asks the doctor | Not yet: take a cancellation Task too |
| A Communication about the referral | `partOf` the Task, `basedOn` the order, a sender and a recipient | `partOf` and `basedOn`. Until now without `basedOn` | Corrected. Not yet: sender and recipient |
| Who changes the order | only the system that made it | the practice's own copy, or the copy that the bridge made for a 360X sender | Same |
| A corrected referral | the new order `replaces` the first, which is `revoked` | the same | Same |
| The recipient waits for information | `businessStatus` says so | nothing | Ours: 360X has no message for it |
| What the order has to contain | left to other guides | the ODE guide and US Core | Same |

> Rule: if a future dental use case needs one of these, add it to this crosswalk first,
> then to the code — never the other way around.
