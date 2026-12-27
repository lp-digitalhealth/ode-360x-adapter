"""Run the commands of docs/ONBOARDING.md as a new user would: `python python/tools/try_guide.py --shell powershell` (Windows PowerShell 5.1), `pwsh` or `bash`.

It takes the commands from the guide itself, so the guide and this test can not drift apart. Only the address of the
code is replaced, by this checkout. Each line has to work, and each command block of the guide has to be used here.
Not tried: Docker, and pressing Ctrl+C on Windows (there the bridge is stopped by its process id)."""
import argparse
import base64
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CODE = "https://github.com/lp-digitalhealth/ode-360x-adapter.git"
WINDOWS = os.name == "nt"
# curl: name not found, an error from the server that has the sample (only that command has `-f`), too slow, no secure connection
INTERNET = (6, 22, 28, 35)
CANCEL = "08f-cancel-request"


def blocks(language: str) -> list[tuple[str, str]]:
    """(heading, code) for each block in this language. The `bash` blocks that say "on every system" count for all."""
    found, heading, before = [], "", ""
    for part in re.split(r"(^```\w+\n.*?^```$)", (REPO / "docs" / "ONBOARDING.md").read_text(encoding="utf-8"), flags=re.M | re.S):
        if not part.startswith("```"):
            heading = (re.findall(r"^#+ (.+)$", part, re.M) or [heading])[-1]
            before = part
            continue
        kind, code = part[3:-4].split("\n", 1)
        system = (re.findall(r"^(Linux or macOS|Windows \(PowerShell\)|Docker, on every system):$", before, re.M) or [None])[-1]
        if kind == language and system != "Docker, on every system" or kind == "bash" and system is None or kind == "json":
            found.append((heading, code))
    return found


class Terminal:
    def __init__(self, shell: str, folder: Path):
        self.shell, self.folder, self.bridge = shell, folder, None

    def command(self, code: str) -> list[str]:
        """The lines as they are, but the first one that fails ends it."""
        if self.shell == "bash":
            return ["bash", "-c", "set -e\n" + code]
        code = "\n".join(["$ErrorActionPreference = 'Stop'", *(f"{line}\nif ($LASTEXITCODE) {{ exit $LASTEXITCODE }}" for line in code.splitlines() if line.strip())])
        # A new Windows computer does not run scripts. The guide says what to do then, so start like that.
        policy = ["-ExecutionPolicy", "Restricted"] if WINDOWS else []
        return [self.shell, "-NoProfile", "-OutputFormat", "Text", *policy, "-EncodedCommand", base64.b64encode(code.encode("utf-16-le")).decode()]

    def run(self, title: str, code: str) -> str:
        print(f"\n=== {title}\n{code}", flush=True)
        for wait in (10, 30, 60, 0):
            done = subprocess.run(self.command(code), cwd=self.folder, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
            print(done.stdout, done.stderr, f"--- ended with {done.returncode}", sep="\n", flush=True)
            if done.returncode not in INTERNET or not wait:
                break
            print(f"The internet, not the guide: again in {wait} seconds", flush=True)
            time.sleep(wait)
        if done.returncode:
            sys.exit(f"FAILED: {title}")
        return done.stdout

    def start(self, title: str, code: str) -> None:
        print(f"\n=== {title}\n{code}", flush=True)
        group = {} if WINDOWS else {"start_new_session": True}
        self.bridge = started = subprocess.Popen(self.command(code), cwd=self.folder, stdin=subprocess.PIPE, **group)
        started.stdin.write(b"Y\n")        # "If it asks for confirmation, answer Y"
        started.stdin.close()
        for _ in range(300):
            if started.poll() is not None:
                sys.exit(f"FAILED: {title}: it ended with {started.returncode}")
            try:
                urllib.request.urlopen("http://localhost:8000/healthz", timeout=5).read()
                return
            except OSError:
                time.sleep(1)
        sys.exit(f"FAILED: {title}: the bridge does not answer")

    def stop(self) -> None:
        bridge, self.bridge = self.bridge, None
        if bridge is None or bridge.poll() is not None:
            return
        if WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(bridge.pid)], check=True)
        else:
            os.killpg(bridge.pid, signal.SIGINT)
        bridge.wait(30)


def expect(what: str, true: bool) -> None:
    print(("ok      " if true else "FAILED  ") + what, flush=True)
    if not true:
        sys.exit(1)


def git(folder: Path, *words: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *words], capture_output=True, text=True, check=True).stdout.strip()


