# Changelog

## Next version

### The mapping comes from HL7's own files (#92, #93)
- **New:** the bridge reads its code tables from the files of HL7's two guides, *C-CDA on FHIR* 2.0.0 and *v2-to-FHIR* 1.0.0. They lie unchanged in `ode_adapter/hl7/`.
- **New:** `spec/mapping/ccda-to-fhir.md` compares the bridge with the guide field by field, and `for-the-authors.md` has our requests to the guides' authors, and where we knowingly do something else.
- **Fixed, in the answer to a referral:** a coded procedure that was cancelled, stopped or not done was written as `completed`, and a result that is not final
  as `final`. Both now have the sender's status, date and number. One that is only planned, or that the sender withdrew, stays in the document.
- **Changed:** sex `UN` is `other`, not `unknown`. Every address, name and phone of the patient is carried, with its use and dates; pagers and web addresses too.
  An address that is marked confidential is not carried any more, and a loss note says so. A prescription in a list of medicines (`moodCode="INT"`) has the intent `order`. A problem that ended on an unknown day says so. One that is called active and has an end date is `inactive`, not `resolved`.
- **New:** an allergy in an `IAM` segment beside a document is quoted in the note. Before, only the name of the segment was told.
- **Changed, in the C-CDA that the bridge writes:** an unknown sex is sent as unknown (`NI`), not as `UN`.

### An HL7 v2 message alone (#88)
- **New:** the bridge takes the HL7 v2 message itself, without a package or a document. The dentist is told that no list of medications, allergies or
  health problems was sent, and that this does not mean there are none.
- A package whose document is missing is still refused: a document that got lost is not a message alone.
- The full package can follow with the same number, and replaces the message alone. The other way round is refused, because the document would be lost.
- An allergy that only such an order names becomes an `AllergyIntolerance` in words, so that it is seen as one.
- **Changed for every v2 message:** one that is not UTF-8 is read as `MSH-18` says. Without `MSH-18` it is read as Windows writes it, and in a new referral a note says so.

### The practice collects the dentist's answer (#85)
- **New:** the transport `mailbox`, for tests. The bridge keeps each message for the practice, and hands it out with the token at
  `GET /360x/outbox/{number}`. The messages are deleted with the record of their referral.

### A C-CDA without a v2 message (#82)
- **New:** the bridge takes a referral that is a C-CDA alone: the file itself, or a package that holds only documents. The number, the patient
  and the practices are read from the document. It makes up no date to be seen by, and tells the dentist that there was no order.
- A document that does not ask for a referral is refused without its message, and a consultation note always.
- A document alone can not replace a referral that came with an order, or one that the dentist placed.
- A package whose v2 message is empty, or has another type in `METADATA.XML`, is still refused: a message that got lost is not a document alone.
- **Changed for every C-CDA:** an `id` with a `nullFlavor` (it says that the number is unknown) is not used as a number any more.

### A note in plain words
- **Changed:** the note that stands in every referral no longer speaks of a "billing rail" and an "inextricable linkage". It says that the
  360X format cannot tell which benefit pays, or whether the dental care is tied to a covered medical treatment.

## 1.0.1

### The tester proves that a bridge works (#78)
- **New:** the usage guide has the commands of OHIA's tester. It sends a referral in five forms, the dentist's answers, a cancellation, and
  messages that must be refused, and it says pass or fail for each step.
- **Build:** the same commands run on every change, on Windows, macOS and Linux and with Docker. A change that breaks a step stops the build.

### The FHIR of an answer that comes in (#76)
HL7's validator now also checks what the bridge writes from an answer, a result or a cancellation. In 1.0.0 it had the first four of these faults:
- **Fixed:** a visit without an end time says that the time is not known. FHIR allows both times or neither. No time is made up.
- **Fixed:** the status of a referral has the names of the ODE guide, for example "Accepted". It was "Accepted by fulfiller". The codes are the same.
- **Fixed:** the note of a result has the LOINC name "Consult note". "Consultation Note" stands beside it, as text.
- **Fixed:** a request to cancel a referral that the bridge does not know names the referral by its number. It named nothing.
- **Fixed:** in the summary of a result, a space stands between two items. The sentences ran together.

## 1.0.0

