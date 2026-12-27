"""The core stays zero-dependency; ARex needs only the optional `arex` extra."""
from __future__ import annotations

import os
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
