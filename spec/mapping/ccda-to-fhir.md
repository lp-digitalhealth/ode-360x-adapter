# A C-CDA in FHIR, field by field

The guide is HL7's [C-CDA on FHIR](https://hl7.org/fhir/us/ccda/en/) 2.0.0. The bridge reads the guide's code tables from HL7's own files
([hl7_maps.py](../../python/ode_adapter/hl7_maps.py)). The guide's field tables are only web pages, so they are compared here by hand.

| Word | Meaning |
|---|---|
| **Same** | As the guide says |
| **Same, and L-…** | As the guide says. The number tells how the bridge reads a sender who breaks C-CDA: see "When a sender breaks C-CDA" |
| **Request** | The guides leave a need open. The number leads to [for-the-authors.md](for-the-authors.md), with what the bridge does meanwhile |
| **Ours** | We knowingly do something else, with the reason. All of these are in [for-the-authors.md](for-the-authors.md) |
| **In words** | Carried as text, or named in a loss note. The whole document is always attached |
| **Not yet** | The guide maps it, and we should. Issue [93](https://github.com/lp-digitalhealth/ode-360x-adapter/issues/93), second part |

## Patient ([CF-patient](https://hl7.org/fhir/us/ccda/en/CF-patient.html))

| C-CDA | The guide says | The bridge | |
|---|---|---|---|
| `id` | `identifier` | the same. Never a social security number, and not an `id` that is only a root | Ours: a dentist does not need the first; the second can be new in each document, and the bridge tells patients apart by their numbers |
| `addr` | `address`, with `use` and period | the same, every address. One marked confidential (`CONF`, for which the table has no use) is not carried, and a loss note says so | Request: R-5 |
| `telecom` | `telecom`, with `use` | the same | Same, and L-2, L-3 |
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
| The author, and the recipient | Practitioner, PractitionerRole, Organization | names and NPI, as in the guide. Other numbers, and a person's own address, are left out without a note | Not yet |
| `addr`, `telecom` | `address`, `telecom` | of an organization the same | Same, and L-4 |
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
| `effectiveTime/high` | `abatementDateTime`; unknown (`UNK`): data-absent-reason. If the sender also says active: `inactive` | the same. Without a stated status: `resolved` | Same |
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
| `moodCode` | `intent`: `INT` is `order`, `EVN` is `plan` | the same. What the patient takes now is also in one `List` | Same |
| `negationInd` | `doNotPerform` = true | no MedicationRequest, and a loss note "not taken" | Not yet: first the dentist's page must show `doNotPerform` |
| `statusCode` | `status` | the same | Same, and L-1 |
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
| `statusCode` | `status` | the same. Any other: `unknown`. `nullified`: not carried, and a loss note | Same |
| `id`, `code`, `targetSiteCode` | `identifier`, `code`, `bodySite` | the same | Same |
| `effectiveTime` | `performed[x]`; without one: data-absent-reason | the same | Same, and L-5 |
| `author`, `performer`, place, Indication, Comment | their own elements | | Not yet |
| The section in a referral | Procedure | text in `ServiceRequest.note`, and a loss note | Not yet |

## Results ([CF-results](https://hl7.org/fhir/us/ccda/en/CF-results.html)), in the answer to a referral

| C-CDA | The guide says | The bridge | |
|---|---|---|---|
| `statusCode` | `status` | the same. Any other: `unknown`. `nullified`: not carried | Same |
| `id`, `code`, `effectiveTime` | `identifier`, `code`, `effective[x]` | the same | Same |
| `value` | `value[x]` by its type; one end of a range with a comparator; units from UCUM | the same. Also `TS` and a ratio. What can not be read as its type stays the sender's words | Same |
| `interpretationCode`, `methodCode`, `targetSiteCode` | `interpretation`, `method`, `bodySite` | the same | Same |
| `value` that is a file (`ED`) | an extension from FHIR R5 | a loss note | Not yet |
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
| Reason for Referral (42349-1) | `ServiceRequest.reasonCode`, in the sender's words | Request: R-4 |
| Patient Referral Act | the number of the referral, and that it is a request | Request: R-4 |
| Plan of Treatment (18776-5) | planned procedures as the service that is asked for, else text | Request: R-4 |
| Payers (48768-6) | Coverage, when the lines are those of this bridge, else text | Request: R-4 |
| Assessment and Plan (51847-2), in the answer | ClinicalImpression and CarePlan, in words | Request: R-4 |

## When a sender breaks C-CDA

HL7's tables have the codes that C-CDA allows, and need no more. Real documents can have others. The bridge reads them as follows. This is no extension of the guide.

| | What arrives | What C-CDA says | The bridge |
|---|---|---|---|
| L-1 | A medicine with the status `held`, `cancelled`, `new` or `normal` | only `active`, `aborted`, `completed`, `nullified`, `suspended` | `on-hold`, `cancelled`, `active`, `active`. Any other: `unknown`, and a loss note |
| L-2 | `https:` or `sms:` in a `telecom` | the prefix is from HL7's list | `url`; `sms`, as the guide's comment says |
| L-3 | A `telecom` without a prefix | the value is an address with its prefix | a phone; with `@` an email; with `www.` a web address |
| L-4 | An organization with a home address or phone | | without `use`: FHIR refuses "home" there (org-2, org-3) |
| L-5 | A procedure among the procedures with another `moodCode` than `EVN` | it is always `EVN` | not carried as done, and a loss note |

## The other way: FHIR to C-CDA

| FHIR | The guide says | The bridge | |
|---|---|---|---|
| `Patient.gender` | `administrativeGenderCode`; `unknown` is the nullFlavor `NI` | the same | Same |
| Condition, MedicationRequest, AllergyIntolerance, Procedure | entries by HL7's pages FC-… | sections with words, and simple entries | Not yet |