The first release with a number. The Python package said 0.1.0 until now, whatever it held. What this version can not do yet
is in [ARCHITECTURE.md](ARCHITECTURE.md#10-known-limits).

### One download (#72)
- **New:** the bridge is a download: a Python package, and a container image for each of two kinds of processor. They are on the
  repository's [releases](https://github.com/lp-digitalhealth/ode-360x-adapter/releases). Git and the source code are no longer needed.
- **New:** the usage guide says who proves that the bridge works after a change, how a team proposes a change, and when OHIA runs a
  bridge for the teams.
- **Changed:** the version stands in one place, `ode_adapter/__init__.py`. A running bridge shows it at `/docs`.
- **Build:** the files are made once. The guide's commands run on those files, now also with Docker, and the same files go into the release.
- What the bridge does with a message did not change.

### The usage guide on Windows and macOS (#69)
- **New:** every build runs the Python commands of `docs/ONBOARDING.md` as written, on Windows (PowerShell 5.1 and 7), macOS and
  Linux (`python/tools/try_guide.py`). All of them worked; no command had to change.

### The FHIR of the dentist's own referral (#66)
- **Fixed:** the FHIR of a referral that the dentist places passes HL7's validator against the ODE guide. The demo page's
  referral had 19 errors. The referral has its category, a practice is `active`, a diagnosis is on the problem list, and the member number
  has no example address.
- **Changed:** a medicine is what the patient takes, as reported (`intent: plan`). It was an order, without a prescriber.
- **Changed:** a provider's name is sent as written. Its parts are not guessed: `family` and `given` are new in `/ode/referral`, and a loss
  note asks for them.
- **Changed:** a number that is not a valid NPI is not in the FHIR, with a loss note. The message to the doctor still has it.
- **Changed:** the words of the dentist are the `text` of a code, not its `display`, as in a referral that comes in.
- **Changed:** insurance without a payer is not a `Coverage`, with a loss note. It is still in the note to the doctor.
- **Changed:** a dentist's referral to a dentist does not claim the guide's profile, which requires the tooth: the intake has no field for it.
- **Demo page:** NPIs from `ohia-test-data`, with their names. Three medicines had the code of another drug or product.
  The dentist's finding is text, without an ICD-10-CM code.
- **Build:** HL7's validator also checks this FHIR: the demo page's own example, and four made-up referrals.
- **Packaging:** the licence is an SPDX expression. The build needs setuptools 77.0.3 or later.

### A real FHIR server (#61)
- **Fixed:** with HAPI, a later change (accept, result, cancel) now reaches the referral on the server. The bridge did not
  read where HAPI had stored it. The same for the dentist's own referral, with every FHIR server.
- **Fixed:** the inbox (`/episodes/{id}/inbox`) shows the referral, the answers and their results. With HAPI it was empty.
  A server that fails is no longer shown as an empty inbox. It never follows another Task or a worklist, which can be about
  another patient.
- **Fixed:** a comma in a referral's or an appointment's number no longer finds, or changes, another one on the server.
- **Fixed:** if the Task was deleted from the server, the doctor's answer is still taken. A loss note says
  where the result is: the inbox does not show it.
- **Fixed:** a new note or result is added to those that the Task has. It replaced them.
- **Changed:** a corrected referral on a FHIR server names the first one in `ServiceRequest.replaces`, and the bridge closes the
  first one. An answer to the first Task is refused.
- **Changed:** a FHIR server that fails gives a `502` that says what happened, with every backend. A referral that it refuses
  gives a `422`, and nothing was stored. Both were a bare `500`.
- **New:** `/ode/referral` gives back the `task_id` (with `file` and in a dry run: `null`). A record from before this version has no address on HAPI: each answer says to
  change the status there by hand.
- **New:** the build runs the bridge against a real HAPI server.

### The dentist's own referral (#63)
- **Fixed:** a referral that the dentist places can be sent as a real package. `rendering_provider.organization_oid` in
  `/ode/referral` takes the OID of the doctor's practice.
- **Fixed:** the package is made before the FHIR is written. What is refused leaves nothing behind.
- **Changed:** there is no priority. `needed_by` is now also in `ServiceRequest.occurrencePeriod`, `Task.restriction` and the note. A
  word such as "urgent" is not sent, with a loss note. Without a date it is refused. A `needed_by` that is not a date is refused.
- **Changed:** the patient's number is under the practice's own OID (`.1`), in the FHIR and in the note. It was under an example address.
- **Changed:** the same number again must be about the same patient and go to the same practice, and is refused when the doctor has
  answered already. An answer that still has the birth date from before a correction is accepted, with a line to check.
- **New:** a loss note at once if a doctor's referral gives no OID for a practice or for its number: no answer can be packed.
- **Demo page:** "To be seen by" takes the place of "Priority".

### Whose message is this? (#64)
- **Fixed:** an answer is compared with its own document, and an answer or a later message with the referral: number, date of
  birth, name and sex. Before, only the number was compared. A corrected referral can not replace one about somebody else.
- **New:** "Check the patient" notes, where the receiver reads them, for what the bridge can not compare: a letter, a PDF, an
  image, an unknown referral, another first name. Also a line for each answer with a document that is not carried over.
- **Fixed:** if two practices use the same referral number, the one that is meant can be answered: by the Task's identifier with
  the practice's OID, or by `practice` in `/ode/appointment-event`. A Task that names another practice is refused.

### A usage guide and an architecture document (#60)
- **New:** `docs/ONBOARDING.md`, for the team that owns the bridge, a practice system that sends 360X and a dental system
  that receives FHIR. `docs/bridge.env.example` holds the settings to start with.
- **Rewritten:** `ARCHITECTURE.md`: parts, the way of each message, what is stored, installation, security, failures and decisions.
- **Corrected:** the README said that every implementation satisfies `spec/`. Only the Python bridge is maintained.
- **Known faults, now written down, not fixed:** with HAPI, later status changes and the inbox do not work (#61); a referral that the dentist
  places can not be sent as a real package (#63).

### A code of an unknown system (#56)
- **Fixed, Python:** a referral from the dental intake form labelled a diagnosis code as ICD-10-CM when it did not know the
  code's system, also SNOMED CT sent as `http://snomed.info/sct`. The same happened with services (CPT) and medications
  (RxNorm). A system is now known by its short name, its address or its OID. A code whose system is not known is not sent
  as a code: the words are sent, and a loss note names the code.
- **Changed, Python:** a code without any system is taken for ICD-10-CM (diagnosis), CPT (service) or RxNorm (medication)
  only if it is written like one, such as `K13.79`. `D7140` as a service is no longer called CPT.
- **Fixed, demo page:** the page does the same in the 360X messages that it builds.

### The guide's new version (#54)
- **Build:** the bridge's output is checked against the guide with US Core profiles for people and organizations.
- **Specification:** a medication can be a `MedicationRequest` or a `MedicationStatement`, and a receiver looks in both. Provenance
  is recommended, not required.

### Medicines in a medication list (#57)
- **Fixed, Python:** an answer that held only a medication list (`List`) left out the medicines on it, and only a loss note
  said so. The bridge now reads them from the FHIR server.
- **Python:** the doctor reads when a medicine on the list could not be read, was taken off the list or is known only by its
  name, and that a list without any medicine does not by itself say that the patient takes none. A list's own title is shown.
- A list with another code, such as medicines to avoid, is not read as medicines that the patient takes: it stays in a loss note.

### The guide's new version (#52)
- **Build:** the bridge's output is checked against the guide as merged on 2026-12-26.
- **Specification:** a dentist's diagnosis is text, kept as written. A SNOMED CT code beside it is optional. SNODENT is not
  asked for, and ICD-10-CM is not asked of a dentist for a dental diagnosis. A medical condition keeps its ICD-10-CM code.

### More for US Core (#50)
- **Python:** a practice's own NPI is carried, and the prescriber of a drug with the date, if the sender names one.
- **Python:** the name of an insurance group and the number of a plan are carried.
- **Fixed, Python:** the number of an insurance group was also given as its name.
- **Fixed, Python:** an answer about "Patient of record" or "Unknown patient" was refused as if it named another person.
- **Fixed, Python:** "Jose Munoz" was refused as another person than "José Muñoz".
- **Fixed, Python:** an answer that names its patient only as "Miller,John" or "John Miller DOB 1950-01-02" was not compared with the
  referral's patient, and was sent. It is refused now. One other word gives a loss note.
- **Build:** tests against `ohia-test-data` with the practices' NPIs.

### Answers that go back to the doctor (#48)
- **Fixed, Python:** a procedure that was not done, or was entered in error, was sent as if it was done.
- **Fixed, Python:** problems, medications, allergies, reports, orders and most findings were left out of the answer
  without a word. Every result is now one line of text with its status, date, notes and other details.
- **Fixed, Python:** a finding such as "no" or "absent" lost its value.
- **Python:** an answer about another patient than the referral's is refused. The document names the patient that the
  bridge has on record.
- **Python:** a referral that is declined without a reason gives a loss note. A code and its explanation are both sent.
- **Python:** no appointment can be booked on a cancelled or declined referral, or end before it starts.

### .NET and Java refuse 360X messages (#44)
- **Changed, .NET and Java:** both refuse every 360X message with the reason, and their READMEs say so at the top.
  The .NET host answers `501`. The Python bridge is the one to use.

### A cancellation that could not be finished (#32)
- **Fixed, Python:** if the FHIR server fails after a cancellation is confirmed, the same answer can be given again.
  The bridge then closes the Task and the ServiceRequest, and sends no second 360X message.

### Every note in a package, and the order field by field (#43)
- **Python:** every C-CDA in a package is read, not only the first. Each problem, medication and allergy says which
  note it is from. What two notes say in exactly the same way is carried once; a loss note says where they do not agree.
  An older note is named as older, and keeps its own medication list with its own date.
- **Fixed, Python:** a social security number in the order is not carried and not repeated in a loss note.
- **Python:** the middle name, the suffix, the second address line and an email in the order are carried.
- **Changed, Python:** a word such as "urgent" in a note is no longer turned into a FHIR priority. It is carried as text.
- **Python:** race, ethnicity and birth sex are carried when the sender gives them.
- **Python:** whatever an order says that the bridge does not read is in the loss notes, word for word. The number of
  a social security card or driver's license is not repeated.
- **Fixed, Python:** a second name, address or phone number in the order ran into the first ("Angela~Smith").
- **Spec:** `spec/mapping/v2-to-fhir.md` shows, for each field of the order, what HL7's guide says and what we do.
- **Build:** tests against `ohia-test-data` `84ce0df`, where no referral says "urgent".

### How long a referral is kept (#40)
- The Docker setup and the setup steps offer `ODE_ADAPTER_STORE_KEEP_DAYS`. The default stays 90 days.
- **Python:** a value that is not a number of days stops the bridge with a message that names the setting.

### The license (#39)
- The license is Apache 2.0. The `LICENSE` file said CC0, while the README and the packages said Apache 2.0.

### What an order says about time and language (#37)
- **Changed, Python:** the date to be seen by tells how urgent a referral is, as 360X says. A priority flag in the
  order (`TQ1-9`) is passed on as written, and is no longer turned into a FHIR priority.
- **Changed, Python:** the loss notes say when an order has no date to be seen by, not when it has no priority.
- **Fixed, Python:** what stands in the date field but is no date ("within 2 weeks") is quoted whole, not cut to 8
  characters. The rest of the timing (`TQ1-7`, `10`, `11`) is passed on as text.
- **Python:** the time of the order (`ORC-9`) and the language (`PID-15`) are read.
- **Python:** dates in an order are also read as people in the US write them, with the month first (`12/25/2026`,
  `1-5-27`, `Friday, December 25, 2026`). A loss note shows how each was read.
- **Fixed, Python:** a date of birth that was not in HL7's form was dropped without a word.
- **Fixed, Python:** a time that does not exist, such as 25:60, is no longer written.

### The insured person (#35)
- **Fixed, Python:** a child on a parent's insurance was written as the parent. `IN1-17` and FHIR's
  `Coverage.relationship` look from opposite sides.
- **Python:** an insured person who is not the patient is carried with name and date of birth, as HL7's *v2 to FHIR* says.
- **File output:** later files of a second practice with the same referral number carry the practice in their name.

### An audit log (#33)
- **Python:** one line for each thing the bridge did, with IDs, result and SHA-256, and no clinical content
  (`ODE_ADAPTER_AUDIT_FILE`). What can not be logged is not done.

### What the bridge keeps (#30)
- **Python:** a small record of each referral, in an SQLite file. The bridge can answer a referral after a restart.
- **Changed:** the bridge no longer keeps the message, the FHIR or the loss notes. The loss notes are in the answer
  only. `GET /episodes/{id}/inbox` reads from the FHIR server or the file; in a dry run it is empty.
- A record is deleted 90 days after its referral closes (`ODE_ADAPTER_STORE_KEEP_DAYS`).
- **Docker:** the record is in the volume `/data`.
- **Fixed:** an answer that came before its request blocked the referral, and could be matched to another practice.
  The inbox refuses a number that two practices use.
- **FHIR:** everything that carries the referral id now also says who assigned it: an `urn:oid` identifier, or
  `assigner` when the sender gives only a name. The inbox (`409`) does not show FHIR that says it together with FHIR
  that does not, such as files of an earlier version.
- A referral that the dental side places is refused, before anything is sent, if it has no number or one that
  another practice's referral has.

### Newest reference messages
- **Build:** tests against `ohia-test-data` `25d6583`, where every NPI is a safe test number.

### More of what a note says (#26)
- **Fixed (clinical), Python:** an allergy that the note marks as inactive was shown as active. An end date still to
  come was read as over when the note's time has no zone. A priority became a second diagnosis or allergy.
- **Python:** severity, criticality, directions, reason, dose ranges, timing, body site, comments, and who recorded
  an entry are carried, as HL7's *C-CDA on FHIR* 2.0.0 says. What is not read is named in the loss notes.
- A record marked `nullified` is not carried.

### Python only (documents)
- Owner decision: the bridge is Python. .NET and Java are out of scope and stay in the repository as they were.
  .NET still builds the older messages, which are not correct 360X; Java builds none.

### A sender signs in (#18)
- **Python:** `POST /360x/inbound` needs `Authorization: Bearer <token>`, the value of
  `ODE_ADAPTER_INBOUND_TOKEN`. Without that setting every push is refused.
- The demo page, the stub sender and `docker/docker-compose.yml` send it.

### Real packages in, valid ODE files out (#16)
- **Python:** `xdm-zip` reads and writes the 360X package; `POST /360x/inbound` takes
  `application/zip`. A referral request converts from any form a practice sends: coded, text
  sections, or (marked as not standard 360X) a PDF, a text block or a plain letter. The original is
  always attached, and no code is made up.
- **Fixed:** "No known drug allergies" sent as a coded negation became a drug allergy.
- **`file` backend:** one transaction Bundle for each referral.
- **Build:** HL7's FHIR validator checks these files against the ODE guide (job `fhir-output`).

### The messages follow 360X (#13)
- **Python:** the HL7 v2 messages now follow 360X Rev. 1.2. Every status is an `OSU^O51` told apart
  by ORC-1 and ORC-5; the first answer is PCC-55; the referral id carries its authority and sits in
  `SCH-26` for appointments; every message names the patient; appointments can be moved and
  cancelled and keep their id. Checked field by field against the 16 messages in `ohia-test-data`.
- **A cancellation is a request** the other side confirms: it becomes an
  `ODEReferralCancellationTask`, and nothing is cancelled before the confirmation.
- **No invented facts:** an outcome without a stated result no longer becomes "cleared"; an
  appointment without an end time, or with no time zone, is reported or refused.
- **API:** `/ode/appointment-event` takes `event` (`booked`, `moved`, `cancelled`, `no-show`) and
  needs a time with its zone; `/ode/referral` takes `needed_by`. The bridge refuses to write a
  message about a referral it has no request for.
- The demo page sends the same messages. .NET is unchanged and still sends the old ones; Java sends none.

### The build fails when a test fails (#12)
- **Build:** the three jobs no longer end in `|| true`. Python installs the `arex` extra and
  `pyjwt`, without which 33 tests broke and six test files were skipped. The Java and .NET tests
  now run.

### Profile names and ARex wording
- **Python and .NET:** the bridge no longer names `ode-dental-procedure` or
  `ode-perio-observation`. The ODE guide does not define them. The resources are unchanged.
- **ARex:** the name is *Attachment Reference Exchange*. The draft does define a signing form
  (FHIR Canonical JSON); the bridge still does not check signatures and still says so.

### ARex attachments and the `ohia-test-server` backend (#2)
- **Spec:** `spec/mapping/attachments.md` now moves attachments by ARex (draft v0.2.0)
  instead of a CDex `$submit-attachment` push; the bridge is both an ARex content
  consumer and a content server. New `spec/contract/ohia-test-server.md`; new
  `ContentFetcher` and `ContentPublisher` ports; conformance checklist and loss profile
  updated (billing rail, coverage, linkage and claims do not travel in 360X).
- **Python:** `ohia-test-server` backend, ARex client and content server, inbound media
  extraction, capability links, outbound embed-or-link. 216 tests pass.
- **Java:** ports, `generic-r4` and `ohia-test-server` backends, ARex fetcher and
  publisher. 52 tests pass. The engine is still not built.
- **.NET:** the same pieces. 237 checks pass. Engine attachment handling is not built.
- Nothing was run against the live test server; see each language's `STATUS.md`.

### Earlier changes not previously recorded here
Entries added afterwards from the git history (commits `10e5b0e`, `0d6942d`,
`567f6d1`, `3482bdb`); the test counts are the ones those commits state.
- **Symmetric / bidirectional adapter** (`10e5b0e`): dental-initiated referrals
  (`POST /ode/referral` → outbound PCC-55), reply ingestion (PCC-56/57/59/60/61) onto
  the COW `Task` / `ServiceRequest`, per-episode inbox, outbound PCC-60/61
  (`POST /ode/appointment-event`); new `cow.py` and `referral_fhir.py`.
- **ODE Native contract conformance** (`10e5b0e`): directional
  `ServiceRequest.meta.profile`, `ODEMedicationList`, `ODEReferralTask` businessStatus;
  vendored `spec/api/ode-openapi.yaml`; new `spec/mapping/360x-cow-crosswalk.md`.
- **.NET** (`10e5b0e`): engine, mappers, COW helpers, host endpoints, demo and console
  test runner (commit message: 98 checks).
- **Node demo UI** (`10e5b0e`, `0d6942d`): `node/` dual-persona harness; added as the
  `harness-ui` service in `docker/docker-compose.yml`; PowerShell run steps.
- **Docs** (`10e5b0e`, `567f6d1`): `ARCHITECTURE.md` rewritten and moved from `python/`
  to the repo root; `CHANGE_MANAGEMENT.md`, `.github/CODEOWNERS` and the pull-request
  template added.
- **Python Medplum backend** (`3482bdb`, PR #1): `medplum` FHIR backend plugin
  (`python/ode_adapter/plugins/fhir/medplum.py`) with `tests/test_medplum.py`.

## 0.2.0 — stub peer, attachments contract, docs, tests
- **Two-way stub 360X peer** (`python/tools/`): receiver core (`stub_360x_core.py`)
  + sender (`stub_360x_sender.py`) + thin FastAPI server (`stub_360x_server.py`).
  Drives the adapter from the medical side (PCC-55/58) and receives its outbound
  messages (PCC-56/57/58/59). CLI included.
- **`http` outbound transport** plugin so the adapter can POST outbound 360X to a
  receiver (the stub or a real endpoint).
- **Attachments contract** (`spec/mapping/attachments.md`): supporting images via
  embed vs. bridge-hosted capability link; the three physician/dentist cases;
  DocumentReference (provider-to-provider), DICOM/WADO-RS, security model.
- **Tests** (`python/tests/`): 45 passing — adapter recheck (26), stub receiver (10),
  stub sender (9), driven by real adapter output.
- **Docs** (`docs/`): free FHIR server comparison (`fhir-servers.md`) and a
  beginner-friendly HAPI/Firely run guide (`running-a-fhir-server.md`).

## 0.1.0 — initial drop
- Monorepo layout: `spec/` (contract), `python/` (reference), `java/` + `dotnet/`
  (skeletons), `docker/`, `wiki/`, `PROGRAM-PLAN.md`.
- `spec/` contract: ports, 360X↔Task + C-CDA↔FHIR mappings, loss profile,
  conformance checklist, UC01 + UC03 use-case specs.
- Python reference: ports-and-adapters core; PCC-55 inbound + PCC-57 outbound
  working end-to-end; plugins generic-r4/onyx and json-envelope/capture.
- Containers (HAPI + Python adapter), CI scaffold, CONTRIBUTING.
