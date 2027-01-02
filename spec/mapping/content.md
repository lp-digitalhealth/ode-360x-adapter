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
| A C-CDA alone, without an order | as above, by the kind of C-CDA | "came as a document alone", and no date to be seen by |
| An HL7 v2 message alone, without a document | none; notes, diagnoses and segments about care (such as `OBX`, `RXO`) go to `ServiceRequest.note`; an allergy (`AL1`) also as `text` only | "came as an HL7 v2 order alone", and no list was sent |

**A C-CDA without an order** (`python/ode_adapter/document_request.py`). Only a new referral can come this way: the document is a Referral Note (57133-1) or has a
Patient Referral Act (`2.16.840.1.113883.10.20.22.4.140`) under Reason for Referral that is a request and still open, and it is not a consultation note. The template or the code says what kind of note it is. The referral's number is the act's `id`; else the document's `setId`; else its `id`.
Requester and performer come from the first `author` who is a person (else the first with an organization) and the first `informationRecipient` who does not only get a copy.

**More than one C-CDA in a package**

All are read, if they are about the same patient. Otherwise the package is refused.

| What | How |
|---|---|
| Which one is the referral note | The newest C-CDA whose code is `Referral note` (57133-1), else the first with sections. It says what is asked, who asks and why |
| Problems, medications, allergies | From every note. Each says in `note` which note it is from: title, day and place in the package |
| The same drug, problem or allergy in two notes | Carried once if both notes say exactly the same, and it names both. With any difference, both stay and a loss note says so |
| "No known allergies" in one note, an allergy in another | Both are carried, and a loss note asks to check |
| The reason and other sections of a further note | `ServiceRequest.note`, with the name of the note |
| Medication lists | One `List` for each note, with that note's date. Whether a drug is over is judged by the newest note's date |
| A note that is older than the newest one | A loss note says so, and names what only that note gives as current |
| Problems of a further note | `ServiceRequest.supportingInfo`, not `reasonReference` |
| Another address, phone or language of the patient in a further note | A loss note. The referral note's is carried |
| Who wrote it, and when | Each `DocumentReference` has its own author and date. Each author has a Provenance for the facts of that note |
| A letter, PDF or image beside the notes | Attached for a person to read. A letter's text is also in `ServiceRequest.note` |

**Where the main facts go**

Field by field, beside HL7's guides: the order in [v2-to-fhir.md](v2-to-fhir.md), the document in [ccda-to-fhir.md](ccda-to-fhir.md).
The code tables are HL7's own files. What we request from the guides' authors, and where we knowingly do something else: [for-the-authors.md](for-the-authors.md).

| From | To |
|---|---|
| Referral number (ORC-2) | `identifier` `urn:ohia:referral-id` on ServiceRequest and Task, and again with the sender's own OID |
| Requested service, no code sent | `ServiceRequest.code.text` |
| Reason for referral | `ServiceRequest.reasonCode` |
| "Seen by" date (TQ1-8) | `ServiceRequest.occurrencePeriod.end` |
| A date that is not in HL7's form (TQ1-8, ORC-9, PID-7, IN1-12, 13, 18) | ISO's form (`2026-12-25`), or as people in the US write it, month first: `12-25-2026`, `1/5/2027`, `12/25/26`, `Friday, December 25, 2026`, `Dec. 25, 2026`. A loss note shows both forms, and says so if the weekday does not fit. A date of birth needs a year of four digits. A date of birth or of coverage can be a year or a month, as in HL7 v2. What is still no date is quoted, never guessed |
| Priority flag in the order (TQ1-9) | `ServiceRequest.note`, as written, and a loss note. Never a priority: in 360X the date tells how urgent it is |
| First date, condition or instruction in the order (TQ1-7, 10, 11) | `ServiceRequest.note`, as written, and a loss note |
| Priority in the note, as a code or in words | `ServiceRequest.reasonCode`, as written, and a loss note. Never a priority, as in the order |
| Time of the order (ORC-9) | `ServiceRequest.authoredOn`. Without it: the time of the note, else of the message |
| Language (PID-15) | `Patient.communication.language`, if the note has none. A code only if the sender names ISO 639 and the code is one of the usual ones. If it differs from the note: a loss note |
| Race, ethnicity, birth sex, if sent | US Core's extensions on Patient. A code only from the CDC's list, else the words. "No information" is not carried. If the order or a further note differs: a loss note |
| Who wrote, sent and converted it | `Provenance.agent` (US Core provenance) |
| Insurance (IN1) | Coverage in `ServiceRequest.insurance` |
| Insured person, if not the patient (IN1-16, 18) | RelatedPerson, as `Coverage.subscriber` |
| Relationship (IN1-17: the insured person to the patient) | `RelatedPerson.relationship` as written; `Coverage.relationship` the other way round (patient to insured person). "Child" stays text: senders use it both ways |
| Any other section | `ServiceRequest.note`, under the section's title |
| Name the sender gave a code | `text`, or a `note` if the text says something else. Not `coding.display`: that is for the code system's own name |

**Is it a present fact?** A wrong answer here is a clinical one.

