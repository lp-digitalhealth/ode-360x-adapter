"""Run the commands of docs/ONBOARDING.md as a new user would: `python python/tools/try_guide.py --shell powershell` (Windows PowerShell 5.1), `pwsh` or `bash`.

It takes the commands from the guide itself, so the guide and this test can not drift apart. Only the address of the
code is replaced, by this checkout. Not tried: Docker, and pressing Ctrl+C (the bridge is stopped by its process id)."""
import argparse
import base64
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CODE = "https://github.com/lp-digitalhealth/ode-360x-adapter.git"
WINDOWS = os.name == "nt"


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
        self.shell, self.folder = shell, folder

    def command(self, code: str) -> list[str]:
        if self.shell == "bash":
            return ["bash", "-c", code]
        # A new Windows computer does not run scripts. The guide says what to do then, so start like that.
        policy = ["-ExecutionPolicy", "Restricted"] if WINDOWS else []
        return [self.shell, "-NoProfile", *policy, "-EncodedCommand", base64.b64encode(code.encode("utf-16-le")).decode()]

    def run(self, title: str, code: str) -> str:
        print(f"\n=== {title}\n{code}", flush=True)
        done = subprocess.run(self.command(code), cwd=self.folder, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        print(done.stdout, done.stderr, f"--- ended with {done.returncode}", sep="\n", flush=True)
        if done.returncode:
            sys.exit(f"FAILED: {title}")
        return done.stdout

    def start(self, title: str, code: str) -> subprocess.Popen:
        print(f"\n=== {title}\n{code}", flush=True)
        group = {} if WINDOWS else {"start_new_session": True}
        started = subprocess.Popen(self.command(code), cwd=self.folder, **group)
        for _ in range(300):
            if started.poll() is not None:
                sys.exit(f"FAILED: {title}: it ended with {started.returncode}")
            try:
                urllib.request.urlopen("http://localhost:8000/healthz", timeout=5).read()
                return started
            except OSError:
                time.sleep(1)
        sys.exit(f"FAILED: {title}: the bridge does not answer")


def stop(process: subprocess.Popen) -> None:
    if WINDOWS:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], check=True)
    else:
        os.killpg(process.pid, signal.SIGINT)
    process.wait(30)


def expect(what: str, true: bool) -> None:
    print(("ok      " if true else "FAILED  ") + what, flush=True)
    if not true:
        sys.exit(1)


def main() -> None:
    shell = argparse.ArgumentParser(description=__doc__)
    shell.add_argument("--shell", choices=("powershell", "pwsh", "bash"), required=True)
    shell = shell.parse_args().shell
    guide = blocks("bash" if shell == "bash" else "powershell")

    def step(heading: str, starts: str) -> str:
        found = [code for h, code in guide if h == heading and code.startswith(starts)]
        assert len(found) == 1, f"the guide has {len(found)} blocks for {heading!r} that begin with {starts!r}"
        return found[0]

    folder = Path(tempfile.mkdtemp(prefix="guide-"))
    terminal = Terminal(shell, folder)
    # The guide's address of the code, but the code of this checkout
    os.environ.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0=f"url.{REPO.as_uri()}.insteadOf", GIT_CONFIG_VALUE_0=CODE,
                      GIT_CONFIG_KEY_1="safe.directory", GIT_CONFIG_VALUE_1="*")

    terminal.run("Get the code and make your settings", step("Get the code and make your settings", "git clone"))
    tokens = re.findall(r"^ODE_ADAPTER_INBOUND_TOKEN=(\w{64})\r?$", (folder / "bridge.env").read_bytes().decode("utf-8"), re.M)
    expect("bridge.env has one new token", len(tokens) == 1)

    begin = step("Start it with Python", "python")
    if WINDOWS:
        refused = subprocess.run(terminal.command("python -m venv .venv\n.\\.venv\\Scripts\\Activate.ps1"), cwd=folder, capture_output=True, text=True)
        expect("a new computer refuses Activate.ps1, as the guide says", "running scripts is disabled" in " ".join(refused.stderr.split()))
        allow = re.search(r"`(Set-ExecutionPolicy [^`]+)`", (REPO / "docs" / "ONBOARDING.md").read_text(encoding="utf-8"))[1]
        begin = f"{allow}\n{begin}"
    bridge = terminal.start("Start it with Python", begin)

    def send() -> dict:
        shown = terminal.run("Send the sample referral", step("Send the sample referral", "curl"))
        expect("it prints 200", shown.split() == ["200"])
        return json.loads((folder / "answer.json").read_text(encoding="utf-8"))

    expect("the referral was read", send()["event"] == "request")
    expect("it is in ode-out", (folder / "ode-out" / "REF-2027-008.json").is_file())
    shown = terminal.run("The notes", step("Read the answer", "python -c"))
    promised = re.search(r"there is one: `([^`]+)`", (REPO / "docs" / "ONBOARDING.md").read_text(encoding="utf-8"))[1]
    expect("the notes are the one that the guide promises", shown.strip() == promised)
    terminal.run("The original note", step("Get the original note", "python -c"))
    expect("it is the C-CDA", b"<ClinicalDocument" in (folder / "original.xml").read_bytes())
    expect("the second time it is already received", send()["action"] == "already_received")

    accept = next(code for h, code in guide if h == "Answer the doctor" and '"accepted"' in code and "abort" not in code)
    (folder / "accept.json").write_text(accept, encoding="utf-8")
    token = step("Send the sample referral", "curl").splitlines()[1]        # "set TOKEN first, as in part 1"
    shown = terminal.run("Accept", token + "\n" + step("Answer the doctor", "curl"))
    expect("the accept is packed for the doctor", json.loads(shown)["event"] == "accept" and bool(json.loads(shown)["packaged"]["content"]))
    shown = terminal.run("The audit log, safe fields only", step("Report a problem without sending patient data", "python -c"))
    expect("it shows the last actions and no referral number", "'result'" in shown and "REF-2027" not in shown)

    stop(bridge)
    terminal.run("Back up", step("Back up", "mkdir"))
    expect("the copy has all three", all((folder / "backup" / n).exists() for n in ("bridge.env", "ode-data/referrals.sqlite3", "ode-out/REF-2027-008.json")))
    version = terminal.run("The version", step("Take a new version", "git -C ode-360x-adapter rev-parse")).strip()
    expect("it is this checkout", version == subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip())
    # "Install it in the same Python environment", then start it: the last lines of the guide's first start
    activate, serve = begin.splitlines()[-3], begin.splitlines()[-1]
    allowed = begin.splitlines()[0] if WINDOWS else ""
    bridge = terminal.start("Take a new version, and start it", "\n".join([allowed, activate, step("Take a new version", "git -C ode-360x-adapter pull").rstrip(), serve]))
    expect("after a restart it still knows the referral", send()["action"] == "already_received")
    stop(bridge)
    print(f"\nThe guide works in {shell} on {sys.platform}.")


if __name__ == "__main__":
    main()
