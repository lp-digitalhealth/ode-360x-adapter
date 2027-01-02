"""Mailbox transport: the bridge keeps each message for the practice, which collects it.

For tests with a practice that nobody can post to, for example a program on a desk behind a firewall. It stands for the
mailbox of Direct secure email, which a production bridge uses. The messages are in the bridge's own records
(stores.py, `put_in_mailbox`) and are handed out at GET /360x/outbox/{number}.
"""
from __future__ import annotations

from typing import Any

from ...ports import IheOutboundTransport
from ...registry import register


@register("transport", "mailbox")
class MailboxTransport(IheOutboundTransport):
    holds_for_pickup = True          # the engine puts the message in the records, with the number that it is for

    def send(self, packaged: Any) -> Any:
        raise NotImplementedError("the mailbox is in the bridge's records: the Adapter fills it")
