# Using the bridge

The bridge connects two kinds of systems. A medical practice sends a referral as **IHE 360X**: an HL7 v2 message and a clinical document, in a ZIP package. A dental system reads **FHIR**. The bridge turns the one into the other, in both directions.

**A team that needs the bridge installs it and owns it.** Only during a Connectathon or an OHIA test does OHIA host a bridge for the teams.

| You are | Read |
|---|---|
| The team that installs and owns the bridge | Parts 1, 2 and 5 |
| A practice system that sends 360X | Parts 3 and 5 |
| A dental system that receives FHIR | Parts 4 and 5 |
| An architect or a developer | [ARCHITECTURE.md](../ARCHITECTURE.md) |

**Before you rely on it**

- It is a reference for Connectathons and tests. It is not a certified product. No clinician has reviewed its output yet.
- **Use test data only**, until your own security and privacy people have agreed to more.
- It does not send or receive secure email (Direct), which is how 360X really travels. See [part 3](#3-for-a-practice-system-that-sends-360x).
- With a real FHIR server, some things do not work yet: see [Files or a FHIR server](#files-or-a-fhir-server). This guide uses files.
- The bridge compares the patient, but it can not read a letter or a PDF: see [Check the patient](#check-the-patient).

---

## 1. Install it and send a first referral

You need either Python 3.10 or newer, or Docker. Work in a new, empty folder. At the end it holds:

| | |
|---|---|
| `ode_360x_adapter-1.0.1-py3-none-any.whl` | The bridge, version 1.0.1. Keep it, to be able to go back to it |
| `bridge.env` | Your settings, with the token. **Secret** |
| `ode-data/` | The record of each referral, and the audit log. **Identifies patients** |
| `ode-out/` | One FHIR file for each referral. **Patient data** |

With Docker, the last two are in a Docker volume instead, and the first is an image.

### Make your settings

Linux or macOS:

```bash
curl -fsSL -o bridge.env https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/bridge.env.example
echo "ODE_ADAPTER_INBOUND_TOKEN=$(python3 -c 'import secrets; print(secrets.token_hex(32))')" >> bridge.env
chmod 600 bridge.env
```

Windows (PowerShell):

```powershell
curl.exe -fsSL -o bridge.env https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/bridge.env.example
Add-Content bridge.env ("ODE_ADAPTER_INBOUND_TOKEN=" + (python -c "import secrets; print(secrets.token_hex(32))"))
```

The command after the download makes a new random token. With Docker and no Python, the token stays empty: write 64 random characters after `ODE_ADAPTER_INBOUND_TOKEN=` yourself. Open `bridge.env` and set your practice's name and OID. For a first test, the example values work.

### Start it with Python

Linux or macOS:

```bash
curl -fsSLO https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/ode_360x_adapter-1.0.1-py3-none-any.whl
python3 -m venv .venv
. .venv/bin/activate
pip install "ode_360x_adapter-1.0.1-py3-none-any.whl[server,fhir]"
uvicorn ode_adapter.app:app --env-file bridge.env
```

Windows (PowerShell):

```powershell
curl.exe -fsSLO https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/ode_360x_adapter-1.0.1-py3-none-any.whl
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install "ode_360x_adapter-1.0.1-py3-none-any.whl[server,fhir]"
uvicorn ode_adapter.app:app --env-file bridge.env
```

If Windows says that running scripts is disabled, allow it for this window with `Set-ExecutionPolicy -Scope Process RemoteSigned`, and try again. If it asks for confirmation, answer `Y`.

The bridge runs until you press Ctrl+C. Only this computer can reach it, at `http://localhost:8000`. Do not add `--workers`: one bridge at a time can use its files.

### Or start it with Docker

Download the image for your computer into the folder. If your browser unpacked it, the name ends in `.tar`: use that name.

| Processor | File |
|---|---|
| Intel or AMD: most computers | [`ode-bridge-1.0.1-amd64.tar.gz`](https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/ode-bridge-1.0.1-amd64.tar.gz) |
| Arm: a Mac with an Apple chip, and some servers. In the first command, write `arm64` for `amd64` | [`ode-bridge-1.0.1-arm64.tar.gz`](https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/ode-bridge-1.0.1-arm64.tar.gz) |

Docker, on every system:

```bash
docker load -i ode-bridge-1.0.1-amd64.tar.gz
docker run -d --name ode-bridge -p 127.0.0.1:8000:8000 -v ode-bridge-data:/data --env-file bridge.env -e ODE_ADAPTER_OUTPUT_DIR=/data/fhir ode-bridge:1.0.1
```

Keep `-e ODE_ADAPTER_OUTPUT_DIR=/data/fhir`: without it, the FHIR files are lost with the container. To copy them to your folder, make the folder `ode-out` once, then: `docker cp ode-bridge:/data/fhir/. ode-out`.

### Send the sample referral

The sample is an invented referral: a kidney specialist asks a dentist for an oral evaluation before a transplant. Open a second terminal in the same folder.

Linux or macOS:

```bash
curl -fsSL -o package.zip https://raw.githubusercontent.com/lp-digitalhealth/ohia-test-data/e3014ebefebacfa4c992af83fc72f2d5def999cd/2026-CMS-Connectathon/360x/uc08-kidney/01-request-coded/package.zip
TOKEN=$(grep '^ODE_ADAPTER_INBOUND_TOKEN=' bridge.env | cut -d= -f2)
curl -sS -o answer.json -w '%{http_code}\n' -X POST http://localhost:8000/360x/inbound -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/zip" --data-binary "@package.zip"
```

Windows (PowerShell):

```powershell
curl.exe -fsSL -o package.zip https://raw.githubusercontent.com/lp-digitalhealth/ohia-test-data/e3014ebefebacfa4c992af83fc72f2d5def999cd/2026-CMS-Connectathon/360x/uc08-kidney/01-request-coded/package.zip
$TOKEN = (Select-String '^ODE_ADAPTER_INBOUND_TOKEN=' bridge.env).Line.Split('=')[1]
curl.exe -sS -o answer.json -w '%{http_code}\n' -X POST http://localhost:8000/360x/inbound -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/zip" --data-binary "@package.zip"
```

It prints `200`. **Your referral arrived as FHIR:** the file is `ode-out/REF-2027-008.json`, or `/data/fhir/REF-2027-008.json` in the container. Anything else: see [part 5](#5-when-something-goes-wrong).

Send it again, and the answer says `already_received`. Nothing is written twice.

### Prove that it works

OHIA's tester plays the practice that sends the referral and the dental system that answers. It sends the sample in five forms, the dentist's answers, a cancellation, and messages that must be refused, and it compares the results with the published messages. It needs Python 3.10 or newer, also if the bridge runs with Docker. The bridge must run. Use the second terminal, in the folder with `bridge.env`.

Linux or macOS:

```bash
curl -fsSL -o tester.zip https://github.com/lp-digitalhealth/ohia-facade-tester/archive/beddc2e2a157239ec0df6d50995f370eb7d867fd.zip
python3 -m zipfile -e tester.zip .
export BRIDGE_URL=http://localhost:8000
export BRIDGE_TOKEN=$(grep '^ODE_ADAPTER_INBOUND_TOKEN=' bridge.env | cut -d= -f2)
cd ohia-facade-tester-beddc2e2a157239ec0df6d50995f370eb7d867fd
python3 -m tester load uc08
python3 -m tester run --case bridge --out results.json
```

Windows (PowerShell):

```powershell
curl.exe -fsSL -o tester.zip https://github.com/lp-digitalhealth/ohia-facade-tester/archive/beddc2e2a157239ec0df6d50995f370eb7d867fd.zip
python -m zipfile -e tester.zip .
$env:BRIDGE_URL = "http://localhost:8000"
$env:BRIDGE_TOKEN = (Select-String '^ODE_ADAPTER_INBOUND_TOKEN=' bridge.env).Line.Split('=')[1]
cd ohia-facade-tester-beddc2e2a157239ec0df6d50995f370eb7d867fd
python -m tester load uc08
python -m tester run --case bridge --out results.json
```

It prints `PASS` or `FAIL` for each step, with the reason for a `FAIL`, and at the end `16 of 16 steps passed, 0 failed.` To run it again in the same terminal, the last line is enough.

**It leaves five invented referrals** on the bridge at each run, or on the FHIR server behind it. So use it with a bridge and a server for tests. It needs the settings `ODE_ADAPTER_IHE_CODEC=xdm-zip` and `ODE_ADAPTER_IHE_TRANSPORT=capture`, which `bridge.env` has. With other settings it sends nothing, and says why.

---

## 2. Own it

### The settings that matter

They are in `bridge.env`. Restart the bridge after a change. **With Docker, `docker restart` is not enough:** it keeps the old settings, also the old token. Run `docker rm -f ode-bridge`, and then the `docker run` line of [part 1](#or-start-it-with-docker) again. Your data stays.

| Setting | Without it | What it does |
|---|---|---|
| `ODE_ADAPTER_INBOUND_TOKEN` | **Every push is refused, and the other addresses are open to anyone who can reach them** | The shared token. Always set it |
| `ODE_ADAPTER_FHIR_BACKEND` | `generic-r4` | Where the FHIR goes: `file`, or a kind of server |
| `ODE_ADAPTER_OUTPUT_DIR` | `./ode-out` | The folder for `file` |
| `ODE_ADAPTER_IHE_CODEC` | `json-envelope` | How messages to the doctor are written: `xdm-zip` is a real 360X package. A ZIP that comes in is always read |
| `ODE_ADAPTER_IHE_TRANSPORT` | `capture` | How they leave. `capture`: **they are not sent**, only given back in the answer. `http`: posted to `ODE_ADAPTER_IHE_OUTBOUND_URL`, without a token. `mailbox`: kept in the bridge, **with its clinical content**, until the practice [collects it](#answer-the-doctor) |
| `ODE_ADAPTER_STORE_KEEP_DAYS` | `90` | Days to keep the record of a referral after it closes |
| `ODE_ADAPTER_STORE_FILE` | `./ode-data/referrals.sqlite3` | The record of each referral. Empty: in memory only, and lost at a restart |
| `ODE_ADAPTER_AUDIT_FILE` | `./ode-data/audit.jsonl` | The audit log. Empty: no log |
| `ODE_ADAPTER_ORGANIZATION_NAME`, `_OID` | An example practice, `2.999.1` | Your practice, when it refers a patient itself, and the root of its appointment numbers. **Answers do not use it:** they carry the name and OID that the doctor's message gave you |
| `ODE_ADAPTER_INBOUND_MAX_BYTES` | 25 MB | The largest package, as sent and unzipped |
| `ODE_ADAPTER_DRY_RUN` | `true` with Python, `false` in Docker | `true`: nothing is sent to a FHIR server. The `file` way always writes |
| `ODE_ADAPTER_ODE_BASE_URL` | `http://localhost:8080/fhir` | The address of the FHIR server |

The rest, such as images by ARex and other servers, is in the [bridge's README](../python/README.md).

### The token

- There is **one token**. It opens the address for 360X **and** those for the dental system and for the referral records. A sender that has it can read every referral.
- So put a web server or gateway in front, with HTTPS. Let the outside reach only `/360x/inbound`, and add your own sign-in there if you have several senders.
- The bridge itself speaks plain HTTP. Without a gateway, keep it on `localhost`.
- `/plugins`, `/docs`, `/openapi.json` and `/healthz` need no token. They show no patient data.
- To change the token, change it in `bridge.env`, restart [as above](#the-settings-that-matter), and tell each sender. After that the old one is refused. With Docker, send the sample with the old token once: `401` is right.

### Files or a FHIR server

| | `file` | `generic-r4` (HAPI and others) |
|---|---|---|
| A new referral | One file | Stored on the server |
| A corrected referral with the same number | Replaces the file | Stored as a new one, which names the first in `replaces`. The bridge closes the first: `cancelled` and `revoked` |
| An answer, a cancellation request | A second file beside it, `REF-2027-008.update-1.json` | Stored |
| A change of status | **Not written.** It is in the bridge's record and in its answer | Written to the referral's Task and ServiceRequest |
| Read it back (`/episodes/{id}/inbox`) | Works | Works |

The inbox reads what has the referral's number on the server, and what that names. The bridge's account on the server must be allowed to read all of it, also `Appointment`, `Communication` and `Provenance`. `generic-r4` is tested against a real HAPI server (version 9.0.0) in every build. The other kinds, `onyx`, `medplum` and `ohia-test-server`, were never run against a live server.

### Answer the doctor

The bridge does not watch your dental system. **Your system calls the bridge** when something happens:

| What happened | Call | The doctor gets |
|---|---|---|
| The dentist accepts, declines, or has a result; or answers a request to cancel | `POST /ode/task-event` | The answer. A result has a Consultation Note |
| A visit is booked, moved or cancelled, or the patient did not come | `POST /ode/appointment-event` | The appointment message |
| The dentist refers a patient to a doctor | `POST /ode/referral` | The referral, with a Referral Note. See [below](#refer-a-patient-to-a-doctor) |

In a new terminal, set `TOKEN` first, as in [part 1](#send-the-sample-referral).

**Accept.** Save this as `accept.json`:

```json
{
  "task": {
    "resourceType": "Task",
    "identifier": [{ "system": "urn:ohia:referral-id", "value": "REF-2027-008" }],
    "status": "accepted"
  }
}
```

Linux or macOS:

```bash
curl -sS -X POST http://localhost:8000/ode/task-event -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@accept.json"
```

Windows (PowerShell):

```powershell
curl.exe -sS -X POST http://localhost:8000/ode/task-event -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@accept.json"
```

The answer holds the package for the doctor in `packaged.content`, as base64. **With `capture`, nobody has sent it yet.** That is for your secure email.

**Let the practice collect the answer.** For tests, when nobody can post to the practice's computer. Set `ODE_ADAPTER_IHE_TRANSPORT=mailbox`, and `ODE_ADAPTER_IHE_CODEC=xdm-zip` for real packages. The practice then asks the bridge at `GET /360x/outbox/REF-2027-008`, with the same token. Each message has its time, its event and its package, and stays there until the referral's record is deleted. **Who has the token can read every practice's answers,** so this is not for production: there, the answer goes by secure email.

**A result** goes to the same address as the accept. Send the results with the Task:

```json
{
  "task": {
    "resourceType": "Task",
    "identifier": [{ "system": "urn:ohia:referral-id", "value": "REF-2027-008" }],
    "status": "in-progress"
  },
  "interim": true,
  "result_resources": [
    {
      "resourceType": "Observation",
      "status": "final",
      "code": { "text": "Oral evaluation" },
      "valueString": "The dentist's findings, in the dentist's own words"
    }
  ]
}
```

| What you send | What the doctor gets |
|---|---|
| `status: in-progress` with `interim: true` | An interim result |
| `status: in-progress` without `interim: true` | An accept, if there was none yet. Otherwise nothing. **The results are not sent** |
| `status: completed` | The outcome. Without `result_resources` it says only "Referral completed." |
| `status: rejected`, or `failed` if you accepted before | A decline. Put the reason in `statusReason.text` |

**After you send a result, check that `event` in the answer is `interim` or `outcome`.** If the answer says `no_outbound_for_status`, the doctor was told nothing, although the number is `200`.

**A request to cancel** comes in as a second file, `REF-2027-008.update-1.json`, with a Task that has the code `abort`. The first file does not change, so look for these files. To agree, send this:

```json
{
  "task": {
    "resourceType": "Task",
    "identifier": [{ "system": "urn:ohia:referral-id", "value": "REF-2027-008" }],
    "code": { "coding": [{ "system": "http://hl7.org/fhir/CodeSystem/task-code", "code": "abort" }] },
    "status": "accepted"
  }
}
```

To carry on with the work, send **the same JSON, with the code `abort`**, and `"status": "rejected"`. **Without that code you decline the whole referral.** 360X has no message for "we carry on", so the answer is `no_outbound_for_status`, and you call the doctor.

The fields of each call are at `http://localhost:8000/docs`, while the bridge runs. FHIR resources are not described there.

### Refer a patient to a doctor

Send this to `POST /ode/referral`:

```json
{
  "referral_id": "D-1001",
  "direction": "dental-to-medical",
  "needed_by": "2027-03-01",
  "patient": { "mrn": "M-1", "given": "Test", "family": "Patient", "birthDate": "1961-08-24", "gender": "male" },
  "referring_provider": { "name": "First Last", "organization": "Your practice" },
  "rendering_provider": { "name": "First Last", "organization": "The doctor's practice", "organization_oid": "2.999.2" },
  "reason_text": "The reason, in the dentist's own words",
  "sender": "dentist@practice.direct.example.org",
  "recipient": "doctor@practice.direct.example.org"
}
```

- **`organization_oid`** is the OID of the doctor's practice. Ask them for it. Without it no real package can be made. `2.999.2` is an example.
- **`name`** of the dentist and the doctor is sent as you write it. Add `family` and `given` beside it: US Core requires the family name, and the bridge does not guess it.
- **`needed_by`** is the date the patient should be seen by. A referral says how soon by a date. "Urgent" is not sent, and is refused if there is no date. A time is not sent either.
- **`sender`** and **`recipient`** are the secure email addresses of the dentist and the doctor. Without them the package names example addresses.
- If something is missing, the answer is `422`, and nothing was written or sent.
- To correct a referral, send it again with the same number, until the doctor has answered. The patient and the doctor's practice have to be the same. For another practice, cancel it and use a new number. With `file`, the new file takes the place of the first.

### What a restart does

Nothing is lost: the bridge knows its open referrals again from `ode-data`. Two exceptions: an empty `ODE_ADAPTER_STORE_FILE`, and links to images, which stop working if you did not set `ODE_ADAPTER_CAPABILITY_LINK_SECRET`.

### What is yours, and what is OHIA's

| Yours | OHIA's |
|---|---|
| The computer, HTTPS, who may reach it, the token | The code, its tests and these documents |
| Secure email to and from the doctors | The [sample messages](https://github.com/lp-digitalhealth/ohia-test-data/tree/main/2026-CMS-Connectathon/360x) |
| Patient data: an encrypted disk for `ode-data` and `ode-out`, and who may read them. On Windows, set that on the folders | New versions: fixes, and what changes in 360X, US Core and ODE. There is no support contract |
| Taking a new version | A list of what changed in it |
| Changes for your own system, in your copy or [as a proposal to us](#change-the-code) | Reviewing the proposals |
| **The proof that it still works** after a change, an update or a new setting. [How](#prove-that-it-still-works) | The means to prove it |
| Reporting a fault, [without patient data](#report-a-problem-without-sending-patient-data) | An answer |
| Backups, and a try to restore one | |
| How long to keep things. Only the record of a closed referral is deleted by itself. **The FHIR files, the audit log and served images are never deleted** | |
| **The notes on what could not be carried.** The bridge does not keep them: save its answers | |

During a Connectathon or an OHIA test, OHIA hosts a bridge for the teams, and the left side is OHIA's for that time. That bridge is for invented patients only.

### Prove that it still works

Do this after each change, update or new setting, and before an event:

1. Run [the tester](#prove-that-it-works). If your bridge holds referrals that you want to keep apart, or sends its answers on, use a second folder with its own `bridge.env`, while the first bridge is stopped. With Docker, use another name and another volume too: change `--name ode-bridge` and `-v ode-bridge-data` in the `docker run` line.
2. If you changed the code, run its tests: see [Change the code](#change-the-code).

### Back up

Stop the bridge first: its record is locked while it runs. The copy holds patient data, and `bridge.env` holds the token. Use a new folder for each backup, one that does not exist yet: a copy into an old one can leave old files on top.

Linux or macOS:

```bash
mkdir backup
cp -a ode-data ode-out bridge.env backup/
```

Windows (PowerShell):

```powershell
mkdir backup
Copy-Item -Recurse ode-data, ode-out, bridge.env backup
```

Docker, on every system:

```bash
docker stop ode-bridge
docker cp ode-bridge:/data backup-data
cp bridge.env backup-data
docker start ode-bridge
```

To restore, stop the bridge and put the files back.

Docker, on every system:

```bash
docker stop ode-bridge
docker cp backup-data/. ode-bridge:/data
docker start ode-bridge
```

This puts back the data, not the settings. For those, copy `backup-data/bridge.env` to your folder, and [start the container again](#the-settings-that-matter). FHIR files that are newer than the backup stay.

### Take a new version

Each version is on the [releases page](https://github.com/lp-digitalhealth/ode-360x-adapter/releases). The commands here are for version 1.0.1. For a newer one, open [this guide on `main`](https://github.com/lp-digitalhealth/ode-360x-adapter/blob/main/docs/ONBOARDING.md): it names the newest.

1. Read what changed in the [CHANGELOG](../CHANGELOG.md).
2. Stop the bridge, and back up.
3. Write down the version that you have, to be able to go back. With Docker, `docker ps -a` shows it.

```bash
pip show ode-360x-adapter
```

4. Get the new one, and install it in the same Python environment.

Linux or macOS:

```bash
curl -fsSLO https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/ode_360x_adapter-1.0.1-py3-none-any.whl
pip install "ode_360x_adapter-1.0.1-py3-none-any.whl[server,fhir]"
```

Windows (PowerShell):

```powershell
curl.exe -fsSLO https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/ode_360x_adapter-1.0.1-py3-none-any.whl
pip install "ode_360x_adapter-1.0.1-py3-none-any.whl[server,fhir]"
```

With Docker, download [the new image](#or-start-it-with-docker) first.

Docker, on every system:

```bash
docker load -i ode-bridge-1.0.1-amd64.tar.gz
docker rm -f ode-bridge
docker run -d --name ode-bridge -p 127.0.0.1:8000:8000 -v ode-bridge-data:/data --env-file bridge.env -e ODE_ADAPTER_OUTPUT_DIR=/data/fhir ode-bridge:1.0.1
```

Your data is in the volume and stays.

5. Start it, and [prove that it still works](#prove-that-it-still-works).

**To go back:** stop the bridge, and install the file of the version you wrote down: `pip install "ode_360x_adapter-<version>-py3-none-any.whl[server,fhir]"`. With Docker: `docker rm -f ode-bridge`, and then the `docker run` line with `ode-bridge:<version>` at its end.

**If you installed from the source code,** before there were releases: step 4 replaces it. Your data and settings stay. Keep the folder `ode-360x-adapter` until the new version works, because the old one has no file to go back to. To go back: `pip install -e "./ode-360x-adapter/python[server,fhir]"`, or with Docker the image `ode-bridge`, without a number.

### Change the code

- **For your own system only:** work on your own fork, and read [ARCHITECTURE.md](../ARCHITECTURE.md) first. A new kind of FHIR server or a new way of sending is a plugin: the rest stays as it is, and you can still take our new versions.
- **For everyone:** [open an issue](https://github.com/lp-digitalhealth/ode-360x-adapter/issues) that says what you need and why, then a pull request from your fork. [CONTRIBUTING.md](../CONTRIBUTING.md) says how. OHIA reviews it. What is accepted comes in the next version.

The tests run from the source code: `pip install -e ".[server,fhir,arex,dev]"` and `pytest`, in its folder `python`.

---

## 3. For a practice system that sends 360X

### What the bridge does, and does not do

| It does | It does not |
|---|---|
| Read a 360X package and pass the referral on as FHIR | Receive **Direct secure email**. In real 360X the package comes that way |
| Keep your words, and attach your original note unchanged | Diagnose, or add codes that you did not send |
| Tell you what it could not carry | Fetch a file that your note only points to, or read the text in a PDF |
| Write the dentist's answer as a 360X package | Send you that answer, unless its owner has set up a way |

**So this push is not 360X's own way of sending.** You send the ZIP package that you would attach to the secure email straight to the bridge, over HTTPS. The package is real 360X. The way it travels is for tests.

### Send a package

1. Ask the team that runs the bridge for its address and the token. Get the token by a private way, not by a mailing list or an issue.
2. Send the ZIP file as the body of a `POST` to `/360x/inbound`, with `Authorization: Bearer <token>`. The command is in [part 1](#send-the-sample-referral). Start with the sample package, then send your own, with invented patients.

### What a package must contain

| | |
|---|---|
| One `IHE_XDM/<folder>/METADATA.XML`, and no more than 200 files | It names every file. If it gives a size and a hash (SHA-1), they must be right |
| One HL7 v2 message | Type `x-application/hl7-v2+er7` in `METADATA.XML`. Only a new referral can come without it: [below](#a-c-cda-without-a-v2-message) |
| In a referral: at least one document | A C-CDA with codes or text, a PDF, or a letter. The [sample folder](https://github.com/lp-digitalhealth/ohia-test-data/tree/main/2026-CMS-Connectathon/360x) has an example of each; the plain letter is there without a package. Without a document, send the message [alone](#an-hl7-v2-message-alone), not in a package |
| The referral's number, and who gave it | `ORC-2`, or `SCH-26` in an appointment. Use the same number in every message about it |
| The OID of both practices | `MSH-4` and `MSH-6`. Without them, and the OID of who gave the referral number, the referral is accepted, but the dentist's answer can not be packed. The bridge says so in `loss_notes` when the referral comes in |
| One patient | The same number, name and date of birth in the message and in the documents. In later messages, the same patient number |
| The date to be seen by, if there is one | `TQ1-8`. **A referral says how soon by a date.** Words such as "urgent" are passed on as words only |
| In a time of an appointment | A time zone. Without one the time is not carried, and a note says so |

What counts is the HL7 message. All messages that the bridge knows are in [transactions.md](../spec/mapping/transactions.md).

#### A C-CDA without a v2 message

Some practices send only the document. The bridge takes that as a new referral, in two ways: the C-CDA file itself as the body of the `POST` (`Content-Type: application/xml`), or an XDM package that holds a C-CDA and no v2 message.

| What the v2 message would say | Where the bridge reads it |
|---|---|
| That it is a referral | The document is a Referral Note (`57133-1`), or it has a Patient Referral Act that is still open under Reason for Referral. Anything else is refused, and a consultation note always: it can be the answer to a referral, and that needs its message |
| The referral's number, and who gave it | The `id` of the Patient Referral Act. Without one, the document's own `setId` or `id`, and `loss_notes` says so |
| The patient | `recordTarget`. A name and a patient number are required |
| The two practices | The author's practice, and the information recipient's. If the document gives no OID for the second, answers name this bridge's own |
| The insurance | Its words are in `ServiceRequest.note`. There is no `Coverage` |
| The date to be seen by | **Nowhere.** No date is made up. `loss_notes` tells the dentist to read the note or ask |

The dentist's answers go back as real 360X packages, with a v2 message. A practice that can not read them needs a phone call.

A document alone can correct one that came alone before. It can not correct a referral that came with an order, because the date would be lost, nor one that the dentist placed: those are refused.

#### An HL7 v2 message alone

Some practices send only the order. Send the message itself as the body of the `POST` (`Content-Type: application/hl7-v2`), one message in a file, without a package.

| What | What happens |
|---|---|
| The patient, who asks, the reason, the date to be seen by, the insurance | The same as with a document |
| Medications, allergies, health problems | **Not there.** `loss_notes` tells the dentist that no list was sent, and that this does not mean there are none. If the order has `DG1`, `NTE` or segments about care, such as `OBX` or `RXO`, their words are in `ServiceRequest.note`. Other segments are only named, because they can hold private numbers. An allergy (`AL1`, `IAM`) also becomes an `AllergyIntolerance`, in words. A file inside the order is not passed on, and `loss_notes` says so |
| A package with a v2 message and no document | Refused: the document may have got lost |
| The full package later, with the same number | Takes the place of the message alone, until the dentist accepts |
| A message alone, after the same referral came with a document | Refused if it differs in anything: the document would be lost |

A message that is not a referral, such as a request to cancel, can come alone too. A result can not: it needs its document.

**Correct a referral** by sending it again with the same number, before the dentist accepts it. With files, the new one replaces the first. With a FHIR server the new one is stored beside the first, and the bridge closes the first. After an accept, call the dental practice.

### Read the answer

`200` means: read, and passed on. It does not mean that a dentist has accepted.

| In the answer | What it is |
|---|---|
| `referral_id`, `event` | Your referral, and what the bridge took the message for: `request`, `cancel-request` and so on |
| `loss_notes` | **Read these.** What could not be carried, or needs a check, in words |
| `bundle` | The FHIR that was made of a referral |
| `file` | The name of the file, if the bridge writes files |
| `action` | For example `already_received`, or `cancellation_requested`: the dental side still has to confirm |

This prints the notes, on every system (on Linux and macOS without the environment of part 1, `python3`):

```bash
python -c "import json; print(*json.load(open('answer.json', encoding='utf-8'))['loss_notes'], sep='\n')"
```

The first time you send the sample, there is one: `The 360X format cannot say which benefit pays (dental or medical), or whether the dental care is tied to a covered medical treatment. Ask the practice if you need to know.` It is in every referral, and there is nothing to do.

---

## 4. For a dental system that receives FHIR

### Where it is

With `file`: `ode-out/<referral number>.json`, a FHIR R4 transaction Bundle. Later messages about it are beside it, as `<referral number>.update-1.json` and so on. If two practices use the same number, the second one's file is `<number>@<practice>.json`. With a server: search `Task` or `ServiceRequest` by `identifier`, `urn:ohia:referral-id|<referral number>`.

**Read the file again before you start work.** Until you accept, the doctor can send a corrected referral with the same number, and it replaces the file without a notice. With a FHIR server the first Task becomes `cancelled`, with the reason "Replaced by a corrected referral with the same number". Answer the new Task: an answer to the first one is refused, and cancelling the first one sends nothing.

### What is in it

| Resource | What it tells you |
|---|---|
| `Task` | The work: its status, who asks, by when (`restriction.period.end`). **`Task.note` is where to start** |
| `ServiceRequest` | What is asked, why, and by when (`occurrencePeriod.end`) |
| `Patient`, `Coverage` | Who, and their insurance |
| `Condition`, `MedicationRequest`, `AllergyIntolerance` | What the doctor's note lists, as the note says it |
| `List` | The medicines the patient takes now. One that is over is a `MedicationRequest`, but not on this list |
| `DocumentReference` | **The original note, unchanged** |
| `Provenance` | Who wrote it, who sent it, and that the bridge converted it |

A referral may be only a letter or a PDF. Then there are no conditions, medicines or allergies as resources: read the document. **None listed does not mean that the patient has none.**

### Check the patient

The bridge compares the message with its C-CDA note, and an answer or a later message with the referral. Another date of birth, or another number from the same practice, is refused. So is another family name or sex, if no patient number is the same. In an answer or a later message, a new family name is told and not refused, if the whole date of birth and the first name are the same: people marry.

**What it can not compare, it says.** Most of these lines begin with **"Check the patient"**:

| It says | Why |
|---|---|
| It can not tell whose name is in the letter, the PDF, the image or the file | Only a person can read it |
| The name or the sex is different | Something else agrees, for example the number. It can be a new name, a nickname, a mistake, or a twin |
| The date of birth differs from the referral that it replaces | The doctor sent the referral again with a correction. The number is the same |
| It does not know this referral | An answer came to a referral that is not on its records |
| The date of birth in the document can not be read | It is written in a form that the bridge does not know |
| There is no patient number in common, and the name or the date of birth can not be compared | The sender left it out |
| A document in this message was not carried over | An answer has one note. The bridge does not pass on a second file |

They stand in the note of the `Task`, in the comment of an `Appointment`, or in the description of the `DocumentReference`. If the message writes none of these, for example an accept, they come as a `Communication` of their own. In an answer or a later message, the note has the author `360X bridge`. The bridge does not send such a note on to the doctor, so write your own words in a note of their own. The sender gets the lines too, in `loss_notes`.

**So a person checks the patient before they act:**

| What came in | Compare |
|---|---|
| A referral | Name and date of birth in the FHIR with the original document |
| An answer from a doctor | Name and date of birth in its document with **your own record of the patient you referred** |
| A visit, a request to cancel | They give only the name. If in doubt, call the doctor |

### "How the bridge read this referral"

`Task.note` begins with these words. Below them is one line for each thing that a person should know. Show it to the person who opens the referral.

| A line that says | What to do |
|---|---|
| `Not coded by the sender, carried as text` | Nothing is missing: read the words |
| `Check with the sender`, `Check the patient` | Ask the doctor before you rely on it |
| `carried in the note only` | Read it in `ServiceRequest.note` |
| `Not standard 360X` | The referral is a letter or a file. Read the document |
| `The order gives no date to be seen by` | Read the note, or ask how soon |
| `See the original document` | The note says more than the FHIR does |

### Coded, or only words

- In conditions, medicines and allergies, a code (`coding`) is there **only if the doctor's system sent it**. The one exception: "no known allergies" gets its standard code, as HL7's own guide says.
- The doctor's words are in `text`, or in a `note` beside it. If a code and the words do not agree, trust neither: ask.
- **A dentist needs no code for a diagnosis.** Write it in words. The bridge sends the words to the doctor.

### Get the original note

It is in the Bundle, as base64. This writes it to `original.xml`, on every system (or with `python3`, as above):

```bash
python -c "import json, base64; b = json.load(open('ode-out/REF-2027-008.json', encoding='utf-8')); d = [e['resource'] for e in b['entry'] if e['resource']['resourceType'] == 'DocumentReference'][0]; open('original.xml', 'wb').write(base64.b64decode(d['content'][0]['attachment']['data']))"
```

`contentType` says what kind of file it is: `application/xml` for a C-CDA, `application/pdf` for a PDF.

---

## 5. When something goes wrong

The answer has a `detail` that says why, in words.

| Answer | Cause | What to do |
|---|---|---|
| **401** | No token, or a wrong one. Or the bridge has none set: then it refuses every push | Send `Authorization: Bearer <token>`. The owner checks `ODE_ADAPTER_INBOUND_TOKEN`, and restarts |
| **409** | Only when an inbox is read: two practices use the same referral number | Ask both which one it is |
| **413** | The package as sent has more than 25 MB | Send smaller images, or the owner raises `ODE_ADAPTER_INBOUND_MAX_BYTES` |
| **415** | Not from the bridge's 360X address. A gateway in front does not accept `application/zip` | The owner allows it there |
| **422** | The message was read, or tried, and refused. **Sending the same again does not help** | See the next table |
| **500**, with "Do not send it again before you have checked" | The work **was done**, and the bridge could not write that down. Often a full disk | Look for the referral first |
| **500**, only `Internal Server Error` | Often the receiver of the `http` transport is down or refused | Look in the bridge's own window or log, and at the other side. What you sent may have arrived |
| **502** | The FHIR server did not answer, or refused. `detail` says which | Look there before you send again |
| **503** with "nothing was done" | The audit log can not be written | Free the disk or repair the folder's rights, then send again |

The usual causes of a **422**:

| `detail` says | What to do |
|---|---|
| `the package cannot be opened: File is not a zip file` | Send the ZIP itself. With curl: `--data-binary`, not `-d` |
| `the package is too large` | Unzipped it has more than 25 MB, or more than 200 files |
| `an XDM package has one METADATA.XML` | It must be at `IHE_XDM/<folder>/METADATA.XML` |
| `size or hash differs` | A file was changed after `METADATA.XML` was written. Make the package again |
| `is not a 360X status`, `not a 360X message` | Compare `MSH-9`, `ORC-1` and `ORC-5` with [transactions.md](../spec/mapping/transactions.md) |
| `does not ask for a referral` | A document came without its v2 message, and it is not a referral. Send the message with it |
| `no HL7 v2 message and no C-CDA` | A PDF or a letter alone does not say whose it is in a way that a system can read. Send it with a v2 message, or inside a C-CDA |
| `does not say who the patient is` | A C-CDA alone needs the patient's name and number in `recordTarget` |
| `carries no referral id` | Fill `ORC-2`, or `SCH-26` in an appointment |
| `came with no document` | A referral in a package needs a note or a letter. To send only the order, send the message itself, without a package |
| `are about different patients` | The message, its note and the referral on record do not name the same patient. Nothing was written. **Stop, and find out which one is right** |
| `Nothing was stored` | The FHIR server refused the referral, and says why. Its owner has to look: the server can have rules of its own |
| `was replaced by a corrected referral` | You answered the first Task. Read the corrected referral, and answer the Task that is named |
| `is already under way` | This number was accepted before. A new referral needs a new number |
| `was used by more than one practice` | Two practices use this number. Say which one you answer. **In a Task:** copy all of its `identifier` from the file of the referral, also the one with `urn:oid:`. **For a visit:** add `"practice"` with that OID. If the doctor's message gave none, call the doctor |
| `from another practice than the one that is named` | The Task or `practice` names a practice that did not send this referral. Look at the file again |
| `an XDM package needs the OID of both practices` | The end of the message says whose is missing. **You answer a referral:** the doctor's message did not give it. The doctor got nothing: call them. **The dentist's own referral:** add `organization_oid` to `rendering_provider`. Nothing was written or sent |
| `says how soon by a date, not by a word` | A referral had a `priority` such as "urgent" and no date. Add `needed_by`. Nothing was written or sent |
| `has no request on record` | You answer a referral that this bridge never got, or whose record was deleted |

### Before the event

- [ ] The bridge runs on the computer that you will use, and the sample package gives `200`.
- [ ] The token is new, and each partner has it by a private way.
- [ ] A partner sent a package from their own network, over HTTPS.
- [ ] `/episodes` can not be reached from outside.
- [ ] You sent one answer back (`accept`), and the doctor's system could read it.
- [ ] You restarted the bridge, and it still knew the referral.
- [ ] A dentist looked at one result and found the original note.
- [ ] You wrote down which version you run (`pip show ode-360x-adapter`, or `docker ps`), and do not update during the event.
- [ ] All patients are invented.

### Report a problem without sending patient data

Issues are public: [open one here](https://github.com/lp-digitalhealth/ode-360x-adapter/issues).

**Never send** a message, a package, a FHIR file, `ode-data`, `ode-out`, `bridge.env`, a screenshot, the text of the bridge's window or of `docker logs`, or a referral number. The words in `detail` and `loss_notes` can quote the message: describe them, do not paste them.

**Send these instead:**

1. The number of the answer, such as 422, and what you did.
2. The version: `pip show ode-360x-adapter`, or `docker ps`.
3. The last lines of the audit log, with only the safe fields. This prints them (or with `python3`, as above). With Docker, first make a folder `ode-data` in a new, empty folder, copy only the log into it, and work there: `docker cp ode-bridge:/data/audit.jsonl ode-data`.

```bash
python -c "import json; [print({k: v for k, v in json.loads(line).items() if k in ('at', 'action', 'result', 'error', 'error_at')}) for line in open('ode-data/audit.jsonl', encoding='utf-8').readlines()[-10:]]"
```

`error_at` is the place in the code. It is often all that is needed.

4. If you can, the same fault with one of the sample packages.

---

**What was tried.** On every change, GitHub runs this guide's commands as written ([try_guide.py](../python/tools/try_guide.py)), on the files that go into the release. With Python: on Windows (Windows PowerShell 5.1 and PowerShell 7), macOS and Linux. It installs, sends the sample, runs the tester, accepts it, sends a result, agrees to a cancellation, refers a patient, puts a backup back, updates and goes back. On Windows it starts with scripts disabled, as on a new computer. With Docker: on Linux, with both kinds of processor. It installs, sends the sample, runs the tester, copies the files out, backs up, restores, changes the token, updates and goes back. There the update and the way back use the same image under another number.

**Not tried:** Docker on Windows and macOS, and pressing Ctrl+C on Windows. No person outside the project has followed the guide yet: that is what a Connectathon is for.