def follow(terminal: Terminal) -> None:
    text = (REPO / "docs" / "ONBOARDING.md").read_text(encoding="utf-8")
    guide, folder = blocks("bash" if terminal.shell == "bash" else "powershell"), terminal.folder
    used = set()

    def step(heading: str, holds: str) -> str:
        found = [i for i, (h, code) in enumerate(guide) if h == heading and holds in code]
        assert len(found) == 1, f"the guide has {len(found)} blocks for {heading!r} that hold {holds!r}"
        used.add(found[0])
        return guide[found[0]][1]

    terminal.run("Get the code and make your settings", step("Get the code and make your settings", "git clone"))
    tokens = re.findall(r"^ODE_ADAPTER_INBOUND_TOKEN=(\w{64})\r?$", (folder / "bridge.env").read_bytes().decode("utf-8"), re.M)
    expect("bridge.env has one new token", len(tokens) == 1)

    make, activate, install, serve = step("Start it with Python", "uvicorn").splitlines()
    if WINDOWS:
        refused = subprocess.run(terminal.command(f"{make}\n{activate}"), cwd=folder, capture_output=True, text=True)
        expect("a new computer refuses Activate.ps1, as the guide says", "running scripts is disabled" in " ".join(refused.stderr.split()))
        activate = re.search(r"`(Set-ExecutionPolicy [^`]+)`", text)[1] + "\n" + activate
    terminal.start("Start it with Python", "\n".join([make, activate, install, serve]))
    python = folder / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")
    where = subprocess.run([python, "-c", "import ode_adapter, uvicorn; print(uvicorn.__file__, ode_adapter.__file__)"], cwd=folder, capture_output=True, text=True).stdout
    expect("the bridge is installed in .venv, and not somewhere else", ".venv" in where and "ode-360x-adapter" in where)

    def send() -> dict:
        shown = terminal.run("Send the sample referral", step("Send the sample referral", "curl"))
        expect("it prints 200", shown.split() == ["200"])
        return json.loads((folder / "answer.json").read_text(encoding="utf-8"))

    expect("the referral was read", send()["event"] == "request")
    expect("it is in ode-out", (folder / "ode-out" / "REF-2027-008.json").is_file())
    shown = terminal.run("The notes", step("Read the answer", "python -c"))
    promised = re.search(r"there is one: `([^`]+)`", text)[1]
    expect("the notes are the one that the guide promises", shown.strip() == promised)
    terminal.run("The original note", step("Get the original note", "python -c"))
    expect("it is the C-CDA", b"<ClinicalDocument" in (folder / "original.xml").read_bytes())
    expect("the second time it is already received", send()["action"] == "already_received")

    token = step("Send the sample referral", "curl").splitlines()[1]        # "set TOKEN first, as in part 1"
    post = step("Answer the doctor", "curl")

    def call(title: str, example: str, command: str = post) -> dict:
        (folder / "accept.json").write_text(example, encoding="utf-8")
        return json.loads(terminal.run(title, token + "\n" + command))

    answer = call("Accept", next(c for h, c in guide if h == "Answer the doctor" and '"accepted"' in c and "abort" not in c))
    expect("the accept is packed for the doctor", answer["event"] == "accept" and bool(answer["packaged"]["content"]))
    expect("the result is an interim result", call("A result", step("Answer the doctor", "result_resources"))["event"] == "interim")
    # A request to cancel comes in, by the same command with the next sample
    terminal.run("A request to cancel", step("Send the sample referral", "curl").replace("01-request-coded", CANCEL))
    expect("it is the second file that the guide names", (folder / "ode-out" / "REF-2027-008.update-1.json").is_file())
    expect("the agreement is sent", call("Agree to cancel", step("Answer the doctor", "abort"))["event"] == "cancel-confirmed")
    answer = call("Refer a patient", step("Refer a patient to a doctor", "referral_id"), post.replace("/ode/task-event", "/ode/referral"))
    expect("the dentist's referral is packed", bool(answer["packaged"]["content"]))
    used.update(i for i, (h, c) in enumerate(guide) if h == "Answer the doctor" and '"accepted"' in c)
    shown = terminal.run("The audit log, safe fields only", step("Report a problem without sending patient data", "python -c"))
    expect("it shows the last actions and no referral number", "'result'" in shown and "REF-2027" not in shown)

    terminal.stop()
    terminal.run("Back up", step("Back up", "mkdir"))
    kept = ("ode-data", "ode-out", "bridge.env")
    for name in kept:        # "To restore, stop the bridge and put the files back": lose them, then do that
        lost = folder / name
        shutil.rmtree(lost) if lost.is_dir() else lost.unlink()
        shutil.move(folder / "backup" / name, lost)

    code, newest = folder / "ode-360x-adapter", git(REPO, "rev-parse", "HEAD")
    git(code, "reset", "--hard", "HEAD~1")        # so that there is a new version to take
    before = terminal.run("The version", step("Take a new version", "rev-parse")).strip()
    expect("there is a newer version", before != newest)
    pull, again = step("Take a new version", " pull").splitlines()
    terminal.start("Take a new version, and start it", "\n".join([activate, pull, again, serve]))
    expect("it is the newest", git(code, "rev-parse", "HEAD") == newest)
    expect("after the backup is put back, it still knows the referral", send()["action"] == "already_received")
    terminal.stop()
    back = re.search(r"`(git -C ode-360x-adapter checkout) <the version you wrote down>`", text)[1]
    terminal.run("Go back", "\n".join([activate, f"{back} {before}", again]))
    expect("it is the old version", git(code, "rev-parse", "HEAD") == before)
    terminal.run("Before the next update", re.search(r"Before the next update: `([^`]+)`", text)[1])
    expect("it is the newest again", git(code, "rev-parse", "HEAD") == newest)
    left = [guide[i] for i in range(len(guide)) if i not in used and not guide[i][1].startswith("docker ")]
    expect(f"every block of the guide was used, but Docker's {left or ''}", not left)


def main() -> None:
    shell = argparse.ArgumentParser(description=__doc__)
    shell.add_argument("--shell", choices=("powershell", "pwsh", "bash"), required=True)
    shell = shell.parse_args().shell
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 8000)) == 0:
            sys.exit("Something already answers on port 8000. Stop it first.")
    # The guide's address of the code, but the code of this checkout
    os.environ.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0=f"url.{REPO.as_uri()}.insteadOf", GIT_CONFIG_VALUE_0=CODE,
                      GIT_CONFIG_KEY_1="safe.directory", GIT_CONFIG_VALUE_1="*")
    # Started from PowerShell 7, Windows PowerShell would look for its own commands in the wrong place
    os.environ.pop("PSMODULEPATH", None)
    folder = Path(tempfile.mkdtemp(prefix="guide-"))
    terminal = Terminal(shell, folder)
    try:
        follow(terminal)
    except BaseException:
        print(f"The folder is kept, to look into it: {folder}", flush=True)
        raise
    finally:
        terminal.stop()
    print(f"\nThe guide works in {shell} on {sys.platform}.")
    shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
