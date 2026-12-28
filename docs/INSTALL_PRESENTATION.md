# Install the 360X bridge

From a download to a first referral

Version 1.0.1 · Oral Health Interoperability Alliance (OHIA)

*Each part between two lines is one slide. The full guide is [ONBOARDING.md](https://github.com/lp-digitalhealth/ode-360x-adapter/blob/main/docs/ONBOARDING.md).*

---

## What the bridge does

| Medical practice | The bridge | Dental system |
|---|---|---|
| A referral as IHE 360X | → | The referral as FHIR |
| The answer as IHE 360X comes back | ← | Its answer as FHIR |

- The doctor's words stay as they were written
- What could not be carried over is named in the answer
- For test data only: no clinician has reviewed the output yet

---

## What you need

- A computer with Linux, macOS or Windows
- **Either** Python 3.10 or newer, **or** Docker. `python3 --version` shows yours, on Windows `python --version`
- A new, empty folder. Open a terminal in it, and run everything there

You do not need Git, the source code or a FHIR server.

---

## Four steps

1. Make your settings
2. Start the bridge, with Python or with Docker
3. Send the sample referral
4. Look at the FHIR file

---

## Step 1. Make your settings: Linux or macOS

```bash
curl -fsSL -o bridge.env https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/bridge.env.example
echo "ODE_ADAPTER_INBOUND_TOKEN=$(python3 -c 'import secrets; print(secrets.token_hex(32))')" >> bridge.env
chmod 600 bridge.env
```

`bridge.env` now holds a new secret token. Do not share it, and never put it in a repository.

**Docker, but no Python?** Then the token is empty. Open `bridge.env`, and write 64 random characters after `ODE_ADAPTER_INBOUND_TOKEN=`.

---

## Step 1. Make your settings: Windows

```powershell
curl.exe -fsSL -o bridge.env https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/bridge.env.example
Add-Content bridge.env ("ODE_ADAPTER_INBOUND_TOKEN=" + (python -c "import secrets; print(secrets.token_hex(32))"))
```

`bridge.env` now holds a new secret token. Do not share it, and never put it in a repository.

**Docker, but no Python?** Then the token is empty. Open `bridge.env`, and write 64 random characters after `ODE_ADAPTER_INBOUND_TOKEN=`.

---

## Step 2. Start it with Python: Linux or macOS

```bash
curl -fsSLO https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/ode_360x_adapter-1.0.1-py3-none-any.whl
python3 -m venv .venv
. .venv/bin/activate
pip install "ode_360x_adapter-1.0.1-py3-none-any.whl[server,fhir]"
uvicorn ode_adapter.app:app --env-file bridge.env
```

It runs until you press Ctrl+C.

---

## Step 2. Start it with Python: Windows

First allow scripts in this window. If it asks, answer `Y`: `Set-ExecutionPolicy -Scope Process RemoteSigned`

```powershell
curl.exe -fsSLO https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.1/ode_360x_adapter-1.0.1-py3-none-any.whl
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install "ode_360x_adapter-1.0.1-py3-none-any.whl[server,fhir]"
uvicorn ode_adapter.app:app --env-file bridge.env
```

---

## Step 2. Or start it with Docker

Download the image from the [releases page](https://github.com/lp-digitalhealth/ode-360x-adapter/releases) into your folder:

- `amd64` for Intel or AMD
- `arm64` for a Mac with an Apple chip. Then write `arm64` in the first command
- If your browser unpacked it, the name ends in `.tar`: use that name

```bash
docker load -i ode-bridge-1.0.1-amd64.tar.gz
docker run -d --name ode-bridge -p 127.0.0.1:8000:8000 -v ode-bridge-data:/data --env-file bridge.env -e ODE_ADAPTER_OUTPUT_DIR=/data/fhir ode-bridge:1.0.1
```

---

## Step 3. Send the sample referral: Linux or macOS

An invented patient: a kidney specialist asks a dentist for an oral evaluation before a transplant. Use a second terminal, in the same folder.

```bash
curl -fsSL -o package.zip https://raw.githubusercontent.com/lp-digitalhealth/ohia-test-data/e3014ebefebacfa4c992af83fc72f2d5def999cd/2026-CMS-Connectathon/360x/uc08-kidney/01-request-coded/package.zip
TOKEN=$(grep '^ODE_ADAPTER_INBOUND_TOKEN=' bridge.env | cut -d= -f2)
curl -sS -o answer.json -w '%{http_code}\n' -X POST http://localhost:8000/360x/inbound -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/zip" --data-binary "@package.zip"
```

---

## Step 3. Send the sample referral: Windows

The same invented patient. Use a second terminal, in the same folder.

```powershell
curl.exe -fsSL -o package.zip https://raw.githubusercontent.com/lp-digitalhealth/ohia-test-data/e3014ebefebacfa4c992af83fc72f2d5def999cd/2026-CMS-Connectathon/360x/uc08-kidney/01-request-coded/package.zip
$TOKEN = (Select-String '^ODE_ADAPTER_INBOUND_TOKEN=' bridge.env).Line.Split('=')[1]
curl.exe -sS -o answer.json -w '%{http_code}\n' -X POST http://localhost:8000/360x/inbound -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/zip" --data-binary "@package.zip"
```

---

## Step 4. What you should see

| You see | It means |
|---|---|
| `200` on the screen | The bridge took the referral |
| The file `ode-out/REF-2027-008.json` | The referral as FHIR |
| After you send it again: `already_received` in `answer.json` | It is stored once, not twice |

With Docker, make the folder `ode-out`, and copy the file out: `docker cp ode-bridge:/data/fhir/. ode-out`

**The bridge took a referral.** Next, answer it: [the guide, part 2](https://github.com/lp-digitalhealth/ode-360x-adapter/blob/main/docs/ONBOARDING.md#answer-the-doctor).

---

## If it does not work

| You see | Look at |
|---|---|
| `401` | The token in `bridge.env`. After a change with Docker: `docker rm -f ode-bridge`, then the `docker run` line again. Your data stays |
| `422` | The `detail` in `answer.json` says what is wrong with the message |
| `000`, or a failed connection | Is the bridge still running in the first terminal, or in `docker ps`? |

All answers and causes: [the guide, part 5](https://github.com/lp-digitalhealth/ode-360x-adapter/blob/main/docs/ONBOARDING.md#5-when-something-goes-wrong).

---

## Who does what

| Your team | OHIA |
|---|---|
| Runs the bridge, keeps it safe and backs it up | Keeps the rules, the tester and the code |
| Takes new versions | Publishes them, with a list of changes |
| Proves that it still works after a change | Provides the means to prove it |
| Changes it for its own system, or proposes a change | Reviews proposals |
| Reports a fault, without patient data | Answers. There is no support contract |

OHIA's tester proves it with one command, step by step: [the guide, part 1](https://github.com/lp-digitalhealth/ode-360x-adapter/blob/main/docs/ONBOARDING.md#prove-that-it-works).

---

## At a Connectathon

- During a Connectathon or an OHIA test, OHIA hosts a bridge for the teams
- You can also bring your own. As installed here, only your own computer can reach it. For partners, put HTTPS in front and open only `/360x/inbound`: [the guide](https://github.com/lp-digitalhealth/ode-360x-adapter/blob/main/docs/ONBOARDING.md#the-token)
- Use invented patients only
- Before you come: [the checklist](https://github.com/lp-digitalhealth/ode-360x-adapter/blob/main/docs/ONBOARDING.md#before-the-event)

---

## Where to find it

| | |
|---|---|
| Download | [Releases](https://github.com/lp-digitalhealth/ode-360x-adapter/releases) |
| The full guide | [ONBOARDING.md](https://github.com/lp-digitalhealth/ode-360x-adapter/blob/main/docs/ONBOARDING.md) |
| More sample messages | [360X messages in `ohia-test-data`](https://github.com/lp-digitalhealth/ohia-test-data/tree/main/2026-CMS-Connectathon/360x) |
| Questions and faults, without patient data | [Issues](https://github.com/lp-digitalhealth/ode-360x-adapter/issues) |