| What the sender says | What the bridge writes |
|---|---|
| A problem with an end date, an end date "unknown" (`nullFlavor="UNK"`), or a Problem Status entry | `resolved`, `inactive`, `remission` or `recurrence`; the date if it is known |
| A drug with an end date in the past, or a status of completed, aborted or suspended | `completed`, `stopped` or `on-hold`; one that is over is not on the medication list |
| An allergy with an end date, or an Allergy Status entry | `resolved` or `inactive` |
| A record that is `nullified` | not carried, and reported |
| A drug whose record is `completed` | with an end date still to come: `active`. Without one: `completed`, not on the medication list. Both ask to check: HL7's guide says that it can mean "the prescription is written" |
| A drug with another status that the bridge does not know, such as `obsolete` | `unknown`, still on the medication list, and a loss note that asks to check |
| No status entry, and the concern around the entry is completed, aborted or suspended | `inactive`, and a loss note that asks to check |
| `negationInd` (`true` or `1`) | a problem: `refuted`, and not a reason for the referral; a drug: not listed; an allergy: "No allergy to ..." |
| An entry that points to one cell of a table | the whole row goes in the `note` of that resource |
| The entry says active and its text says "stopped" or "resolved" | active, as coded, and a loss note that asks to check |
| A line of plain text with "resolved", "denies", "ruled out", "history of" and the like | no resource: only the note, and a loss note |

**Details beside the main fact**, from HL7's *C-CDA on FHIR* guide, 2.0.0:

| In the entry | In FHIR |
|---|---|
| Number of the entry | `identifier` |
| Severity (`SEV`) | `reaction.severity`, one `reaction` for each. The allergy's own severity goes to a reaction that has none. If the two differ, or FHIR has no code, or there is no reaction: `note` |
| Criticality (82606-5); allergy to a drug or a food | `criticality`; `type` and `category` |
| Directions for a drug (76662-6); instructions; "as needed"; what it is for (`RSON`) | `dosageInstruction.text`, `.patientInstruction`, `.asNeeded[x]`; `reasonCode` |
| Dose or period as a range; bedtime, before meals and the like; one single time | `doseRange`, `periodMax`, `timing.repeat.when`, `timing.event` |
| Part of the body; left or right | `bodySite` for a problem; a side is a `note` |
| Comment (48767-8), anywhere in the entry | `note` |
| A priority, health status or age at onset | no resource of its own; reported |
| A detail that is negated | not carried, and reported as denied |
| Who recorded it, and when | `recorder` (the last author) and `recordedDate` (the first time) |
| The same, on a drug | On a prescription (`moodCode="INT"`): `requester` and `authoredOn`. On a list of what the patient takes: `recorder` and a `note`. **Here we differ from the guide on purpose:** who wrote a list need not have prescribed the drug |
| The author of the one supply order inside a drug on a list | `requester` and `authoredOn`: here the sender does say who prescribed it. Needs an NPI and a name. Several orders, or one that was stopped or withdrawn: a loss note |
| The practice's own NPI, on the author's organization | `Organization.identifier`. A wrong check digit: a loss note |
| Anything else inside an entry | in the original only, and named in the loss notes |

**When a person has to compare.** A note that begins with "Check the patient" is written on the Task, the Appointment (`comment`),
the Communication or the DocumentReference (`description`): for a letter, a PDF, an image or another file; another first name;
another family name or sex that is not refused; an answer to an unknown referral; no number in common, and no name or date of
birth to compare; a corrected referral with another date of birth and the same number. Also there: a document in an answer that
is not carried over. If a message writes nothing else, a Communication is written for it. These notes have the author
`360X bridge`, and are not sent on to the doctor. The Communication is not written again when the same message comes again.

**When the bridge refuses (422)**

- Two patients in one message; an order, a document, an answer or a later message about a different patient. Different means:
  another date of birth, or another number from the same authority; or another family name or sex, if no number is the same.
  In an answer or a later message a new family name is told and not refused, if the whole date of birth and the first name
  (not an initial) are the same, and the sex does not differ.
  A number that the message gives beside the referral's own is the same patient's. A social security number is compared by its
  digits, and only if it is whole and can exist (not 999-99-9999).
  Accents and capitals do not count. An answer's document is compared with its message and with the referral.
- A corrected referral with the same referral number and another patient number.
- An answer from the dental side that names another practice than the one that sent the referral, or none if two use the same
  number. A practice is named by who gave the referral number (`ORC-2`). If only one practice uses the number, its OID or name
  in `MSH-4`, or the OID directly above who gave the number, is as good, and an OID of the dental side itself names nobody.
- A new request for a referral that is already accepted or being cancelled. The same message again
  is answered with `already_received`, and nothing is written.

**Not read:** the envelope's own fields (MSH), beyond who sends, who receives and when. HL7 v2 segments other than MSH, PID, IN1, ORC, TQ1, OBR, NTE, DG1 and AL1 (reported by name), and other
fields in these (reported word for word).

Billing rail and the Medicare linkage never travel in 360X. The bridge says so in the loss notes and
does not fill them in.
