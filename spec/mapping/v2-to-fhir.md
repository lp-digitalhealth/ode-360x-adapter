# The order (HL7 v2) in FHIR, field by field

For the referral order of 360X (`OMG^O19`, `PCC-55`). The guide is HL7's *v2-to-FHIR* 1.0.0. Each row has a test:
`python/tests/test_v2_mapping.py` fails if a row is added here without one.

**Same**: as the guide says. **Differs**: on purpose, and the last column says why.

| Field | What it is | The guide says | The bridge does | |
|---|---|---|---|---|
| ORC-2 | Referral number | `identifier`, type PLAC | `identifier` with the system `urn:ohia:referral-id` on ServiceRequest and Task, and again with the sender's own OID | **Differs:** the ODE guide finds a referral by this system. The type `PLAC` is not written |
| ORC-9 | Time of the order | `authoredOn` | the same | Same |
| ORC-12 | Who orders (OBR-16 if empty) | `requester`, a PractitionerRole | the same, with the practice of MSH-4 | Same |
| MSH-4 | Sending practice | `MessageHeader.sender` | Organization, as `Task.requester` and in Provenance | **Differs:** the bridge writes a transaction, not a message. There is no MessageHeader |
| TQ1-7 | First date | `occurrenceTiming.repeat.boundsPeriod.start` | `ServiceRequest.note` and a loss note | **Differs:** 360X gives it no meaning in a referral |
| TQ1-8 | Day to be seen by | `occurrenceTiming.repeat.boundsPeriod.end` | `occurrencePeriod.end`, and `Task.restriction.period.end` | **Differs:** a Timing is for something that repeats, and a referral is one visit. The date and its meaning are the same |
| TQ1-9 | Priority flag | `priority` | `ServiceRequest.note` and a loss note. Never `priority` | **Differs:** 360X says that such words mean different things to different practices. The date tells how urgent it is |
| TQ1-10 | Condition | no place | `ServiceRequest.note` and a loss note | **Differs:** the guide has no place for it |
| TQ1-11 | Instruction | `note` | the same, and a loss note | Same |
| OBR-4 | Service | `code` | not used for `Referral note` (LOINC 57133-1), which 360X always sends. Any other service: `ServiceRequest.note` and a loss note | **Differs:** the code names the document, not what is asked |
| OBR-31 | Reason | `reasonCode` | `code.text`, and `reasonCode` if the note gives no reason. A code there is in a loss note | **Differs:** in 360X these words say what is asked |
| NTE-3 | Comment | `note` | the same | Same |
| DG1-3 | Diagnosis (DG1-4 too) | Condition | `ServiceRequest.note` and a loss note | **Differs:** 360X's field guide forbids the segment. The note holds the diagnoses |
| AL1-3 | Allergy (and AL1-5, the reaction) | AllergyIntolerance | `ServiceRequest.note` and a loss note | **Differs:** as DG1-3 |
| PID-3 | Patient's numbers | `Patient.identifier` | the same, if the sender names who gave the number with an OID; else a loss note. Never a social security number | Same |
| PID-5 | Name | `Patient.name` | the same. Only the first; others in a loss note | Same |
| PID-7 | Date of birth | `Patient.birthDate` | the same. Must fit the note, or the package is refused | Same |
| PID-8 | Sex | `Patient.gender` | the same, if the note has none | Same |
| PID-10 | Race | nothing | US Core race. A code only from the CDC's list | **Differs:** the guide is international. US Core has a place |
| PID-11 | Address | `Patient.address` | the same, if the note has none | Same |
| PID-13 | Phone, email | `Patient.telecom` | the same, if the note has none | Same |
| PID-15 | Language | `Patient.communication.language` | the same, if the note has none | Same |
| PID-19 | Social security number | `Patient.identifier` | not carried. A loss note says that the field was filled, without the number | **Differs:** a dentist does not need it for a referral |
| PID-22 | Ethnicity | nothing | US Core ethnicity, as PID-10 | **Differs:** as PID-10 |
| IN1-2 | Plan | `Coverage.identifier` | `Coverage.class`, type plan: the number as `value`, the name as `name`. Without a number, the name is in both, because FHIR wants a `value` | **Differs:** 360X sends the plan's name here |
| IN1-3 | Payer's number | nothing | `Organization.identifier` of the payer | **Differs:** without it the payer is only a name |
| IN1-4 | Payer | `Coverage.payor` | the same, an Organization | Same |
| IN1-8 | Group number | nothing | `Coverage.class`, type group, `value` | **Differs:** US Core has a place |
| IN1-9 | Group name | nothing | the same class, `name` | **Differs:** US Core has a place |
| IN1-12 | Start of coverage | `Coverage.period.start` | the same | Same |
| IN1-13 | End of coverage | `Coverage.period.end` | the same | Same |
| IN1-16 | Insured person | `Coverage.subscriber` | the same: a RelatedPerson, or the patient | Same |
| IN1-17 | Insured person to patient | `Coverage.relationship` | the same, turned round: FHIR's says what the patient is to the insured person | Same |
| IN1-36 | Policy number (IN1-49 if the patient is not the insured person) | nothing | `Coverage.subscriberId`, and `identifier` of type `MB` | **Differs:** US Core wants the member's number |
| Any other field | | | in the loss notes, word for word. Numbers of a person (such as a driver's license) are named, not repeated | |
