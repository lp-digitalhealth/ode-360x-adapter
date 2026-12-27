"""Ports — the abstract interfaces the mapping core depends on.

Ports-and-adapters (hexagonal) design: the engine and the C-CDA<->FHIR mapping
never import a concrete FHIR server or a concrete transport. They depend only on
these interfaces. Concrete implementations live in `ode_adapter/plugins/` and are
selected at runtime by name (see registry.py + config.py). This is what makes the
adapter "plug and play": swap servers or transports without touching the core.

Five ports:
  FhirBackend          — the ODE Native (FHIR R4) side
  IheCodec             — packaging: bytes/dict <-> envelope (XDM, XDR, JSON)
  IheOutboundTransport — sending an outbound 360X message (Direct, HTTP, file)
  ContentFetcher       — pull attachment content (ARex consumer)
  ContentPublisher     — publish attachment content (ARex content server)
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable

from .xdm import InboundEnvelope, OutboundEnvelope


class BackendError(RuntimeError):
    """A FHIR backend refused or failed a call (HTTP 5xx / 401). The message never
    contains credentials. The HTTP face maps it to 502. `gone`: the FHIR server itself says, in
    FHIR, that it does not have this resource. A gateway also answers 404 when the server is down."""

    def __init__(self, message: str, status: int | None = None, *, gone: bool = False):
        super().__init__(message)
        self.status = status
        self.gone = gone


class BackendBadInput(ValueError):
    """The backend judged the payload unusable (HTTP 413/415/422). Never retry. The
    HTTP face maps it to 422 like any other bad input."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class FhirBackend(ABC):
    """Drives an ODE Native FHIR R4 server. One implementation per server flavor."""

    name: str = "fhir-backend"

    @abstractmethod
    def submit_referral_bundle(self, bundle: dict) -> dict:
        """Persist a transaction Bundle; return a transaction-response Bundle."""

    @abstractmethod
    def update_task_status(self, task_id: str, status: str,
                           reason: str | None = None,
                           business_status: str | None = None,
                           outputs: list[dict] | None = None,
                           *, owner: str | dict | None = None,
                           status_reason: dict | None = None,
                           note: str | None = None,
                           period_end: str | None = None) -> dict:
        """Transition a Task (e.g. -> cancelled on inbound PCC-58).

        COW subset: `business_status` sets Task.businessStatus (granular 360X
        progress) and `outputs` becomes Task.output (result/outcome references).

        Reply content (all optional, backward compatible):
          `owner`         -> Task.owner (accepting provider; str ref or Reference)
          `status_reason` -> Task.statusReason (coded CodeableConcept; overrides
                             the free-text `reason`)
          `note`          -> appended to Task.note (acknowledgment / comment)
          `period_end`    -> Task.restriction.period.end (expected timeframe)
        """

    def update_request_status(self, request_id: str, status: str,
                              reason: str | None = None) -> dict:
        """Transition a ServiceRequest (COW authorization lifecycle:
        active -> completed/revoked). Optional; default is a no-op echo."""
        return {"resourceType": "ServiceRequest", "id": request_id, "status": status}

    @abstractmethod
    def get_task(self, task_id: str) -> dict:
        ...

    def fetch_results(self, task_id: str) -> list[dict]:
        """Result resources for a completed/updated Task. Optional."""
        return []

    def read(self, address: str) -> dict | None:
        """The resource at "Type/id" on this server. Optional: the default reads nothing. Raises if the server refuses."""
        return None

    # The address that stands before "Type/id" on this server: a full address elsewhere is not read from here.
    fhir_address: str = ""

    # Where `find_by_referral` reads from, for people: fhir-server | file | dry-run.
    reads_from: str = "fhir-server"
    # Set to False when `update_task_status` and `update_request_status` write nothing (as the
    # default `update_request_status` below): the audit log then does not say that they did.
    writes_status: bool = True

    def find_by_referral(self, referral_id: str) -> list[dict]:
        """The resources the bridge wrote for this referral, read back from where they went.
        Optional; default empty. The bridge itself keeps no copy."""
        return []

    def get_receipt(self, receipt_id: str, *, wait: bool = False) -> dict | None:
        """Optional: the delivery receipt a backend issued for a submitted bundle (the
        `ohia-test-server` ARex callback result). Default None (no receipts)."""
        return None

    def watch_tasks(self, handler: Callable[[dict], None]) -> None:
        """Subscribe to Task changes (FHIR Subscriptions) or poll. Optional.
        Out of scope per the crosswalk; the bridge is message-driven."""
        raise NotImplementedError(f"{self.name} does not implement watch_tasks")


