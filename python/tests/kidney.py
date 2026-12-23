"""Where the reference 360X messages are (ohia-test-data, kidney referral), and how tests read them.

They are read as they are, and never changed to make a test pass: $ODE_TEST_DATA_DIR, or a
checkout of ohia-test-data beside this repository. CI pins the commit (.github/workflows/ci.yml).
"""
from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest

import ode_adapter.plugins  # noqa: F401
from ode_adapter import registry
from ode_adapter.engine import Adapter

DATA = Path(os.environ.get("ODE_TEST_DATA_DIR")
            or Path(__file__).resolve().parents[3] / "ohia-test-data")
SET = DATA / "2026-CMS-Connectathon" / "360x"
MESSAGES = SET / "uc08-kidney"
REFERRAL = "REF-2027-008"
REQUESTS = ["01-request-coded", "02-request-semi-structured", "03a-request-text-in-ccda",
            "03b-request-pdf-in-ccda", "03c-request-plain-letter"]


def need_messages():
    if not MESSAGES.is_dir():
        where = f"no reference messages at {MESSAGES}; set ODE_TEST_DATA_DIR"
        pytest.fail(where) if os.environ.get("CI") else pytest.skip(where)


def raw(folder: str) -> str:
    return (MESSAGES / folder / "message.hl7").read_bytes().decode("utf-8")


def envelope(folder: str) -> dict:
    """The message with its document, and no transaction label: the message must do."""
    docs = []
    for name, mime in (("document.xml", "text/xml"), ("letter.txt", "text/plain")):
        file = MESSAGES / folder / name
        if file.exists():
            docs.append({"id": "DOC00002.XML" if mime == "text/xml" else name, "mime_type": mime,
                         "encoding": "base64", "content": base64.b64encode(file.read_bytes()).decode()})
    return {"direct_message_id": "<m@x>", "submission_set_id": "s", "hl7v2": raw(folder),
            "sender_direct_address": "kidney@x", "recipient_direct_address": "dental@y", "documents": docs}


def package(folder: str) -> bytes:
    return (MESSAGES / folder / "package.zip").read_bytes()


def adapter(*folders: str, fhir=None) -> Adapter:
    a = Adapter(fhir=fhir or registry.create("fhir", "generic-r4", dry_run=True),
                codec=registry.create("codec", "json-envelope"),
                outbound=registry.create("transport", "capture"))
    for folder in folders:
        a.handle_inbound(envelope(folder))
    return a
