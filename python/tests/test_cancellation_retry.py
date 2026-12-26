"""A confirmed cancellation whose FHIR write failed (issue 32)."""
from __future__ import annotations

import pytest

from test_adapter import _adapter, _pcc55, _task, build_cancellation


@pytest.mark.parametrize("fails, on_its_own_task", [
    ("update_task_status", False), ("update_request_status", False), ("update_request_status", True)])
def test_a_confirmed_cancellation_whose_fhir_write_failed_can_be_finished(monkeypatch, fails, on_its_own_task):
    """The other side was told. The second try closes the FHIR, and sends nothing again."""
    a = _adapter()
    a.handle_inbound(_pcc55("REF-CX"))
    asked = a.handle_inbound(build_cancellation("REF-CX"))["resources"][0]
    answer = _task("cancelled", "REF-CX") if on_its_own_task else {**_task("accepted", "REF-CX"), "code": asked["code"]}
    good, wrote = getattr(a.fhir, fails), []

    def down(*args, **kw):
        raise ConnectionError("the FHIR server is down")
    monkeypatch.setattr(a.fhir, fails, down)
    with pytest.raises(ConnectionError):
        a.handle_task_event(answer)
    assert len(a.outbound.sent) == 1 and a.store.get("REF-CX").cancellation == "closing"
    assert a.handle_inbound(build_cancellation("REF-CX"))["action"] == "cancellation_already_confirmed"
    assert a.handle_task_event(_task("completed", "REF-CX"))["action"] == "no_outbound_for_status"     # nothing else is sent

    monkeypatch.setattr(a.fhir, fails, lambda *args, **kw: wrote.append(args) or good(*args, **kw))
    out = a.handle_task_event(answer)
    assert out["action"] == "cancellation_closed" and "No message was sent" in out["loss_notes"][0]
    assert len(a.outbound.sent) == 1 and wrote and a.store.get("REF-CX").cancellation == "confirmed"
    if not on_its_own_task:
        with pytest.raises(ValueError, match="no cancellation is waiting"):
            a.handle_task_event(answer)


def test_the_record_waits_for_the_fhir_server_also_with_nothing_kept(monkeypatch):
    """With 0 days to keep, a closed referral is deleted at once; but not one that still has to be closed."""
    a = _adapter()
    a.store.keep_days = 0
    a.handle_inbound(_pcc55("REF-CX"))
    asked = a.handle_inbound(build_cancellation("REF-CX"))["resources"][0]
    answer = {**_task("accepted", "REF-CX"), "code": asked["code"]}
    good = a.fhir.update_task_status

    def down(*args, **kw):
        raise ConnectionError("the FHIR server is down")
    monkeypatch.setattr(a.fhir, "update_task_status", down)
    with pytest.raises(ConnectionError):
        a.handle_task_event(answer)
    monkeypatch.setattr(a.fhir, "update_task_status", good)
    assert a.handle_task_event(answer)["action"] == "cancellation_closed"
    a.store.delete_old()
    assert a.store.get("REF-CX") is None
