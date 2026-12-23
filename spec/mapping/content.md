# C-CDA ⟷ FHIR content mapping

Documents map onto C-CDA on FHIR document profiles, then decompose into US Core +
ODE resources. Reuse the published C-CDA ⟷ US Core mappings.

| Document (transaction) | C-CDA on FHIR profile | Decomposes to |
|---|---|---|
| Referral Request `PCC-55` | Referral Note (57133-1) | ServiceRequest + Task + Patient, Practitioner, PractitionerRole, Organization + Coverage + Condition + MedicationRequest + AllergyIntolerance + DocumentReference (the original) |
| Interim Note `PCC-59` | Consultation Note (11488-4) | interim Observation/Procedure/narrative |
| Referral Outcome `PCC-57` | Consultation Note (11488-4) | ClinicalImpression + Procedure + CarePlan |

| C-CDA section (LOINC) | FHIR resource |
|---|---|
| Problems (11450-4) | Condition |
| Medications (10160-0) | MedicationRequest (RxNorm) — the current medication list; rides in `ServiceRequest.supportingInfo` / `Task.input` |
| Allergies (48765-2) | AllergyIntolerance |
| Results (30954-2) | Observation / DiagnosticReport |
| Procedures (47519-4) | Procedure |
| Reason for referral (42349-1) | ServiceRequest.reasonCode |
| Plan of treatment (18776-5) | CarePlan / ServiceRequest |

## Referral request (PCC-55), as built

Python: `python/ode_adapter/request_to_fhir.py`. Tested with the reference messages in
`ohia-test-data`, `2026-CMS-Connectathon/360x/uc08-kidney/`.

**Three rules**

1. The original document is always attached, byte for byte, as a `DocumentReference`
   (`ode-referral-documentreference`), on the ServiceRequest and on the Task.
2. A code is written only if the sender sent it. One exception: a negated "allergy to drug" with no
   substance becomes "No known drug allergy", as HL7's C-CDA to FHIR map says.
3. What has no structured place is listed in the loss notes and in `Task.note`.

**What the forms become**

| What arrives | Problems, medications, allergies | Marked |
|---|---|---|
| C-CDA with coded entries | coded, with the sender's words in `text` | |
| C-CDA with text in its sections | `text` only, one resource for each line | "no code" in `note`, and in the loss notes |
| C-CDA around a text block or a PDF | none; the text goes to `ServiceRequest.note`, a PDF is attached and not read | "Not standard 360X" |
| A plain letter or PDF beside the order | the same | "Not standard 360X" |

**Where the main facts go**

| From | To |
|---|---|
| Referral number (ORC-2) | `identifier` `urn:ohia:referral-id` on ServiceRequest and Task, and again with the sender's own OID |
| Requested service, no code sent | `ServiceRequest.code.text` |
| Reason for referral | `ServiceRequest.reasonCode` |
| "Seen by" date (TQ1-8) | `ServiceRequest.occurrencePeriod.end` |
| Priority | `ServiceRequest.priority`, only if it was sent as a code |
| Insurance (IN1) | Coverage in `ServiceRequest.insurance` |
| Any other section | `ServiceRequest.note`, under the section's title |
| Name the sender gave a code | `text`, or a `note` if the text says something else. Not `coding.display`: that is for the code system's own name |

Billing rail and the Medicare linkage never travel in 360X. The bridge says so in the loss notes and
does not fill them in.
