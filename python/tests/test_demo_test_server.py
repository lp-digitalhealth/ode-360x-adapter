"""samples/demo_test_server.py runs end to end against the in-process stand-in."""
from __future__ import annotations

import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pytest.importorskip("jwt")


def _load():
    spec = importlib.util.spec_from_file_location(
        "demo_test_server", os.path.join(ROOT, "samples", "demo_test_server.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_standin_demo_completes_with_verified_objects(capsys):
    demo = _load()
    res = demo.run_standin()
    assert res["receipt"]["state"] == "complete"
    assert [o["status"] for o in res["receipt"]["objects"]] == ["saved", "saved"]
    assert sorted(res["server"].pulled.values()) == sorted(d for _i, d, _c in res["images"])
    out = capsys.readouterr().out
    assert "receipt state      : complete" in out and "ARex" in out
    assert "test-shared-token" not in out          # the token is never printed
    assert demo.main([]) == 0


def test_live_mode_refuses_to_run_without_configuration(monkeypatch):
    demo = _load()
    for k in ("ODE_ADAPTER_ODE_BASE_URL", "ODE_ADAPTER_ODE_BEARER_TOKEN",
              "ODE_ADAPTER_BRIDGE_PUBLIC_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit) as e:
        demo.main(["--live"])
    assert "ODE_ADAPTER_ODE_BASE_URL" in str(e.value)
