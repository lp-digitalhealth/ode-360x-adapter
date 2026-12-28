"""The core stays zero-dependency; ARex needs only the optional `arex` extra."""
from __future__ import annotations

import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_core_imports_and_dry_run_flow_without_optional_packages():
    code = (
        "import sys\n"
        "for m in ('fastapi','httpx','cryptography','pydantic','starlette'):\n"
        "    sys.modules[m] = None\n"
        "import ode_adapter.plugins, ode_adapter.engine as e\n"
        "from ode_adapter import registry\n"
        "a = e.Adapter(fhir=registry.create('fhir','ohia-test-server', dry_run=True),\n"
        "              codec=registry.create('codec','json-envelope'),\n"
        "              outbound=registry.create('transport','capture'))\n"
        "assert registry.available('fetcher') == ['arex']\n"
        "assert registry.available('publisher') == ['arex-server', 'none']\n"
        "print('ok')\n")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                       text=True, env={**os.environ, "PYTHONPATH": ROOT})
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr


def test_pyproject_declares_arex_extra_and_no_required_deps():
    tomllib = pytest.importorskip("tomllib")
    with open(os.path.join(ROOT, "pyproject.toml"), "rb") as fh:
        meta = tomllib.load(fh)["project"]
    assert meta["dependencies"] == []
    assert meta["license"] == "Apache-2.0"      # setuptools stops accepting a table here on 2027-02-18
    arex = meta["optional-dependencies"]["arex"]
    assert any(d.startswith("cryptography>=42") for d in arex)
    assert any(d.startswith("httpx>=0.27") for d in arex)


def test_there_is_one_version_and_the_guide_and_the_changelog_name_it():
    import ode_adapter
    from ode_adapter.app import app

    version = ode_adapter.__version__
    assert app.version == version
    top = os.path.dirname(ROOT)
    with open(os.path.join(top, "docs", "ONBOARDING.md"), encoding="utf-8") as fh:
        guide = fh.read()
    # Every address and file name of a download, and every image: a forgotten one would install an old version
    named = re.findall(r"releases/download/v([^/]+)/|ode_360x_adapter-(\d[^-]*)-py3|ode-bridge[-:](\d[\d.]*\d)|(?:bridge,|for) version (\d+\.\d+\.\d+)", guide)
    assert len(named) > 10 and {number for found in named for number in found if number} == {version}
    assert len(set(re.findall(r"ohia-facade-tester(?:/archive/|-)([0-9a-f]{40})", guide))) == 1        # one tester for all systems
    with open(os.path.join(top, "CHANGELOG.md"), encoding="utf-8") as fh:
        headings = re.findall(r"^## (.+)$", fh.read(), re.M)
    assert headings[headings[0] == "Next version"] == version       # what is not released yet may stand above it


def test_the_commands_of_the_presentation_are_those_of_the_guide():
    docs = os.path.join(os.path.dirname(ROOT), "docs")
    commands = {}
    for name in ("ONBOARDING.md", "INSTALL_PRESENTATION.md"):
        with open(os.path.join(docs, name), encoding="utf-8") as fh:
            text = fh.read()
        commands[name] = re.findall(r"^```(?:bash|powershell)\n.*?^```$", text, re.M | re.S)
    # The build runs the guide's commands. So the ones that are shown to a team are tried too
    assert len(commands["INSTALL_PRESENTATION.md"]) == 7
    assert set(commands["INSTALL_PRESENTATION.md"]) <= set(commands["ONBOARDING.md"])
    import ode_adapter
    assert f"Version {ode_adapter.__version__} " in text
