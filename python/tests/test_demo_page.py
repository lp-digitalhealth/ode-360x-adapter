"""The demo page (node/) builds the 360X messages of the other side itself. Each one must be
a message the bridge accepts. Needs Node.js, which the CI runner has."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import ode_adapter.plugins  # noqa: F401
from ode_adapter import hl7v2, registry
from ode_adapter.engine import Adapter

PAYLOADS = Path(__file__).resolve().parents[2] / "node" / "lib" / "payloads.js"
REPLIES = ["accept", "pcc60-appointment", "pcc61-noshow", "pcc59-interim", "pcc57-outcome"]


def page(expression: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.fail("node is missing") if os.environ.get("CI") else pytest.skip("node is missing")
    code = (f"const P = require({json.dumps(str(PAYLOADS))});"
            f"process.stdout.write(JSON.stringify({expression}));")
    return json.loads(subprocess.run([node, "-e", code], capture_output=True, text=True,
                                     check=True).stdout)


@pytest.fixture
def bridge() -> Adapter:
    return Adapter(fhir=registry.create("fhir", "generic-r4", dry_run=True),
                   codec=registry.create("codec", "json-envelope"),
                   outbound=registry.create("transport", "capture"))


def start_dental(bridge):
    body = page("P.dentalInitiate('REF-UI')")["body"]
    bridge.handle_referral_initiation(referral_id="REF-UI", rich=body)


def test_medical_side_answers_a_dental_referral(bridge):
    start_dental(bridge)
    for reply in REPLIES:
        env = page(f"P.dentalReply('{reply}', 'REF-UI')")["payload"]
        out = bridge.handle_inbound(env)
        assert out["transaction"] == env["transaction"], reply
        assert out["task_id"] == bridge.store.get("REF-UI").task_id
    ep = bridge.store.get("REF-UI")
    assert ep.status == "completed" and len(bridge.store.all()) == 1


def test_medical_side_declines(bridge):
    start_dental(bridge)
    out = bridge.handle_inbound(page("P.dentalReply('decline', 'REF-UI')")["payload"])
    assert (out["event"], out["transaction"]) == ("decline", "PCC-55")


def test_medical_referral_and_dental_answers(bridge):
    env = page("P.medicalInitiate('REF-UI')")["payload"]
    v2 = hl7v2.parse(env["hl7v2"])
    assert v2.get("TQ1", 8) and v2.get("OBR", 31) and v2.orderer.npi
    bridge.handle_inbound(env)
    sent = []
    for reply in REPLIES:
        action = page(f"P.medicalReply('{reply}', 'REF-UI')")
        call = (bridge.handle_appointment_event if action["endpoint"].endswith("appointment-event")
                else bridge.handle_task_event)
        body = action["body"]
        task = [body.pop("task")] if "task" in body else []
        sent.append(call(*task, **body)["event"])
    assert sent == ["accept", "appointment-booked", "no-show", "interim", "outcome"]


def test_medical_side_asks_to_cancel(bridge):
    bridge.handle_inbound(page("P.medicalInitiate('REF-UI')")["payload"])
    out = bridge.handle_inbound(page("P.medicalCancel('REF-UI')")["payload"])
    assert out["action"] == "cancellation_requested"
