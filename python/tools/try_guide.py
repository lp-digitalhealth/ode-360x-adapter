"""Run the commands of docs/ONBOARDING.md as a new user would: `python python/tools/try_guide.py --files dist --shell bash`
(or `pwsh`, or `powershell` for Windows PowerShell 5.1), or `--docker` for the container.

It takes the commands from the guide itself, so the guide and this test can not drift apart. Each line has to work, and each
command block of the guide has to be used here. `--files` is a folder with the files of a release that is not published yet
(build_release.py): only the address that they are downloaded from is replaced. Without it, the published release is tried.
Not tried: pressing Ctrl+C on Windows (there the bridge is stopped by its process id)."""
import argparse
import base64
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from build_release import REPO, build_package, version

RELEASE = f"https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v{version()}"
OLDER = "0.0.1"        # this code under a lower number, so that there is a new version to take
WINDOWS = os.name == "nt"
# curl: name not found, an error from the server that has the sample (only that command has `-f`), too slow, no secure connection
INTERNET = (6, 22, 28, 35)
CANCEL = "08f-cancel-request"


def blocks(language: str) -> list[tuple[str, str]]:
    """(heading, code) for each block in this language: `bash`, `powershell` or `docker`. A `bash` block that names no
    system counts for all."""
    found, heading, before = [], "", ""
    for part in re.split(r"(^```\w+\n.*?^```$)", (REPO / "docs" / "ONBOARDING.md").read_text(encoding="utf-8"), flags=re.M | re.S):
        if not part.startswith("```"):
            heading = (re.findall(r"^#+ (.+)$", part, re.M) or [heading])[-1]
            before = part
            continue
        kind, code = part[3:-4].split("\n", 1)
        system = (re.findall(r"^(Linux or macOS|Windows \(PowerShell\)|Docker, on every system):$", before, re.M) or [None])[-1]
        if system == "Docker, on every system":
            wanted = language == "docker"
        else:
            wanted = language != "docker" and (kind in (language, "json") or kind == "bash" and system is None)
        if wanted:
            found.append((heading, code))
    return found


class Terminal:
    def __init__(self, shell: str, folder: Path, files: Path | None):
        self.shell, self.folder, self.files, self.bridge = shell, folder, files, None

    def command(self, code: str) -> list[str]:
        """The lines as they are, but the first one that fails ends it."""
        if self.files:
            code = code.replace(RELEASE, self.files.resolve().as_uri())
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

    def wait(self, title: str) -> None:
        """Until a bridge that runs by itself, in a container, answers."""
        for _ in range(60):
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


class Guide:
    """The guide's text and its blocks. It knows which blocks were used."""

    def __init__(self, language: str):
        self.text = (REPO / "docs" / "ONBOARDING.md").read_text(encoding="utf-8")
        self.blocks, self.used = blocks(language), set()

    def step(self, heading: str, holds: str) -> str:
        found = [i for i, (h, code) in enumerate(self.blocks) if h == heading and holds in code]
        assert len(found) == 1, f"the guide has {len(found)} blocks for {heading!r} that hold {holds!r}"
        self.used.add(found[0])
        return self.blocks[found[0]][1]

    def words(self, pattern: str) -> str:
        """A command that stands in a sentence."""
        found = re.findall(pattern, self.text)
        assert len(found) == 1, f"the guide has {len(found)} places for {pattern!r}"
        return found[0]

    def all_used(self) -> None:
        left = [block for i, block in enumerate(self.blocks) if i not in self.used]
        expect(f"every block of the guide was used {left or ''}", not left)


def settings(terminal: Terminal, guide: Guide) -> None:
    terminal.run("Make your settings", guide.step("Make your settings", "bridge.env.example"))
    tokens = re.findall(r"^ODE_ADAPTER_INBOUND_TOKEN=(\w{64})\r?$", (terminal.folder / "bridge.env").read_bytes().decode("utf-8"), re.M)
    expect("bridge.env has one new token", len(tokens) == 1)


