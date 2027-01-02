# A C-CDA in FHIR, field by field

The guide is HL7's [C-CDA on FHIR](https://hl7.org/fhir/us/ccda/en/) 2.0.0. The bridge reads the guide's code tables from HL7's own files
([hl7_maps.py](../../python/ode_adapter/hl7_maps.py)). The guide's field tables are only web pages, so they are compared here by hand.

| Word | Meaning |
|---|---|
| **Same** | As the guide says |
| **Beyond** | The guide lacks it, or we read it differently. The number leads to [for-hl7.md](for-hl7.md), with a draft of the issue for HL7 |
| **Ours** | A choice for referrals, with the reason. Nothing for HL7 |
| **In words** | Carried as text, or named in a loss note. The whole document is always attached |
| **Not yet** | The guide maps it, and we should. Issue [93](https://github.com/lp-digitalhealth/ode-360x-adapter/issues/93), second part |

## Patient ([CF-patient](https://hl7.org/fhir/us/ccda/en/CF-patient.html))

| C-CDA | The guide says | The bridge | |
|---|---|---|---|
| `id` | `identifier` | the same. Never a social security number | Ours: a dentist does not need that number |
| `addr` | `address`, with `use` and period | the same, every address | Same |
| `telecom` | `telecom`, with `use` | the same. A number without `tel:` is a phone | Beyond: CDA-3, CDA-5 |
| `name` | `name`, with `use` and period | the same, every name. The first one is compared with the order | Same |
| `administrativeGenderCode` | `gender`; any code not in the table is `unknown` | the same | Same |
| `birthTime` | `birthDate` | the same. An hour is not carried | Same |
| `raceCode`, `ethnicGroupCode` and their `sdtc` forms | US Core race and ethnicity | the same | Same |
| `languageCode` | `communication.language` | the same | Same |
| `preferenceInd`, `modeCode`, `proficiencyLevelCode` | `communication.preferred`, patient-proficiency | | Not yet |
| `deceasedInd`, `deceasedTime`, `maritalStatusCode`, `religiousAffiliationCode`, `birthPlace` | their own elements | | Not yet |
| `guardian` | `contact` | | Not yet |
| `providerOrganization` | `managingOrganization` | | Not yet |

## People and organizations ([CF-participations](https://hl7.org/fhir/us/ccda/en/CF-participations.html))

| C-CDA | The guide says | The bridge | |
|---|---|---|---|
| The author, and the recipient | Practitioner, PractitionerRole, Organization | the same. An NPI only if its check digit is right | Same |
| `addr`, `telecom` | `address`, `telecom` | the same. Of an organization, never with use `home` | Beyond: CDA-4 |
| Who wrote an entry | `recorder` or `requester`, and Provenance | the same. Provenance is for the document, not for each entry | Ours: one Provenance for each author of a document |
| `confidentialityCode` | no page maps it to `meta.security` | | Not yet |

## Problems ([CF-problems](https://hl7.org/fhir/us/ccda/en/CF-problems.html))

| C-CDA | The guide says | The bridge | |
|---|---|---|---|
| The section's code | `category` | `problem-list-item`: only the Problems section is read | Same |
| Concern `statusCode` | `clinicalStatus`, only if there is no Problem Status | the same | Same |
| `negationInd` | `verificationStatus` = `refuted` | the same | Same |
| `id`, `value` | `identifier`, `code` | the same | Same |
| `code` (the kind of problem) | `category` | | Not yet |
| `effectiveTime/low` | `onsetDateTime` | the same | Same |
| `effectiveTime/high` | `abatementDateTime`; unknown (`UNK`): data-absent-reason | the same | Same |
| `author`, `author/time` | `recorder`: the last; `recordedDate`: the first | the same | Same |
| Problem Status | `clinicalStatus` | the same | Same |
| Comment | `note` | the same | Same |
| Date of Diagnosis, Age at onset, supporting observations | `assertedDate`, `onsetAge`, `evidence` | a loss note | Not yet |

## Allergies ([CF-allergies](https://hl7.org/fhir/us/ccda/en/CF-allergies.html))

| C-CDA | The guide says | The bridge | |
|---|---|---|---|
| Concern `statusCode`, Allergy Status | `clinicalStatus` | the same | Same |
| `id`, `author`, `author/time`, Comment | `identifier`, `recorder`, `recordedDate`, `note` | the same | Same |
| `effectiveTime/low` | `onsetDateTime` | the same | Same |
| `effectiveTime/high` | extension allergyintolerance-abatement | a `note` with the date | In words |
| `value` | `type` and `category` | the same | Same |
| The substance | `code` | the same | Same |
| `negationInd`, no substance | the code for "no known allergy" of that kind | the same | Same |
| `negationInd`, one substance | a code for "no allergy to" it, or the extension substanceExposureRisk | `code.text`, such as "No allergy to latex" | In words |
| Reaction, its severity, Criticality | `reaction.manifestation`, `reaction.severity`, `criticality` | the same | Same |

## Medicines ([CF-medications](https://hl7.org/fhir/us/ccda/en/CF-medications.html))

| C-CDA | The guide says | The bridge | |
|---|---|---|---|
| `moodCode` | `intent`: `INT` is `order`, `EVN` is `plan` | the same. `EVN` is also on the list of what the patient takes | Beyond: CDA-7 |
| `negationInd` | `doNotPerform` = true | no MedicationRequest, and a loss note "not taken" | Beyond: CDA-8 |
| `statusCode` | `status` | the same, with four codes more | Beyond: CDA-1 |
| `id`, `author`, `author/time`, Comment | `identifier`, `requester`, `authoredOn`, `note` | the same. A listed drug (`EVN`) has a `recorder` and no `requester` | Ours: who lists a drug did not always prescribe it |
| `effectiveTime` | `timing`: period, frequency, event | the same. An offset in a loss note | Same |
| `routeCode`, `doseQuantity` | `route`, `doseAndRate` | the same | Same |
| The drug's code | `medicationCodeableConcept` | the same | Same |
| Indication, free text directions, instruction, `precondition` | `reasonCode`, `text`, `patientInstruction`, `asNeeded[x]` | the same | Same |
| `rateQuantity`, `maxDoseQuantity`, `approachSiteCode`, `administrationUnitCode`, drug vehicle | their own elements | a loss note | Not yet |
| Supply order, manufacturer | `dispenseRequest`, `Medication.manufacturer` | a loss note, or not read | Not yet |

## Procedures ([CF-procedures](https://hl7.org/fhir/us/ccda/en/CF-procedures.html)), in the answer to a referral

| C-CDA | The guide says | The bridge | |
|---|---|---|---|
| `negationInd` | `status` = `not-done` | the same | Same |
| `statusCode` | `status` | the same, with two codes more. Any other: `unknown`. `nullified`: not carried | Beyond: CDA-2 |
| `moodCode` other than `EVN` | nothing | not carried as a procedure: it has not happened | Beyond: CDA-9 |
| `id`, `code`, `targetSiteCode` | `identifier`, `code`, `bodySite` | the same | Same |
| `effectiveTime` | `performed[x]`; without one: data-absent-reason | the same | Same |
| `author`, `performer`, place, Indication, Comment | their own elements | | Not yet |
| The section in a referral | Procedure | text in `ServiceRequest.note`, and a loss note | Not yet |

## Results ([CF-results](https://hl7.org/fhir/us/ccda/en/CF-results.html)), in the answer to a referral

| C-CDA | The guide says | The bridge | |
|---|---|---|---|
| `statusCode` | `status` | the same. Any other: `unknown`. `nullified`: not carried | Same |
| `id`, `code`, `effectiveTime` | `identifier`, `code`, `effective[x]` | the same | Same |
| `value` | `value[x]` by its type | the same. A file (`ED`) goes to ARex. What is no number stays the sender's words | Same |
| `interpretationCode`, `methodCode`, `targetSiteCode` | `interpretation`, `method`, `bodySite` | the same | Same |
| The organizer | DiagnosticReport | | Not yet |
| Category, specimen, reference range, `author` | their own elements | | Not yet |
| The section in a referral | Observation, DiagnosticReport | text in `ServiceRequest.note`, and a loss note | Not yet |

## What else the guide maps

| The guide's page | The bridge | |
|---|---|---|
| Vital signs, social history, immunizations, encounters | text in `ServiceRequest.note`, and a loss note | Not yet |
| Notes (Note Activity) | text in `ServiceRequest.note` | Not yet |

## What a referral needs and the guide does not map

| C-CDA | The bridge | |
|---|---|---|
| Reason for Referral (42349-1) | `ServiceRequest.reasonCode`, in the sender's words | Beyond: CDA-11 |
| Patient Referral Act | the number of the referral, and that it is a request | Beyond: CDA-11 |
| Plan of Treatment (18776-5) | planned procedures as the service that is asked for, else text | Beyond: CDA-11 |
| Payers (48768-6) | Coverage, when the lines are those of this bridge, else text | Beyond: CDA-11 |
| Assessment and Plan (51847-2), in the answer | ClinicalImpression and CarePlan, in words | Beyond: CDA-11 |

## The other way: FHIR to C-CDA

| FHIR | The guide says | The bridge | |
|---|---|---|---|
| `Patient.gender` | `administrativeGenderCode`; nothing for `unknown` | the same. `unknown` or none: `nullFlavor="UNK"` | Beyond: CDA-6 |
| Condition, MedicationRequest, AllergyIntolerance, Procedure | entries by HL7's pages FC-… | sections with words, and simple entries | Not yet |