class IheCodec(ABC):
    """Packaging port: turn wire bytes (or a pre-unpacked dict) into an
    InboundEnvelope, and an OutboundEnvelope into wire bytes/dict."""

    name: str = "ihe-codec"

    @abstractmethod
    def unpack(self, raw: bytes | str | dict) -> InboundEnvelope:
        ...

    @abstractmethod
    def pack(self, envelope: OutboundEnvelope) -> Any:
        ...


class IheOutboundTransport(ABC):
    """Sends a packaged outbound 360X message to the medical side."""

    name: str = "ihe-transport"

    def check(self) -> None:
        """Raises if this transport can not send at all. Asked before anything is written."""

    @abstractmethod
    def send(self, packaged: Any) -> Any:
        ...


# --------------------------------------------------------------------------- #
# Attachments (ARex) ports — see spec/mapping/attachments.md
# --------------------------------------------------------------------------- #
@dataclass
class ContentEntry:
    """One content object as declared by a manifest's content entry."""
    id: str
    url: str
    content_type: str | None = None
    size: int | None = None
    sha256: str | None = None
    name: str | None = None


@dataclass
class Finding:
    code: str
    message: str

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


@dataclass
class PulledObject:
    """Per-object result. `data` is set ONLY when the bytes were verified (status
    `saved`). `content_type` is classified from the bytes, never the declaration."""
    entry_id: str
    status: str            # saved | digest-mismatch | size-mismatch | refused |
    #                        not-pulled | http-<status> | error
    content_type: str | None = None
    size: int = 0
    sha256: str | None = None
    data: bytes | None = None


@dataclass
class PullResult:
    state: str = "complete"             # complete | stopped
    stopped_because: str | None = None
    findings: list[Finding] = field(default_factory=list)
    objects: list[PulledObject] = field(default_factory=list)

    def finding_codes(self) -> list[str]:
        return [f.code for f in self.findings]


class ContentFetcher(ABC):
    """ARex content consumer: discovery, assertion, one token per manifest, published
    manifest check, objects, digest + size verification. Never raises for a gap the
    draft leaves open: it returns findings."""

    name: str = "content-fetcher"

    @abstractmethod
    def pull(self, manifest_id: str, arex_base: str | None,
             entries: list[ContentEntry], *,
             embedded_manifest: dict | None = None) -> PullResult:
        ...


@dataclass
class PublishObject:
    data: bytes
    content_type: str | None = None
    name: str | None = None


@dataclass
class PublishResult:
    manifest_id: str
    manifest: dict                      # the arex-manifest List
    entries: list[dict]                 # arex-content-entry DocumentReferences
    expires: str                        # ISO instant (arex-expires)
    client_id: str


class ContentPublisher(ABC):
    """ARex content server side: stores bytes, mints ids and URLs, serves them."""

    name: str = "content-publisher"
    #: True when the publisher actually serves content (so the HTTP face is mounted).
    serves_content: bool = False

    @abstractmethod
    def publish(self, referral_id: str, requesting_organization: str,
                receiver_client_id: str, objects: list[PublishObject], **kwargs
                ) -> PublishResult:
        ...

    @abstractmethod
    def retract(self, manifest_id: str) -> None:
        ...
