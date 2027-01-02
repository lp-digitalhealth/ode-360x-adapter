"""Layer 2 — what each 360X message means for the ODE referral, and the reverse.

The names on the left (`accept`, `decline`, ...) are the events of `hl7v2.EVENTS`: what a
message says, read from the message itself. The table people read is
spec/mapping/transactions.md.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

# Event -> 360X transaction. The first answer, accept or decline, is part of PCC-55; a
# decline is PCC-56 only when it comes after an accept (see `transaction`).
_TRANSACTION = {
    "request": "PCC-55", "accept": "PCC-55", "decline": "PCC-55",
    "interim": "PCC-59", "outcome": "PCC-57",
    "cancel-request": "PCC-58", "cancel-confirmed": "PCC-58",
    "appointment-booked": "PCC-60", "appointment-moved": "PCC-60",
    "appointment-cancelled": "PCC-60", "no-show": "PCC-61",
}
TRANSACTIONS = ("PCC-55", "PCC-56", "PCC-57", "PCC-58", "PCC-59", "PCC-60", "PCC-61")
# Events that come with a clinical document.
WITH_DOCUMENT = ("request", "interim", "outcome")


def transaction(event: str, *, accepted: bool) -> str:
    return "PCC-56" if event == "decline" and accepted else _TRANSACTION[event]


@dataclass(frozen=True)
class ReplyDecision:
    task_status: str            # Task.status
    business_status: str        # Task.businessStatus, from the guide's code system
    request_status: str         # ServiceRequest.status


REPLIES = {
    "accept":                ReplyDecision("accepted", "accepted", "active"),
    # Clinical Order Workflows: only who placed the order closes it. It stays open, for another practice.
    "decline":               ReplyDecision("rejected", "declined", "active"),
    "interim":               ReplyDecision("in-progress", "interim-results", "active"),
    "outcome":               ReplyDecision("completed", "outcome-final", "completed"),
    "cancel-confirmed":      ReplyDecision("cancelled", "cancelled", "revoked"),
    "appointment-booked":    ReplyDecision("in-progress", "appointment-booked", "active"),
    "appointment-moved":     ReplyDecision("in-progress", "appointment-booked", "active"),
    # The guide has no code for a cancelled appointment: the referral is still accepted.
    "appointment-cancelled": ReplyDecision("in-progress", "accepted", "active"),
    "no-show":               ReplyDecision("in-progress", "appointment-noshow", "active"),
}


def reply(event: str, *, accepted: bool) -> ReplyDecision:
    """What an answer does to the FHIR. Clinical Order Workflows: who accepted and then can not do it has a
    Task that failed. FHIR keeps `rejected` for a no before any work."""
    decision = REPLIES[event]
    return replace(decision, task_status="failed") if event == "decline" and accepted else decision


def task_event(status: str, *, interim: bool = False, accepted: bool = False,
               initiated_by: str | None = None, cancel_requested: bool = False) -> str | None:
    """The 360X event for a change of the coordination Task. None: nothing to send."""
    if status in ("accepted", "in-progress"):
        return "interim" if interim else None if accepted else "accept"
    if status in ("rejected", "failed"):
        return "decline"
    if status == "completed":
        return "outcome"
    if status == "cancelled":
        if initiated_by != "medical":
            return "cancel-request"       # the dental side placed it, and asks to stop
        # The dental side did not place it, so it cannot cancel it: it agrees to the
        # sender's request, or it withdraws.
        return "cancel-confirmed" if cancel_requested else "decline"
    return None


def cancellation_task_event(status: str) -> str | None:
    """The 360X event for the receiver's answer on the cancellation Task. 360X has no
    message for "no": the receiver carries on and sends its next message."""
    return "cancel-confirmed" if status in ("accepted", "completed") else None