def send(terminal: Terminal, guide: Guide) -> dict:
    shown = terminal.run("Send the sample referral", guide.step("Send the sample referral", "curl"))
    expect("it prints 200", shown.split() == ["200"])
    return json.loads((terminal.folder / "answer.json").read_text(encoding="utf-8"))


def prove(terminal: Terminal, guide: Guide) -> None:
    """The tester's `bridge` case, at the commit that the guide names. A step that fails ends the build."""
    shown = terminal.run("Prove that it works", guide.step("Prove that it works", "tester run --case bridge"))
    promised = guide.words(r"at the end `(\d+ of \d+ steps passed, 0 failed\.)`")
    expect("each step passed, as many as the guide says", promised in shown and "FAIL" not in shown)


def follow(terminal: Terminal) -> None:
    folder = terminal.folder
    guide = Guide("bash" if terminal.shell == "bash" else "powershell")
    step = guide.step
    settings(terminal, guide)

    download, make, activate, install, serve = step("Start it with Python", "uvicorn").splitlines()
    if WINDOWS:
        refused = subprocess.run(terminal.command(f"{make}\n{activate}"), cwd=folder, capture_output=True, text=True)
        expect("a new computer refuses Activate.ps1, as the guide says", "running scripts is disabled" in " ".join(refused.stderr.split()))
        activate = guide.words(r"`(Set-ExecutionPolicy [^`]+)`") + "\n" + activate
    terminal.run("Download it", download)
    terminal.start("Start it with Python", "\n".join([make, activate, install, serve]))
    python = folder / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")
    expect("it can reach a FHIR server: httpx is there", subprocess.run([python, "-c", "import httpx"]).returncode == 0)

    def installed() -> str:
        """The version in .venv, by the guide's command."""
        shown = terminal.run("The version", activate + "\n" + step("Take a new version", "pip show"))
        return re.search(r"^Version: (\S+)", shown, re.M)[1]

    where = subprocess.run([python, "-c", "import ode_adapter, uvicorn; print(uvicorn.__file__); print(ode_adapter.__file__)"], cwd=folder, capture_output=True, text=True).stdout
    expect("the bridge is installed in .venv, and not somewhere else", [".venv" in line for line in where.splitlines()] == [True, True])
    expect(f"it is version {version()}", installed() == version())

    expect("the referral was read", send(terminal, guide)["event"] == "request")
    expect("it is in ode-out", (folder / "ode-out" / "REF-2027-008.json").is_file())
    shown = terminal.run("The notes", step("Read the answer", "python -c"))
    promised = guide.words(r"there is one: `([^`]+)`")
    expect("the notes are the one that the guide promises", shown.strip() == promised)
    terminal.run("The original note", step("Get the original note", "python -c"))
    expect("it is the C-CDA", b"<ClinicalDocument" in (folder / "original.xml").read_bytes())
    expect("the second time it is already received", send(terminal, guide)["action"] == "already_received")
    prove(terminal, guide)

    token = step("Send the sample referral", "curl").splitlines()[1]        # "set TOKEN first, as in part 1"
    post = step("Answer the doctor", "curl")

    def call(title: str, example: str, command: str = post) -> dict:
        (folder / "accept.json").write_text(example, encoding="utf-8")
        return json.loads(terminal.run(title, token + "\n" + command))

    answer = call("Accept", next(c for h, c in guide.blocks if h == "Answer the doctor" and '"accepted"' in c and "abort" not in c))
    expect("the accept is packed for the doctor", answer["event"] == "accept" and bool(answer["packaged"]["content"]))
    expect("the result is an interim result", call("A result", step("Answer the doctor", "result_resources"))["event"] == "interim")
    # A request to cancel comes in, by the same command with the next sample
    terminal.run("A request to cancel", step("Send the sample referral", "curl").replace("01-request-coded", CANCEL))
    expect("it is the second file that the guide names", (folder / "ode-out" / "REF-2027-008.update-1.json").is_file())
    expect("the agreement is sent", call("Agree to cancel", step("Answer the doctor", "abort"))["event"] == "cancel-confirmed")
    answer = call("Refer a patient", step("Refer a patient to a doctor", "referral_id"), post.replace("/ode/task-event", "/ode/referral"))
    expect("the dentist's referral is packed", bool(answer["packaged"]["content"]))
    guide.used.update(i for i, (h, c) in enumerate(guide.blocks) if h == "Answer the doctor" and '"accepted"' in c)
    shown = terminal.run("The audit log, safe fields only", step("Report a problem without sending patient data", "python -c"))
    expect("it shows the last actions and no referral number", "'result'" in shown and "REF-2027" not in shown)

    terminal.stop()
    terminal.run("Back up", step("Back up", "mkdir"))
    kept = ("ode-data", "ode-out", "bridge.env")
    for name in kept:        # "To restore, stop the bridge and put the files back": lose them, then do that
        lost = folder / name
        shutil.rmtree(lost) if lost.is_dir() else lost.unlink()
        shutil.move(folder / "backup" / name, lost)

    # "To go back" to an older version, then "Take a new version"
    build_package(folder, OLDER)
    back = guide.words(r"install the file of the version you wrote down: `([^`]+)`").replace("<version>", OLDER)
    terminal.run("Go back", activate + "\n" + back)
    expect("it is the old version", installed() == OLDER)
    (folder / f"ode_360x_adapter-{version()}-py3-none-any.whl").unlink()
    fetch, again = step("Take a new version", ".whl").splitlines()
    terminal.run("Download the new version", fetch)
    terminal.start("Take a new version, and start it", "\n".join([activate, again, serve]))
    expect("it is the new version", installed() == version())
    expect("after the backup is put back, it still knows the referral", send(terminal, guide)["action"] == "already_received")
    guide.all_used()


