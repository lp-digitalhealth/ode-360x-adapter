# The order (HL7 v2) in FHIR, field by field

For the referral order of 360X (`OMG^O19`, `PCC-55`). The guide is HL7's *v2-to-FHIR* 1.0.0. Each row has a test:
`python/tests/test_v2_mapping.py` fails if a row is added here without one. The bridge reads HL7's code tables from HL7's own files
([hl7_maps.py](../../python/ode_adapter/hl7_maps.py)). What we request from the guides' authors (R-…), and what we ask (Q-…), is in [for-the-authors.md](for-the-authors.md).

**Same**: as the guide says. **Differs**: on purpose, and the last column says why.

| Field | What it is | The guide says | The bridge does | |
|---|---|---|---|---|
| ORC-2 | Referral number (OBR-2 is the same number) | `identifier`, type PLAC | `identifier` with the system `urn:ohia:referral-id` on ServiceRequest and Task, and again with the sender's own OID | **Differs:** the ODE guide finds a referral by this system. The type `PLAC` is not written |
| ORC-9 | Time of the order | `authoredOn` | the same | Same |
| ORC-12 | Who orders (OBR-16 if empty) | `requester`, a PractitionerRole | the same, with the practice of MSH-4 | Same |
| MSH-4 | Sending practice | `MessageHeader.sender`, and a Provenance agent | Organization, as `Task.requester` and in Provenance | **Differs:** the bridge writes a transaction, not a message. There is no MessageHeader |
| TQ1-7 | First date | `occurrenceTiming.repeat.boundsPeriod.start` | `ServiceRequest.note` and a loss note | **Differs:** 360X gives it no meaning in a referral |
| TQ1-8 | Day to be seen by | `occurrenceTiming.repeat.boundsPeriod.end` | `occurrencePeriod.end`, and `Task.restriction.period.end` | **Differs:** a Timing is for something that repeats, and a referral is one visit. The date and its meaning are the same |
| TQ1-9 | Priority flag | `priority` | `ServiceRequest.note` and a loss note. Never `priority` | **Differs:** 360X says that such words mean different things to different practices. The date tells how urgent it is |
| TQ1-10 | Condition | no place in a ServiceRequest | `ServiceRequest.note` and a loss note | **Differs:** the guide has a place for it only in a MedicationRequest |
| TQ1-11 | Instruction | `note` | the same, and a loss note | Same |
| OBR-4 | Service | `code` | not used for `Referral note` (LOINC 57133-1), which 360X always sends. Any other service: `ServiceRequest.note` and a loss note | **Differs:** the code names the document, not what is asked |
| OBR-31 | Reason | `reasonCode` | `code.text`, and `reasonCode` if the note gives no reason. A code there is in a loss note | **Differs:** in 360X these words say what is asked |
| NTE-3 | Comment | `note` | the same | Same |
| DG1-3 | Diagnosis (DG1-4 too) | Condition | `ServiceRequest.note` and a loss note | **Differs:** 360X's field guide forbids the segment. The note holds the diagnoses |
| AL1-3 | Allergy (and AL1-5, the reaction) | AllergyIntolerance | `ServiceRequest.note` and a loss note | **Differs:** as DG1-3 |
| PID-3 | Patient's numbers | `Patient.identifier` | the same, if the sender names who gave the number with an OID; else a loss note. Never a social security number | Same |
| PID-5 | Name | `Patient.name` | the same, with its `use`. Only the first; others in a loss note | Same |
| PID-7 | Date of birth | `Patient.birthDate` | the same. Must fit the note, or the package is refused | Same |
| PID-8 | Sex | `Patient.gender` | the same, if the note has none. HL7's table 0001 | Same |
| PID-10 | Race | nothing | US Core race. A code only from the CDC's list | **Differs:** the guide is international. US Core has a place (R-3) |
| PID-11 | Address | `Patient.address` | the same, if the note has none, and marks none as confidential, with its `use`. Only the first; others in a loss note | Same |
| PID-13 | Phone, email | `Patient.telecom` | the same, if the note has none, and marks none as confidential. Only the first; others in a loss note. Without a kind (`PID-13.3`) it is a `phone`, where the guide says that the system is unknown | **Differs:** FHIR wants a system, and the field is called phone number |
| PID-15 | Language | `Patient.communication.language` | the same, if the note has none | Same |
| PID-19 | Social security number | `Patient.identifier` | not carried. A loss note says that the field was filled, without the number | **Differs:** a dentist does not need it for a referral |
| PID-22 | Ethnicity | nothing | US Core ethnicity, as PID-10 | **Differs:** as PID-10 (R-3) |
| IN1-2 | Plan | `Coverage.identifier` | `Coverage.class`, type plan: the number as `value`, the name as `name`. Without a number, the name is in both, because FHIR wants a `value` | **Differs:** 360X sends the plan's name here |
| IN1-3 | Payer's number | nothing | `Organization.identifier` of the payer | **Differs:** without it the payer is only a name (R-1) |
| IN1-4 | Payer | `Coverage.payor` | the same, an Organization | Same |
| IN1-8 | Group number | nothing | `Coverage.class`, type group, `value` | **Differs:** US Core has a place (R-1) |
| IN1-9 | Group name | nothing | the same class, `name` | **Differs:** US Core has a place (R-1) |
| IN1-12 | Start of coverage | `Coverage.period.start` | the same | Same |
| IN1-13 | End of coverage | `Coverage.period.end` | the same | Same |
| IN1-16 | Insured person | `Coverage.subscriber` | the same: a RelatedPerson, or the patient | Same |
| IN1-17 | Insured person to patient | `Coverage.relationship` | the code turned round: FHIR's says what the patient is to the insured person. The insured person's own relationship is on the RelatedPerson | **Differs:** the guide gives the code as it is (Q-1) |
| IN1-36 | Policy number (IN1-49 if the patient is not the insured person) | nothing | `Coverage.subscriberId`, and `identifier` of type `MB` | **Differs:** US Core wants the member's number (R-1) |
| Any other field | | | in the loss notes, word for word. Numbers of a person (such as a driver's license) are named, not repeated | |

## The other fields that the guide maps

Every other field of these segments for which HL7 gives a place in the resources that the bridge writes. A test compares this list with HL7's files.

| Fields | The bridge |
|---|---|
| MSH-3, MSH-5, MSH-6, MSH-8, MSH-9, MSH-11, MSH-17, MSH-19, MSH-22, MSH-23, MSH-24, MSH-25, MSH-26, MSH-27 | **Not yet:** about the message. MSH-6 says to whom it goes, and MSH-9 what it is. MSH-8, 26 and 27 (who may see it) have to come first |
| PID-2, PID-4, PID-6, PID-9, PID-12, PID-14, PID-16, PID-17, PID-20, PID-21, PID-23, PID-24, PID-25, PID-26, PID-28, PID-29, PID-30, PID-35, PID-36, PID-39, PID-40 | **In words:** a loss note. A number of a person (2, 4, 20, 21) is named, not repeated |
| ORC-1, ORC-3, ORC-4, ORC-5, ORC-7, ORC-14, ORC-16, ORC-21, ORC-22, ORC-23, ORC-24, ORC-28, ORC-29, ORC-33, ORC-38 | **In words:** a loss note. ORC-1 only tells a new order from a cancellation. **Not yet:** ORC-28 (who may see it), ORC-14 and 21 to 24 (the practice) |
| OBR-3, OBR-5, OBR-6, OBR-11, OBR-13, OBR-17, OBR-27, OBR-29, OBR-46, OBR-47, OBR-53 | **In words:** a loss note. 360X does not use them in a referral. OBR-5 is a priority: never one in a referral |
| TQ1-2, TQ1-3, TQ1-4, TQ1-5, TQ1-6, TQ1-13, TQ1-14 | **In words:** a loss note. 360X does not use them in a referral |
| NTE-5, NTE-6 | **In words:** a loss note |
| DG1-5, DG1-16, DG1-19, DG1-20, DG1-21, DG1-22 | **In words:** a loss note. **Not yet:** a Condition, when the order came alone |
| AL1-2, AL1-4, AL1-6 | **In words:** a loss note, and when the order came alone, an AllergyIntolerance in words. **Not yet:** its codes |
| IAM-2, IAM-3, IAM-4, IAM-5, IAM-7, IAM-11, IAM-12, IAM-13, IAM-14, IAM-15, IAM-17, IAM-27 | **In words:** what the patient is allergic to, the reaction, the severity and the status are in the note, and when the order came alone, an AllergyIntolerance in words. Dates and remarks: a loss note. Who reported it: only that the field was filled. IAM-17 is read, by HL7's table 0438: the guide maps the field and has no table for it (R-2). **Not yet:** its codes |
| IN1-5, IN1-10, IN1-11, IN1-15 | **In words:** a loss note |
