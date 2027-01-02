# Architecture of the 360X bridge

For architects and developers who take the bridge, run it, or change it. To install and use it, read [docs/ONBOARDING.md](docs/ONBOARDING.md).

**In short.** The bridge is one small, stateful process at the edge of a dental system. It translates between IHE 360X (HL7 v2 and C-CDA in an XDM package) and FHIR R4, for the whole life of a referral. It passes clinical data on and does not keep it. FHIR servers, package formats and ways of sending are plugins behind five ports.

**Scope.** This describes the Python bridge in `python/`, the only one that is maintained (owner decision, December 2026). `dotnet/` and `java/` are kept as they were, and refuse every 360X message. Checked against the code on 2026-12-26.

| Section | Question |
|---|---|
| [1](#1-context) | What is around the bridge? |
| [2](#2-parts) | What is it made of? |
| [3](#3-the-way-of-each-message) | What happens to each message? |
| [4](#4-the-states-of-a-referral) | Which states can a referral have? |
| [5](#5-what-is-stored) | What is stored, where, and for how long? |
| [6](#6-installation) | How is it installed? |
| [7](#7-security) | How is it secured, and what is left to you? |
| [8](#8-failures) | What happens when something fails? |
| [9](#9-why-it-is-built-this-way) | Why is it built this way? |
| [10](#10-known-limits) | What does it not do? |
| [11](#11-changing-it) | Where do I change what? |

---

## 1. Context

```mermaid
flowchart LR
    MED["Medical record system<br/>(360X)"]
    HISP["Secure email, Direct<br/>(not part of the bridge)"]
    subgraph OWN["Run by the team that owns the bridge"]
        BR["360X bridge"]
        DENT["Dental system<br/>(FHIR)"]
        FHIR[("FHIR server<br/>or files")]
    end
    MED <-->|"XDM package"| HISP
    HISP <-.->|"unpacking and sending:<br/>yours to add"| BR
    MED -->|"for tests: HTTPS push"| BR
    BR -->|"referral as FHIR"| FHIR
    DENT -->|"reads"| FHIR
    DENT -->|"accept, result, visit, own referral"| BR
```

- 360X is a set of seven transactions, `PCC-55` to `PCC-61`. Each is one HL7 v2 message, some with a clinical document ([transactions.md](spec/mapping/transactions.md)).
- On the FHIR side the referral follows HL7's Clinical Order Workflows: a `ServiceRequest` says what is asked, a `Task` says how far it is ([crosswalk](spec/mapping/360x-cow-crosswalk.md)).
- **Either side can place the referral.** Usually it is the doctor. When the dentist places it, the bridge sends the request and reads the answers.
- The dental system **calls the bridge**. The bridge does not watch the FHIR server: there is no FHIR Subscription.

## 2. Parts

The style is ports and adapters. `engine.py` directs the work and knows only the five interfaces in `ports.py`. A registry picks the concrete plugins by name, from the settings, when the bridge starts.

```mermaid
flowchart LR
    APP["<b>app.py</b><br/>HTTP edge: token,<br/>size limit, error codes"]
    subgraph CORE["Core: standard library only"]
        direction TB
        ENG["<b>engine.py</b><br/>one method for each kind of event"]
        WF["<b>Workflow</b><br/>hl7v2.py, state_machine.py"]
        IN["<b>Content, 360X to FHIR</b><br/>request_to_fhir.py: a referral<br/>ccda_to_fhir.py: a result"]
        OUT["<b>Content, FHIR to 360X</b><br/>fhir_to_ccda.py, answer_text.py"]
        REF["<b>FHIR that the bridge builds</b><br/>referral_fhir.py, cow.py"]
        ATT["<b>Images</b><br/>attachments.py"]
        ST["<b>State</b><br/>stores.py: records<br/>audit.py: audit log"]
        ENG --- WF
        ENG --- IN
        ENG --- OUT
        ENG --- REF
        ENG --- ATT
        ENG --- ST
    end
    subgraph PORTS["Ports, ports.py"]
        direction TB
        P1{{"FhirBackend"}}
        P2{{"IheCodec"}}
        P3{{"IheOutboundTransport"}}
        P4{{"ContentFetcher"}}
        P5{{"ContentPublisher"}}
    end
    F1["file, generic-r4, onyx,<br/>medplum, ohia-test-server"]
    F2["xdm-zip, json-envelope"]
    F3["capture, http,<br/>direct (not built)"]
    F4["arex"]
    F5["arex-server, none"]
    APP --> CORE
    CORE --> PORTS
    P1 --- F1
    P2 --- F2
    P3 --- F3
    P4 --- F4
    P5 --- F5
```

### The three layers of translation

| Layer | Question | Code | How hard |
|---|---|---|---|
| Package | Which files belong, and are they whole? | `plugins/ihe/*`, `xdm.py` | Mechanical |
| Workflow | What happened to the referral? | `hl7v2.py` (`EVENTS`), `state_machine.py` | Almost one to one |
| Content | What does the note say? | `request_to_fhir.py`, `ccda_to_fhir.py`, `fhir_to_ccda.py`, `answer_text.py` | The hard part, and where something can be lost |

### The ports

| Port | What it does | Plugins | State |
|---|---|---|---|
| `FhirBackend` | Hand on a Bundle, change a status, read back | `file` | One file for each referral. Default in the usage guide |
| | | `generic-r4` | Any R4 server. Default in the code. Tested against HAPI |
| | | `onyx`, `medplum`, `ohia-test-server` | Never run against a live server |
| `IheCodec` | Package to envelope, and back | `xdm-zip` | The real 360X package |
| | | `json-envelope` | The same content as JSON. Default in the code |
| `IheOutboundTransport` | Send a message | `capture` | **Sends nothing.** The caller gets the package. Default |
| | | `http` | Posts it to one address, without a sign-in |
| | | `mailbox` | Keeps it until the practice collects it. For tests |
| | | `direct` | A placeholder: it refuses |
| `ContentFetcher` | Get images from a dental system | `arex` | Needs the extra `arex` |
| `ContentPublisher` | Offer images to a dental system | `arex-server`, `none` | `none`, unless images go by ARex |

A ZIP that comes in is always read as an XDM package, whatever codec is set.

## 3. The way of each message

### A doctor's referral comes in

```mermaid
sequenceDiagram
    autonumber
    participant M as Sender (360X)
    participant A as app.py
    participant E as engine.py
    participant L as Audit log
    participant S as Record store
    participant F as FhirBackend
    M->>A: POST /360x/inbound, ZIP, token
    A->>A: check token (401), then size (413)
    A->>E: handle_inbound(bytes)
    E->>L: 360x-received, with fingerprint
    Note over L: can not be written: 503, nothing done
    E->>E: open the package, check size and hash of each file
    E->>E: read HL7 v2: which event, which referral
    E->>S: known already?
    alt the same message again
        E-->>M: 200 already_received, nothing written
    else accepted before, or being cancelled
        E-->>M: 422
    else new
        Note over E,S: also a corrected referral with the same number,<br/>until it is accepted: with files it replaces the first,<br/>on a FHIR server the first is closed
        E->>E: order + notes to one FHIR Bundle and loss notes
        Note over E: two different patients: 422
        E->>F: submit_referral_bundle
        E->>L: fhir-handed-on
        E->>S: save the record
        E->>L: finished
        E-->>M: 200 with Bundle and loss notes
    end
```

- **The message decides, not the label.** The event is read from `MSH-9`, `ORC-1` and `ORC-5`. A label on the envelope that says something else is noted in the record.
- **Four forms of a note are read:** coded C-CDA, C-CDA with text, C-CDA around a file, and a plain letter or PDF. A PDF is attached, and its text is not read.
- Rules for content are in [content.md](spec/mapping/content.md), and field by field in [v2-to-fhir.md](spec/mapping/v2-to-fhir.md) for the order and [ccda-to-fhir.md](spec/mapping/ccda-to-fhir.md) for the document.
- The code tables are HL7's own files, in `python/ode_adapter/hl7/`. `hl7_maps.py` reads them. Nothing is added to them but how to read a sender who breaks C-CDA. What we request from the guides' authors is in [for-the-authors.md](spec/mapping/for-the-authors.md).

### The dental system answers

```mermaid
sequenceDiagram
    autonumber
    participant D as Dental system
    participant E as engine.py
    participant S as Record store
    participant F as FhirBackend
    participant X as Images (ARex)
    participant T as IheOutboundTransport
    D->>E: POST /ode/task-event: Task, results
    E->>S: record of this referral
    E->>E: Task status to 360X event
    alt nothing to tell the doctor
        E-->>D: 200 no_outbound_for_status, nothing is sent
    else
        Note over E,S: no record: 422, there is nothing correct to repeat
        opt interim result or outcome
            E->>F: read medicines that a list only points to
            E->>X: get small images
            E->>E: same patient? If not: 422
            E->>E: Consultation Note, one line for each result
        end
        E->>T: send the package
        E->>S: save the new status
        E-->>D: 200 with the package and loss notes
    end
```

- The dental system owns its own `Task` and has changed it already. So the bridge writes nothing to FHIR here, except to close a cancelled referral.
- Dental findings, CDT codes and tooth numbers have no coded place in 360X. They become words in the note, and each loss is reported ([loss-profile.md](spec/mapping/loss-profile.md)).
- A visit (`POST /ode/appointment-event`) goes the same way, without a document. The appointment keeps its number from the first message on.

### Cancelling takes two messages

```mermaid
sequenceDiagram
    autonumber
    participant M as Doctor (360X)
    participant B as Bridge
    participant F as FHIR side
    participant D as Dental system
    M->>B: PCC-58 request to cancel
    B->>F: new Task, code abort, status requested
    Note over F: the referral itself is not touched
    D->>B: task-event: the abort Task is accepted
    B->>B: message PCC-58 cancellation confirmed
    B->>M: by the transport that is set
    B->>B: record: closing
    B->>F: Task cancelled, ServiceRequest revoked
    B->>B: record: confirmed
    Note over B,F: the server fails in between: the record stays "closing",<br/>and the same answer again only repeats the FHIR part
```

If the dentist rejects the cancellation, work goes on. 360X has no message for that, so none is sent.

### The dentist refers a patient to a doctor

`POST /ode/referral`. The bridge first makes everything that can be refused: the 360X order, the FHIR referral, the Referral Note and the package. Only then does it hand the FHIR referral on, send the package and save the record. So a refusal leaves nothing behind. **A real package (`xdm-zip`) needs the OID of the doctor's practice**, in `rendering_provider.organization_oid`. A referral says how soon by a date (`needed_by`): a word such as "urgent" is not sent, and without a date it is refused. Answers come in at `/360x/inbound`. Their documents and visits become FHIR. The new status is in the bridge's record and answer. On a FHIR server the dentist's own `Task` and `ServiceRequest` change with it.

## 4. The states of a referral

`Task.status`, as the bridge keeps it in its record, for a referral that a doctor placed:

```mermaid
stateDiagram-v2
    direction LR
    state "in-progress" as inprogress
    state "open, not yet closed" as open {
        [*] --> requested: request
        requested --> accepted: accept
        accepted --> inprogress: interim result
        inprogress --> inprogress: next result
    }
    [*] --> open
    open --> completed: outcome
    open --> rejected: decline
    open --> cancelled: cancellation confirmed
    completed --> [*]
    rejected --> [*]
    cancelled --> [*]
```

`Task.businessStatus` says it more finely:

| Event | 360X | `businessStatus` |
|---|---|---|
| Request | `PCC-55` | `referral-sent` |
| Accept | `PCC-55` | `accepted` |
| Decline, before or after an accept | `PCC-55`, `PCC-56` | `declined` |
| Interim result | `PCC-59` | `interim-results` |
| Visit booked or moved | `PCC-60` | `appointment-booked` |
| Visit cancelled | `PCC-60` | `accepted`: the guide has no code for it |
| Patient did not come | `PCC-61` | `appointment-noshow` |
| Outcome | `PCC-57` | `outcome-final` |
| Cancellation confirmed | `PCC-58` | `cancelled` |

- A visit that the dental system books changes `businessStatus`, not `status`. When the dentist placed the referral, a visit that comes in sets `in-progress` too.
- This shows the usual ways. The bridge does not force the order: a dental system can send an outcome without an accept, because real systems do.
- The first answer, yes or no, is part of `PCC-55`. A no after a yes is `PCC-56`. So the record keeps whether the referral was accepted.
- `completed`, `rejected`, `cancelled` and `failed` close the record. From then on its days are counted.

## 5. What is stored

**The rule: the bridge keeps what it needs to match and write the next message, and no clinical content.** The dental system keeps the clinical record.

```mermaid
erDiagram
    REFERRAL ||--o| CONTEXT : "repeats in each message"
    REFERRAL ||--o| APPOINTMENT : "last one told"
    REFERRAL {
        string referral_id PK
        string authority PK "who gave the number"
        string status
        string business_status
        string task_id "on the FHIR server"
        string service_request_id
        string received_sha256 "to know it again"
        string cancellation "requested, closing, confirmed"
        boolean accepted
        datetime closed "the days are counted from here"
    }
    CONTEXT {
        string patient "PID segment as first sent"
        string orderer
        string initiator
        string recipient
    }
    APPOINTMENT {
        string id
        datetime start
        datetime end
        string provider
    }
```

The key is the number **and** who gave it: two practices can use the same number. The table has one row for each referral, with the record as JSON.

| What | Where | Patient data | Deleted |
|---|---|---|---|
| Record of each referral | `ODE_ADAPTER_STORE_FILE`, SQLite | **Yes:** name, address, numbers | `ODE_ADAPTER_STORE_KEEP_DAYS` after it closes (90). Checked at the start and at each use, not by a clock. An open one: never |
| Audit log | `ODE_ADAPTER_AUDIT_FILE`, one JSON object on each line | Referral numbers and addresses. No names, no clinical content | Never. It can be moved away while the bridge runs |
| FHIR files, `file` only | `ODE_ADAPTER_OUTPUT_DIR` | **Yes, clinical** | Never |
| Images offered by ARex, `arex-server` only | `ODE_ADAPTER_AREX_DATA_DIR` | **Yes, clinical** | When withdrawn in code (`retract`). After their last day they are not served, but they stay on the disk |
| Messages that wait for the practice, `mailbox` only | In the file of the records | **Yes, clinical** | With the record of their referral |
| Sent messages, `capture` only | Memory | **Yes, clinical** | At a restart |
| Loss notes | Nowhere: in the answer, and for a referral also in `Task.note` | They quote the message | |

## 6. Installation

One process, one disk. Nothing else is needed: no database server, no queue.

```mermaid
flowchart TB
    subgraph NET["Internet"]
        MED["Senders of 360X"]
        CLICK["Doctor who opens<br/>an image link"]
    end
    subgraph DMZ["Yours to add"]
        GW["Gateway: HTTPS,<br/>sign-in for each sender,<br/>limits"]
    end
    subgraph HOST["One computer or container"]
        UV["uvicorn, one process<br/>port 8000, plain HTTP"]
        DISK[("Encrypted disk:<br/>record, audit log,<br/>FHIR files, images")]
    end
    subgraph INSIDE["Inside your network"]
        DENT["Dental system"]
        FS[("FHIR server")]
        LOGS[("Copy of the audit log")]
    end
    MED -->|"/360x/inbound"| GW
    CLICK -->|"/attachments/..."| GW
    GW --> UV
    UV --- DISK
    DENT -->|"/ode/..., /episodes"| UV
    UV --> FS
    DISK -.-> LOGS
```

| | Python | Docker |
|---|---|---|
| Installed by | `pip`, from the package of a release; Python 3.10 or newer | The image of a release, made with `docker/Dockerfile.python`; Python 3.12 |
| Listens on | `127.0.0.1` | All addresses of the container |
| Data | The folder it was started in | The volume `/data`. **`ODE_ADAPTER_OUTPUT_DIR` must be set to a place in it** |
| `ODE_ADAPTER_DRY_RUN` | `true` | `false` |
| Images by ARex | With the extra `arex` | **Not in the image:** `cryptography` is missing. Add the extra to the `pip install` line |
| Runs as | You | `root` in the container |

- **The core needs no package.** `fastapi`, `uvicorn` and `pydantic` are for the HTTP edge, `httpx` for a FHIR server, `cryptography` for ARex.
- **One process for each record file.** It holds an exclusive lock, so a second one stops at the start. For more than one practice, run one bridge for each, with its own files.
- Settings are read once, at the start. They are environment variables `ODE_ADAPTER_*` in `config.py`.
- `docker/docker-compose.yml` starts HAPI, the bridge and a demo page. It is for a demonstration: every port is open and there is no HTTPS.

## 7. Security

| Address | Who may use it | Protected by |
|---|---|---|
| `/360x/inbound` | Senders | The shared token. **Without one set, all are refused** |
| `/360x/outbox/{number}` | Senders, for their answers. Only with `mailbox` | The same |
| `/ode/*`, `/episodes*` | The dental system | The same token. **Without one set, they are open** |
| `/attachments/{token}` | Whoever has the link | A signed link (HMAC-SHA256) that ends, by default after 7 days or when the images do |
| `/arex/*` | Registered dental systems | A key of their own (`private_key_jwt`), then a token of 300 seconds for one set of images |
| `/healthz`, `/plugins`, `/docs`, `/openapi.json` | Anyone | Nothing. No patient data |

**What the bridge does itself**

- It checks the token before it reads the body, in constant time. Refused sign-ins are logged, at most two entries a minute.
- It limits the package before and after unzipping (25 MB) and to 200 files, refuses XML that declares a DTD, and stops at XML that is nested too deeply.
- It compares the patient of a message with each C-CDA that it reads, and an answer or a later message also with the referral on record. Another date of birth, or another number from the same authority, is refused before anything is written. So is another family name or sex without a number in common; a new family name alone, in an answer or a later message, is only told. What it can not compare (a letter, a PDF, a referral that it does not know) is written as "Check the patient" where the receiver reads it. A referral with the same number can not replace one about a patient with another number.
- A file name never comes straight from a referral number: other characters are replaced, and a fingerprint is added.
- When it gets images, it accepts only HTTPS and public addresses, follows no redirect, and checks size and SHA-256.
- The bridge does not log tokens or keys. **`uvicorn` logs each address that is called:** that shows referral numbers, and image links that work until they end. Treat its output as patient data, or start it with `--no-access-log`. The record and the audit log can be read only by the user that the bridge runs as (on Windows, set that on the folder).

**What is left to you**

| Gap | What to do |
|---|---|
| One token for all. A sender that has it can also read every referral | A gateway that lets the outside reach only `/360x/inbound` (and `/attachments`, `/arex` if you use them) |
| No HTTPS | The gateway |
| No limit on the number of requests | The gateway |
| The files are not encrypted | An encrypted disk |
| The audit log does not say which person, and does not prove that nobody changed it | Your own log; a copy where the bridge can not write |
| The `http` transport sends no token | Use it only inside your network, or for tests |
| No Direct: no S/MIME, no trust anchors, no delivery notices | Your secure email provider |
| The signature on a set of images is not checked. It is always reported as `SIGNATURE_NOT_VERIFIED` | Accept images only from systems that you know |

## 8. Failures

The bridge works on three systems that share no transaction: its record, the FHIR side and the other practice. So it follows an order, and says what it does not know.

| When | Answer | State after it |
|---|---|---|
| The audit log can not be written at the start | `503` | Nothing was done |
| The message is refused | `422` | Nothing went out. The log has the kind of error and the place in the code, not its words |
| The FHIR server fails | `502`; `422` if it refused the referral | **After a `422`:** nothing was stored. **After a `502`, unknown:** it may have arrived. The log says `result: unknown` for both. No record was saved, so the same referral sent again is treated as new |
| The work is done, and the record or the log can not be saved | `500`, "Do not send it again before you have checked" | Done, and not recorded |
| The receiver of the `http` transport fails | A bare `500` | **Unknown:** the message may have arrived. The new status is not saved. For a dentist's own referral, the FHIR is written and there is no record |
| The FHIR server fails while the first referral is closed, after a corrected one was stored | `502`. For the dentist's own referral `200`, with a loss note | The corrected one is stored and on record. The doctor's message sent again only closes the first |
| The referral's Task or ServiceRequest was deleted from the FHIR server | `200`, with a loss note | The message is taken or sent, and recorded. If the Task is gone, a result is stored and the note says where: the inbox does not show it |
| The FHIR server fails after a cancellation was confirmed | `502` | Here the caller should send the same answer again. The record stays `closing`. That second time closes the FHIR, and sends no second message |

- **There is no queue and no automatic second try.** The caller has the answer, and decides.
- Only a repeated **request** is recognized. Another message that comes twice is worked on twice; a repeated request to cancel makes no second Task.
- Two events about the same referral wait for each other (a lock in the process).

## 9. Why it is built this way

| Decision | Why | The price |
|---|---|---|
| **Each team owns its bridge.** OHIA hosts one only during a Connectathon or an OHIA test, for invented patients | Patient data does not pass through a third party. It can be fitted to one system | Each team looks after security and updates |
| **Ports and plugins** | FHIR servers differ, and Direct providers do too. The clinical translation must not change with them | An extra layer to learn |
| **No clinical content is kept** | What is not there can not leak, and there is one clinical record, not two | Loss notes and answers must be kept by the caller |
| **SQLite, one process** | Nothing to install or run, and one file to back up. A practice has few referrals | No second bridge beside it. Another database: a subclass of `CorrelationStore` |
| **The clinician's words always stay.** The original note is attached unchanged, and a code never replaces words | A wrong or missing word can hurt a patient. Dentists do not code diagnoses | The receiver has text to read |
| **No code is made up** (one exception from HL7's own map: no known allergies) | A guessed code looks as sure as a real one | Less is coded |
| **Loss notes, instead of silence or refusal** | A person can only check what they are told | More to read |
| **Refuse when the patient is in doubt** | A wrong patient is worse than no referral | Some correct messages need a person |
| **"Urgent" in a referral does not become a FHIR priority.** Not in one that comes in, and not in one that the dentist places | In 360X the date to be seen by says how soon. The word means different things to different practices | In one that comes in, the words are only a note. The dentist has to give a date |
| **The audit entry comes first** | Nothing happens without a trace | A full disk stops the bridge |
| **The dental system calls the bridge**, no Subscription | Works with every FHIR server, and with files | The dental system has to be changed to call |
| **Python only** | One version that is tested well is better than three that differ | Others start from `spec/` and the tests |

## 10. Known limits

| Limit | Tracked in |
|---|---|
| `onyx`, `medplum` and `ohia-test-server` were never run against a live server. `generic-r4` is tested against HAPI in the build | [python/TODO.md](python/TODO.md) |
| A doctor's message without the OIDs of both practices is accepted, with a loss note. It can not be answered with `xdm-zip` | By design: the sender has to add them |
| Not tried with real 360X messages from a product, only with OHIA's own samples | [Issue 13](https://github.com/lp-digitalhealth/ode-360x-adapter/issues/13) |
| Direct (secure email) is not built | [python/TODO.md](python/TODO.md) |
| The FHIR is for the draft ODE guide, which is not published. HL7's validator runs in the build on referrals, both ways, and on the answers and results that come in | [ode-ig](https://github.com/lp-digitalhealth/ode-ig) |
| A dentist's referral to a dentist does not claim the guide's profile. It requires the tooth, and `/ode/referral` has no field for it | [python/TODO.md](python/TODO.md) |
| No clinician has reviewed the output | The [backlog](https://github.com/lp-digitalhealth/ohia-fhir-test-server/blob/main/docs/working-together/BACKLOG.md#clinical-review) |

**Planned, not built: a likely ICD-10-CM code for a medical receiver.** The dentist's description and the CDT code go together to a service that returns a likely code and how sure it is (sprint 8). It belongs where an answer or a referral to a doctor is written, behind a sixth port, so that the service can be changed or left out. Two rules will hold: the dentist's words stay as written, and the code is marked as suggested. If the service is outside your network, patient data would leave it: that is a decision for the owner of the bridge.

## 11. Changing it

`spec/` describes what the bridge does with each field. Change it together with the code.

| You want to | Change |
|---|---|
| Use another FHIR server, format or way of sending | A new plugin (below) |
| Read one more field of a referral | `request_to_fhir.py`, and the table in `spec/mapping/`. A test fails if a row of `v2-to-fhir.md` has no test |
| Map a code | Nothing, if HL7's table has it: `table("CF-…")` in `hl7_maps.py`. If it has not, look first whether C-CDA or HL7 v2 allows the code at all |
| Change what the doctor reads | `answer_text.py`, `fhir_to_ccda.py` |
| Keep the records in another database | A subclass of `CorrelationStore` (`stores.py`): replace the methods marked "storage", and pass it to `Adapter(store=...)` |

A plugin is a class with a name:

```python
from ode_adapter.ports import IheOutboundTransport
from ode_adapter.registry import register

@register("transport", "my-hisp")
class MyHisp(IheOutboundTransport):
    def send(self, packaged):
        ...            # bytes with the codec xdm-zip, a dict with json-envelope
```

Put it in a package of your own with an entry point in the group `ode_adapter.plugins`, and set `ODE_ADAPTER_IHE_TRANSPORT=my-hisp`. Then you change nothing in this repository. `GET /plugins` shows which plugins the bridge knows, and which are chosen. If yours could not be loaded, the bridge stops at the start with `no 'transport' plugin named ...`, and does not say why: import your package by hand to see the error. The kinds are `fhir`, `codec`, `transport`, `fetcher` and `publisher`.

**The layering rule.** `engine.py` and the translation never use a plugin or an HTTP package directly. The engine asks the registry for a plugin by its name. Plugins may use the ports and the core.

**What the build checks:** the tests; each sample message against the bridge, field by field; the bridge against a real HAPI server; the usage guide's commands on Windows, macOS and Linux, and with Docker, on the same files that go into a release; and with HL7's validator against the ODE guide, the FHIR of the referrals that come in, of those that the dentist places (the demo page's example is one), and of the answers, results and cancellations that come in.

### The folders

| Path | What |
|---|---|
| `spec/` | What each message and field becomes |
| `python/ode_adapter/` | The bridge |
| `python/tests/`, `python/tools/` | Tests; a stand-in for the 360X side; the check with HL7's validator |
| `python/samples/` | A demonstration that needs no installation |
| `node/` | A demo page with both sides of a referral |
| `docker/` | The container, and the demonstration with HAPI |
| `docs/` | The [usage guide](docs/ONBOARDING.md), and notes on FHIR servers |
| `dotnet/`, `java/` | Out of scope, kept as they were |

This is software, not a FHIR guide. The FHIR profiles are in the [ODE guide](https://github.com/lp-digitalhealth/ode-ig).