def follow_docker(terminal: Terminal) -> None:
    folder, guide, plain = terminal.folder, Guide("docker"), Guide("bash")
    for name in ("container", "volume"):
        if subprocess.run(["docker", name, "inspect", "ode-bridge" + ("-data" if name == "volume" else "")], capture_output=True).returncode == 0:
            sys.exit(f"This computer has a {name} of a bridge already. This test would write to it, so it stops.")
    settings(terminal, plain)
    processor = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    link = guide.words(rf"\]\(({re.escape(RELEASE)}/ode-bridge-{re.escape(version())}-{processor}\.tar\.gz)\)")
    terminal.run("Download the image", f"curl -fsSLO {link}")
    try:
        first = guide.step("Or start it with Docker", "docker run").replace("amd64", processor)
        update = guide.step("Take a new version", "docker rm").replace("amd64", processor)
        run = first.splitlines()[-1]
        expect("the update starts it as part 1 does", update.splitlines()[-1] == run)
        expect("only this computer can reach it", " -p 127.0.0.1:8000:8000 " in run)
        subprocess.run(["docker", "image", "rm", f"ode-bridge:{version()}"], capture_output=True)        # only the file may give it
        terminal.run("Start it with Docker", first)
        terminal.wait("Start it with Docker")
        expect("the referral was read", send(terminal, plain)["event"] == "request")
        (folder / "ode-out").mkdir()
        terminal.run("Copy the files out", guide.words(r"make the folder `ode-out` once, then: `([^`]+)`"))
        expect("it is in ode-out", (folder / "ode-out" / "REF-2027-008.json").is_file())
        prove(terminal, plain)
        terminal.run("Back up", guide.step("Back up", "backup-data\ncp bridge.env"))
        expect("the backup has the record, the log, the referral and the settings",
               all((folder / "backup-data" / name).is_file() for name in ("referrals.sqlite3", "audit.jsonl", "fhir/REF-2027-008.json", "bridge.env")))
        (folder / "ode-data").mkdir()
        terminal.run("The log for a report", guide.words(r"copy only the log into it, and work there: `([^`]+)`"))
        expect("the audit log is where the guide's command reads it, and nothing else", [file.name for file in (folder / "ode-data").iterdir()] == ["audit.jsonl"])
        subprocess.run(["docker", "exec", "ode-bridge", "rm", "/data/referrals.sqlite3"], check=True)        # lose the record, then put it back
        restore = guide.step("Back up", "docker cp backup-data")
        expect("the bridge is stopped before its record is put back", restore.startswith("docker stop ode-bridge\n"))
        terminal.run("Restore", restore)
        terminal.wait("Restore")
        expect("after the restore it knows the referral", send(terminal, plain).get("action") == "already_received")

        # A new token, as in "The settings that matter"
        old = (folder / "bridge.env").read_text(encoding="utf-8")
        token = re.search(r"^ODE_ADAPTER_INBOUND_TOKEN=(\w+)", old, re.M)[1]
        (folder / "bridge.env").write_text(old.replace(token, token[::-1]), encoding="utf-8")
        remove = guide.words(r"also the old token\. Run `([^`]+)`")
        terminal.run("Take the new settings", f"{remove}\n{run}")
        terminal.wait("Take the new settings")
        expect("the new token is accepted", send(terminal, plain)["action"] == "already_received")
        refused = urllib.request.Request("http://localhost:8000/360x/inbound", data=b"x", headers={"Authorization": f"Bearer {token}"})
        try:
            status = urllib.request.urlopen(refused, timeout=30).status
        except urllib.error.HTTPError as answer:
            status = answer.code
        expect("the old token is refused", status == 401)

        terminal.run("Take a new version", update)
        terminal.wait("Take a new version")
        expect("the new container still knows the referral", send(terminal, plain)["action"] == "already_received")
        running = subprocess.run(["docker", "exec", "ode-bridge", "python", "-c", "import ode_adapter; print(ode_adapter.__version__)"], capture_output=True, text=True).stdout
        expect(f"it is version {version()}", running.strip() == version())
        subprocess.run(["docker", "tag", f"ode-bridge:{version()}", f"ode-bridge:{OLDER}"], check=True)
        remove, image = re.search(r"With Docker: `([^`]+)`, and then the `docker run` line with `([^`]+)` at its end", guide.text).groups()
        terminal.run("Go back", f"{remove}\n{run.rsplit(' ', 1)[0]} {image.replace('<version>', OLDER)}")
        terminal.wait("Go back")
        expect("the old image still knows the referral", send(terminal, plain)["action"] == "already_received")
        guide.all_used()
    finally:
        subprocess.run(["docker", "rm", "-f", "ode-bridge"], capture_output=True)
        subprocess.run(["docker", "volume", "rm", "ode-bridge-data"], capture_output=True)
        subprocess.run(["docker", "image", "rm", f"ode-bridge:{OLDER}"], capture_output=True)


def main() -> None:
    ask = argparse.ArgumentParser(description=__doc__)
    way = ask.add_mutually_exclusive_group(required=True)
    way.add_argument("--shell", choices=("powershell", "pwsh", "bash"))
    way.add_argument("--docker", action="store_true")
    ask.add_argument("--files", type=Path)
    asked = ask.parse_args()
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 8000)) == 0:
            sys.exit("Something already answers on port 8000. Stop it first.")
    # Started from PowerShell 7, Windows PowerShell would look for its own commands in the wrong place
    os.environ.pop("PSMODULEPATH", None)
    folder = Path(tempfile.mkdtemp(prefix="guide-"))
    terminal = Terminal(asked.shell or "bash", folder, asked.files)
    try:
        (follow_docker if asked.docker else follow)(terminal)
    except BaseException:
        print(f"The folder is kept, to look into it: {folder}", flush=True)
        raise
    finally:
        terminal.stop()
    print(f"\nThe guide works {'with Docker' if asked.docker else 'in ' + asked.shell} on {sys.platform}.")
    shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
