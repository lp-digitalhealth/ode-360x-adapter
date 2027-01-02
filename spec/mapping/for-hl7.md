# What we could report to HL7

Where the bridge goes beyond HL7's two mapping guides, or reads them differently, because of something in the guide itself. Each entry is the draft
of one issue. **None has been sent.** What is only our own choice for referrals is in [ccda-to-fhir.md](ccda-to-fhir.md) and [v2-to-fhir.md](v2-to-fhir.md).

| Guide | Version | Project |
|---|---|---|
| C-CDA on FHIR | 2.0.0 | [HL7/ccda-on-fhir](https://github.com/HL7/ccda-on-fhir), Cross-Group Projects work group |
| HL7 v2 to FHIR | 1.0.0 | [HL7/v2-to-fhir](https://github.com/HL7/v2-to-fhir), Orders and Observations work group |

**Before one is sent:** look at the newest working version of the guide, and at the issues that are already open. HL7 may have repaired it. HL7 also
takes change requests in its own system (Jira), so ask the work group which way it prefers.

**Kind:** *Gap*: the guide has nothing. *Fault*: we think it is wrong. *Question*: it can be read in two ways.

## C-CDA on FHIR

### CDA-1. Medication status: four codes without a target (Gap)
- **The guide:** `CF-MedicationStatus` has `active`, `suspended`, `aborted`, `completed`, `nullified`.
- **The bridge:** also `held` → `on-hold`, `cancelled` → `cancelled`, `new` and `normal` → `active`. Any other is `unknown`, and a loss note asks to check.
- **To ask:** Add them, or say what a converter does with a status that is not in the table. C-CDA's own value set may not allow these four: look first.

### CDA-2. Procedure status: no target for `held` and `suspended` (Gap)
- **The guide:** `CF-ProcedureStatus` has `aborted`, `active`, `cancelled`, `completed`.
- **The bridge:** also `held` and `suspended` → `on-hold`. Any other is `unknown`. `nullified` is not carried, because the sender withdrew it.
- **To ask:** As CDA-1, and add `nullified` → `entered-in-error`, as for medicines.

### CDA-3. Telecom: `https` and `sms` (Gap)
- **The guide:** `CF-TelecomType` has `http`, and not `https`. Its row for `sms` has a comment and no source code, so that a program can not use it.
- **The bridge:** `https` → `url`, `sms` → `sms`.
- **To ask:** Add `https`, and give the `sms` row its code.

### CDA-4. An organization with use "home" (Fault)
- **The guide:** The example on the page Patient has `<addr use="H">` under `providerOrganization`, and the table turns `H` into `home`. FHIR refuses
  that for an Organization, for an address (rule org-2) and for a phone (org-3).
- **The bridge:** leaves `use` out for an organization when it would be `home`.
- **To ask:** Say so on the page Participation, and change the example.

### CDA-5. A phone number without `tel:` (Gap)
- **The guide:** decides the `system` by the scheme. Nothing is said about a value without one, which real documents have.
- **The bridge:** takes it as a phone.
- **To ask:** Say what to do.

### CDA-6. Gender `unknown` from FHIR (Gap)
- **The guide:** `FC-AdministrativeGender` has `male`, `female`, `other`. FHIR's `unknown` has no target. The other way, every unknown code becomes `unknown`.
- **The bridge:** writes `administrativeGenderCode nullFlavor="UNK"`.
- **To ask:** Say that `unknown` is a nullFlavor, and which one.

### CDA-7. Medicines the patient takes (`moodCode="EVN"`) (Question)
- **The guide:** the page maps `INT`, and says that there was no agreement about histories of use. It asks for experience.
- **The bridge:** `EVN` → MedicationRequest with `intent` = `plan` and `reportedBoolean` = true. What the patient takes now is also in one `List`, so that a
  dentist sees the current medicines and not the old ones.
- **To ask:** Offer this as an example from a referral.

### CDA-8. `negationInd` on a medicine (Question)
- **The guide:** `negationInd` → `doNotPerform` = true.
- **Our concern:** In a list of what a patient takes, the negation says "does not take it". `doNotPerform` says "must not be given it". For blood thinners the
  difference matters.
- **The bridge:** no MedicationRequest. A loss note says that it is not taken.
- **To ask:** Limit `doNotPerform` to `moodCode="INT"`, and say what to do with `EVN`.

### CDA-9. A planned procedure (Gap)
- **The guide:** the page Procedures does not speak of `moodCode`. Its examples are `EVN`.
- **The bridge:** carries only `EVN` as a Procedure. Another mood has not happened, and stays in the document.
- **To ask:** Say that the page is for `EVN`, and where `INT` or `RQO` goes, such as ServiceRequest.

### CDA-10. A legal name is "usual" in one guide and "official" in the other (Question)
- **The guides:** C-CDA's `L` → `usual`. HL7 v2's `L` → `official`.
- **The bridge:** follows each guide, so that the same name can have a different `use`. Nothing in the bridge depends on it.
- **To ask:** Both groups: is this meant?

### CDA-11. What a referral needs (Gap)
- **The guide:** has no page for Reason for Referral, Patient Referral Act, Plan of Treatment, Payers, or Assessment and Plan.
- **The bridge:** see the table "What a referral needs and the guide does not map" in [ccda-to-fhir.md](ccda-to-fhir.md).
- **To ask:** Offer our tables as a start for pages on ServiceRequest and Coverage.

## HL7 v2 to FHIR

### V2-1. A cell phone has a use and no system (Gap)
- **The guide:** table 0202 turns `CP` into the use `mobile`. No row says that the system is `phone`.
- **The bridge:** `CP` → system `phone`, use `mobile`.
- **To ask:** Add the system. FHIR wants one wherever there is a value (rule cpt-2).

### V2-2. The relationship of the insured person is turned round (Fault)
- **The guide:** `IN1-17` → `Coverage.relationship`, by table 0063. `IN1-17` says what the insured person is to the patient. `Coverage.relationship` says what
  the patient is to the insured person. A mother's insurance for her child becomes "mother" where FHIR wants "child".
- **The bridge:** `Coverage.relationship` the other way round, from FHIR's own codes, and the code of table 0063 on `RelatedPerson.relationship`.
- **To ask:** Map `IN1-17` to `RelatedPerson.relationship`, and turn it round for `Coverage`.

### V2-3. Coverage: the numbers that a US payer needs (Gap)
- **The guide:** has nothing for `IN1-3` (payer's number), `IN1-8` and `IN1-9` (group), `IN1-36` (policy number). `IN1-49` goes to an extension from FHIR R5,
  although R4 has `Coverage.subscriberId`.
- **The bridge:** payer's `Organization.identifier`, `Coverage.class` of type group, `Coverage.subscriberId` and an identifier of type `MB`.
- **To ask:** Add these targets.

### V2-4. One visit as a Timing (Question)
- **The guide:** `TQ1-7` and `TQ1-8` → `occurrenceTiming.repeat.boundsPeriod`.
- **The bridge:** `TQ1-8` → `occurrencePeriod.end`. A Timing is for something that repeats, and a referral asks for one visit before a day.
- **To ask:** Use `occurrencePeriod` when `TQ1` has no repeat pattern.

### V2-5. The condition in `TQ1-10` (Gap)
- **The guide:** has no target.
- **The bridge:** `ServiceRequest.note`, and a loss note.
- **To ask:** Map it to `note`, as `TQ1-11`.

### V2-6. Race and ethnicity (Gap)
- **The guide:** has no target for `PID-10` and `PID-22`. It is an international guide.
- **The bridge:** the extensions of US Core.
- **To ask:** Name US Core's extensions as the place for the US.

### V2-7. The status of an allergy has no code table (Gap)
- **The guide:** `IAM-17` → `clinicalStatus`, without saying how the codes of table 0438 become `active`, `inactive` or `resolved`. Codes such as `U`
  (unconfirmed) or `E` (erroneous) belong to `verificationStatus`.
- **The bridge:** reads table 0438. Whatever is not known to be over is shown as an allergy, and a doubt goes to `verificationStatus`.
- **To ask:** Add a table from 0438 to both statuses.
