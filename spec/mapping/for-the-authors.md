# For the authors of HL7's guides

OHIA brings several HL7 guides together for one referral between a medical and a dental practice:

| Guide | What the bridge uses |
|---|---|
| [C-CDA on FHIR](https://hl7.org/fhir/us/ccda/en/) | 2.0.0, its published code tables and pages |
| [HL7 v2 to FHIR](https://hl7.org/fhir/uv/v2mappings/) | 1.0.0, its published code tables and segment maps |
| [US Core](https://hl7.org/fhir/us/core/) | 6.1.0 |
| [Clinical Order Workflows](https://hl7.org/fhir/uv/cow/) | 1.0.0-ballot, the only version published |
| ARex, planned as an HL7 FAST project | 0.3.0, for images and files |

The bridge follows what is published. **If a guide and the bridge differ, we take it that the bridge is wrong**, until somebody who knows the guide says otherwise.
Where the guides together still leave a real need, it is a **request** here. Field by field: [ccda-to-fhir.md](ccda-to-fhir.md), [v2-to-fhir.md](v2-to-fhir.md)
and, for Clinical Order Workflows, the last part of [360x-cow-crosswalk.md](360x-cow-crosswalk.md).

Nothing here has been sent to HL7. We have not seen the newest working versions: look there first, a request may be done already.
US Core and ARex have not been compared field by field yet. More requests may come from that.

## Requests

### R-1. For HL7 v2 to FHIR: payer, group and policy number
- **Need:** who pays, and under which number. US Core's Coverage has places for all of it.
- **The guide:** no row in its map of `IN1` has a target for `IN1-3`, `IN1-8`, `IN1-9` or `IN1-36`. `IN1-49` goes to an extension for `subscriberId`.
- **The bridge:** `IN1-3` → `Coverage.payor` (Organization.identifier), which FHIR's own notes on Coverage name for it. `IN1-8` and `IN1-9` → `Coverage.class` of type group.
  `IN1-36`, or `IN1-49` → `Coverage.subscriberId` and an identifier of type `MB`.
- **Request:** targets for these four fields.

### R-2. For HL7 v2 to FHIR: the codes of `IAM-17`
- **Need:** an allergy that is no longer true must not look like a present one.
- **The guide:** `IAM-17` → `clinicalStatus`. Its package has no map for table 0438.
- **The bridge:** what the table calls inactive, confirmed but inactive, or erroneous is not shown as a present allergy. Unconfirmed, pending, suspect or in doubt is told in words.
  When the order comes without a document, it also goes to `verificationStatus`.
- **Request:** a map for table 0438, to `clinicalStatus` and to `verificationStatus`.

### R-3. For HL7 v2 to FHIR and US Core: race and ethnicity
- **Need:** `PID-10` and `PID-22` in a US referral.
- **The guide:** no target. It is international, so this is no mistake.
- **The bridge:** US Core's extensions, as C-CDA on FHIR does for the same facts.
- **Request:** a US supplement, or a note that points to US Core.

### R-4. For C-CDA on FHIR: the referral itself
- **Need:** a C-CDA Referral Note becomes an order and its task.
- **The guides:** C-CDA on FHIR has pages for problems, medicines, allergies and more, but none for Reason for Referral, Patient Referral Act, Plan of Treatment, Payers, or Assessment and Plan.
  It does not claim to cover them. Clinical Order Workflows leaves the content of an order to other guides.
- **The bridge:** ServiceRequest, Task and Coverage, as the end of [ccda-to-fhir.md](ccda-to-fhir.md) says.
- **Request:** a page for the Referral Note, with an order and a task as Clinical Order Workflows has them.

### R-5. For C-CDA on FHIR and HL7 v2 to FHIR: an address that is confidential
- **Need:** a patient may hide an address, for example from a violent partner. The mark must travel with it.
- **The guides:** C-CDA can say `use="CONF"`. The table for the use of an address has no target for it, and we found no other advice. HL7 v2 has codes for protected
  contact details too (tables 0618 and 0717). We found no row for them in the guide's maps of a patient's address and phone.
- **The bridge:** if a C-CDA marks an address or a phone of the patient, it is not carried, and a loss note says so, without repeating it. The order, and a note without the mark, could repeat it
  in another spelling. So the order's addresses or phones are not read either. The original document travels with the referral and still has it, and so has any free text that names it. If the marked note itself has the
  address a second time without the mark, for the patient or for somebody else, the bridge knows it in most spellings, but not in all ("Five" for "5").
  **The bridge does not read v2's own marks yet:** it only says which segments it did not read.
- **Request:** advice, the same in both guides: where the mark goes, or that the address must be left out.

## Questions

### Q-1. `IN1-17` and `Coverage.relationship`
- **The guide:** `IN1-17` (insured's relationship to patient) → `Coverage.relationship`, by table 0063.
- **What puzzles us:** FHIR defines `Coverage.relationship` as "the relationship of beneficiary (patient) to the subscriber". For a mother's insurance, `IN1-17` says
  `MTH`, and FHIR would want `child`.
- **The bridge:** turns it round for `Coverage.relationship`, and puts the guide's code on `RelatedPerson.relationship`. "Child" stays text, because senders write it both ways.
- **We ask:** Is the code meant to be copied as it is?

### Q-2. Clinical Order Workflows: `Task.owner` before the practice has answered
- **The guide:** a Task for a chosen practice names it as "Performer". FHIR R4 has only `owner`, and the guide asks its readers whether that is enough.
- **The bridge:** names it on `ServiceRequest.performer`. `Task.owner` is set when the practice accepts, so that it tells who did.
- **We ask:** Should `owner` be there from the start?

### Q-3. Clinical Order Workflows: a visit that is booked or missed
- **The guide:** a Task is `in-progress` once the work has begun. It does not say whether booking a visit is work, or what to do when the patient does not come.
- **What it changes:** before `in-progress`, who placed the order may cancel the Task at once. After that, they have to ask.
- **The bridge:** sets `in-progress` from the first booking on.
- **We ask:** Is `in-progress` right, or `accepted` until the visit?

### Q-4. Clinical Order Workflows, and our own workgroup: who defines the detailed codes
- **Need:** 360X tells that a visit was booked, that the patient did not come, and that a referral was declined, with a reason.
- **The guide:** its codes for `Task.businessStatus` are "example codes, not intended to be used as is", and other guides may refine them. It has none for a missed visit, nor for reasons.
- **The bridge:** codes of the ODE guide for the status, and a few of its own for the reasons. **All of them are provisional.** It does not use the example codes.
- **We ask:** Should one list be shared by all kinds of referrals, or does each guide define its own? Our workgroup decides then.

## Where we knowingly do something else

| What | The guide | The bridge | Why |
|---|---|---|---|
| `TQ1-7`, `TQ1-8` | `occurrenceTiming` | `occurrencePeriod.end`; the first date as a note | A referral asks for one visit before a day |
| Priority (`TQ1-9`, `OBR-5`) | `priority` | `TQ1-9`: a note, as written. `OBR-5`: a loss note | 360X: such words mean different things to different practices. The date counts |
| `PID-13` without a kind of device | the system is unknown | `phone` | The field is called phone number |
| `OBR-4`, `OBR-31` | `code`, `reasonCode` | 360X always sends the document's code in `OBR-4`, and says in `OBR-31` what is asked | The field guide of 360X |
| `DG1-3`, `AL1-3` beside a document | Condition, AllergyIntolerance | a note | The field guide of 360X forbids them. The document holds both |
| Social security number (`PID-19`, and in a C-CDA) | `identifier` | not carried | A dentist does not need it |
| An address marked confidential | the table has no use for it | not carried, and a loss note | Without the mark, it must not travel |
| A patient's `id` that is only a root | `identifier` | not carried | It can be new in each document, and the bridge tells patients apart by their numbers |
| Who wrote each entry | Provenance | one Provenance for each author of a document | The entry has its `recorder` or `requester` |
| `ORC-2` | `identifier` of type `PLAC` | `identifier` with OHIA's system for referral numbers, and with the sender's OID, without the type | The ODE guide finds a referral by this system. The type could be added |
| `MSH-4` | `MessageHeader.sender`, and a Provenance agent | `Task.requester`, and the Provenance agent | The bridge writes a transaction, not a message |
| `TQ1-10` | nothing for a ServiceRequest (for a medicine: `dosageInstruction`) | a note, as written | It can hold clinical words |
| `IN1-2` | `Coverage.identifier` | `Coverage.class` of type plan | 360X sends the plan's name here |
| Who lists a medicine | `requester` | `recorder`, if the medicine is on a list (`EVN`) | Who lists it did not always prescribe it |
| `negationInd` on a medicine | `doNotPerform` = true | not carried, and a loss note | The dentist's page does not show `doNotPerform` yet. Without it, the medicine would look like one to take. To be changed |
| `Task.businessStatus` | `visit-scheduled`, `preliminary-outcome` and others, as examples only | `appointment-booked`, `interim-results` and others, of the ODE guide | Provisional on both sides: Q-4 |

## Not built yet

The rows "Not yet" in [ccda-to-fhir.md](ccda-to-fhir.md) and [v2-to-fhir.md](v2-to-fhir.md). Issue [93](https://github.com/lp-digitalhealth/ode-360x-adapter/issues/93).
