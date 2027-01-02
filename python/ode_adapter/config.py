"""Configuration for the 360/ODE Adapter.

Values can be overridden via environment variables (prefix ODE_ADAPTER_).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import re


# --- Pinned dependency versions (see README / architecture spec section 3.9) ---
COW_VERSION = "1.0.0-ballot"          # Clinical Order Workflows (O&O); confirm at pin time
CCDA_ON_FHIR_VERSION = "2.0.0"        # for the C-CDA <-> US Core mappings
US_CORE_VERSION = "6.1.0"
IHE_360X_VERSION = "1.2 (2021-04-14) + US national extension"

# --- Terminology systems ---
SYS_CDT = "http://www.ada.org/cdt"
SYS_LOINC = "http://loinc.org"
SYS_SNOMED = "http://snomed.info/sct"
SYS_SNODENT = "http://www.ada.org/snodent"
SYS_NPI = "http://hl7.org/fhir/sid/us-npi"
SYS_ICD10 = "http://hl7.org/fhir/sid/icd-10-cm"     # diagnoses (diagnose + bill)
SYS_RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"  # medications
SYS_CPT = "http://www.ama-assn.org/go/cpt"          # medical procedures/services
SYS_HCPCS = "http://www.cms.gov/Medicare/Coding/HCPCSReleaseCodeSets"   # as the guide has it
SYS_NUCC = "http://nucc.org/provider-taxonomy"      # provider specialty/taxonomy
SYS_HL7_ACT_CODE = "http://terminology.hl7.org/CodeSystem/v3-ActCode"

# OID -> FHIR system for inbound C-CDA coded elements.
OID_TO_SYSTEM = {
    "2.16.840.1.113883.4.6": SYS_NPI,
    "2.16.840.1.113883.6.96": SYS_SNOMED,
    "2.16.840.1.113883.6.1": SYS_LOINC,
    "2.16.840.1.113883.6.88": SYS_RXNORM,           # RxNorm (medications)
    "2.16.840.1.113883.6.90": SYS_ICD10,            # ICD-10-CM
    "2.16.840.1.113883.6.12": SYS_CPT,              # CPT-4
    "2.16.840.1.113883.6.285": SYS_HCPCS,           # HCPCS Level II
    "2.16.840.1.113883.6.13": SYS_CDT,              # CDT
    "2.16.840.1.113883.6.101": SYS_NUCC,            # NUCC taxonomy
    "2.16.840.1.113883.3.26.1.1": "http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl",     # NCI Thesaurus (routes)
}

SYSTEM_TO_OID = {system: oid for oid, system in OID_TO_SYSTEM.items()}

# The short names that an intake form uses, in small letters without spaces and signs.
_SHORT_NAMES = {
    "icd10": SYS_ICD10, "icd10cm": SYS_ICD10, "snomed": SYS_SNOMED, "snomedct": SYS_SNOMED, "sct": SYS_SNOMED,
    "cdt": SYS_CDT, "cpt": SYS_CPT, "cpt4": SYS_CPT, "hcpcs": SYS_HCPCS, "loinc": SYS_LOINC, "rxnorm": SYS_RXNORM,
}
_ADDRESSES = {re.sub(r"^https?://(www\.)?", "", s).lower(): s for s in OID_TO_SYSTEM.values()}


def code_system(said: str | None) -> str | None:
    """The FHIR system for a short name, an address or an OID. An address that is not known here stays as it
    was sent. None: nobody can tell which system it is, so the code must not get the label of another one."""
    said = str(said or "").strip()
    oid = said.lower().removeprefix("urn:oid:")
    if re.fullmatch(r"[0-2](\.\d+)+", oid):
        return OID_TO_SYSTEM.get(oid, f"urn:oid:{oid}")
    if re.match(r"(https?://|urn:)", said, re.I):
        return _ADDRESSES.get(re.sub(r"^https?://(www\.)?", "", said.lower()).rstrip("/"), said)
    return _SHORT_NAMES.get(re.sub(r"[^a-z0-9]", "", said.lower()))


# How a code of each system is written. Undotted ICD-10-CM is common, but "D0150" can be a CDT code too.
_WRITTEN = {
    SYS_ICD10: r"(?!D\d{4}$)[A-Z]\d[0-9AB]\.?[0-9A-Z]{0,4}",
    SYS_CPT: r"\d{4}[0-9A-Z]",
    SYS_RXNORM: r"\d{1,7}",
}


def system_of(item: dict, usual: str) -> str | None:
    """The system of a code from an intake form. If none is stated, only a code that is written like the `usual`
    system's is taken for one."""
    said = str(item.get("system") or "").strip()
    if said and not (usual == SYS_ICD10 and said.lower() == "icd"):
        return code_system(said)
    return usual if re.fullmatch(_WRITTEN[usual], str(item.get("code") or "").strip().upper()) else None


# --- LOINC document type codes (C-CDA on FHIR document profiles) ---
DOC_REFERRAL_NOTE = "57133-1"         # Referral Note  -> inbound PCC-55
DOC_CONSULTATION_NOTE = "11488-4"     # Consultation Note -> outbound PCC-57 / PCC-59

# --- COW subset (scoped to what 360X supports; see spec/mapping/360x-cow-crosswalk.md) ---
# Referral-id loop key (system used on ServiceRequest.identifier / Task.identifier).
SYS_REFERRAL_ID = "urn:ohia:referral-id"
# HL7's own way to say that a value is not known.
EXT_ABSENT = "http://hl7.org/fhir/StructureDefinition/data-absent-reason"
# ODE referral sub-status axis — the granular, 360X-driven progress axis layered on
# top of Task.status. This is the CodeSystem the ODE contract (openapi.yaml) uses for
# Task.businessStatus. `received`/`scheduled` are the contract's example codes; the
# rest are the additional 360X-driven states this bridge tracks. All are provisional: see Q-4 in
# spec/mapping/for-the-authors.md.
COW_BUSINESS_STATUS_SYSTEM = "http://hl7.org/fhir/us/ode/CodeSystem/ode-referral-sub-status"
COW_BUSINESS_STATUS = {        # the displays are those of the guide: HL7's validator refuses others
    "received":           "Received",
    "scheduled":          "Scheduled",
    "referral-sent":      "Referral Sent",
    "accepted":           "Accepted",
    "declined":           "Declined",
    "pa-approved":        "Prior Authorization Approved",
    "appointment-booked": "Appointment Booked",
    "appointment-noshow": "Appointment No-Show",
    "interim-results":    "Interim Results",
    "outcome-final":      "Outcome Final",
    "cancelled":          "Cancelled",
}
# --- Reply-content value sets ---
# Coded decline reasons -> Task.statusReason (PCC-56 decline). Provisional.
DECLINE_REASON_SYSTEM = "urn:ohia:cow:decline-reason"
DECLINE_REASONS = {
    "out-of-network":    "Provider out of network for this plan",
    "wrong-specialty":   "Wrong specialty for the requested service",
    "insufficient-info": "Insufficient clinical information to accept",
    "capacity":          "No capacity / unable to schedule in time",
    "patient-declined":  "Patient declined the referral",
}
# Kinds of visit, for the words in a PCC-60 comment.
APPOINTMENT_TYPES = {
    "in-person": "In-person visit",
    "tele":      "Telehealth visit",
}
# No-show / reschedule reasons -> Communication.reasonCode (PCC-61). Provisional.
NOSHOW_REASON_SYSTEM = "urn:ohia:cow:noshow-reason"
NOSHOW_REASONS = {
    "no-show":        "Patient did not attend the scheduled appointment",
    "cancelled-late": "Patient cancelled too late to rebook",
    "transport":      "Patient had no transportation",
}
# ODE profile canonical URLs (match the ODE Native contract in openapi.yaml and the ODE
# guide). Unpublished ballot artifacts; flagged provisional.
_ODE_SD = "http://hl7.org/fhir/us/ode/StructureDefinition"

# The referral order (ServiceRequest) — three directional profiles, one per direction
# that involves dental. Each carries its own must-support (see the crosswalk).
PROFILE_ODE_MED_TO_DENTAL = f"{_ODE_SD}/ode-medical-to-dental-referral"
PROFILE_ODE_DENTAL_TO_DENTAL = f"{_ODE_SD}/ode-dental-to-dental-referral"
PROFILE_ODE_DENTAL_TO_MEDICAL = f"{_ODE_SD}/ode-dental-to-medical-referral"
REFERRAL_PROFILE_BY_DIRECTION = {
    "medical-to-dental": PROFILE_ODE_MED_TO_DENTAL,
    "dental-to-dental":  PROFILE_ODE_DENTAL_TO_DENTAL,
    "dental-to-medical": PROFILE_ODE_DENTAL_TO_MEDICAL,
}
# Directions where the *receiving* clinician acts/bills in the medical world: CDT is
# NOT must-support; CPT/HCPCS code is. ICD-10-CM reasonCode is must-support only for medical-to-dental:
# a dentist's diagnosis is text.
MEDICAL_SIDE_DIRECTIONS = {"medical-to-dental", "dental-to-medical"}
DEFAULT_DIRECTION = "medical-to-dental"

# The COW workflow object (Task) and the medication list (List) inherit base FHIR.
PROFILE_ODE_REFERRAL_TASK = f"{_ODE_SD}/ode-referral-task"
PROFILE_ODE_CANCELLATION_TASK = f"{_ODE_SD}/ode-referral-cancellation-task"
PROFILE_ODE_MEDICATION_LIST = f"{_ODE_SD}/ode-medication-list"
PROFILE_ODE_DOCUMENT = f"{_ODE_SD}/ode-referral-documentreference"
MED_LIST_LOINC = "10160-0"   # History of Medication use Narrative (List.code)

PROFILE_COW_TASK = PROFILE_ODE_REFERRAL_TASK

# --- LOINC section codes used for section-level mapping (C-CDA <-> US Core) ---
SECTION_LOINC = {
    "11450-4": "problems",            # -> Condition
    "10160-0": "medications",         # -> MedicationRequest
    "48765-2": "allergies",           # -> AllergyIntolerance
    "30954-2": "results",             # -> Observation / DiagnosticReport
    "47519-4": "procedures",          # -> Procedure
    "42349-1": "reason_for_referral", # -> ServiceRequest.reasonCode + priority
    "18776-5": "plan_of_treatment",   # -> ServiceRequest.code (requested service)
    "48768-6": "payers",              # -> Coverage (insurance / billing)
    "10164-2": "clinical_info",       # -> ServiceRequest.note (HPI / supporting)
}


def _keep_days() -> float:
    value = os.getenv("ODE_ADAPTER_STORE_KEEP_DAYS", "").strip() or "90"
    try:
        days = float(value)
    except ValueError:
        days = -1
    if not days >= 0:                           # "nan" is neither
        raise ValueError(f"ODE_ADAPTER_STORE_KEEP_DAYS must be a number of days, 0 or more, not {value!r}")
    return days


@dataclass
class Settings:
    # Base URL of the ODE Native (FHIR R4) server this adapter drives.
    ode_native_base_url: str = os.getenv(
        "ODE_ADAPTER_ODE_BASE_URL", "http://localhost:8080/fhir")
    # When true, the FHIR backend does not perform HTTP; it echoes the bundle with
    # assigned ids. Lets the demo run with no live FHIR server.
    dry_run: bool = os.getenv("ODE_ADAPTER_DRY_RUN", "true").lower() == "true"
    # --- Plugin selection (plug and play) ---
    fhir_backend: str = os.getenv("ODE_ADAPTER_FHIR_BACKEND", "generic-r4")
    ihe_codec: str = os.getenv("ODE_ADAPTER_IHE_CODEC", "json-envelope")
    ihe_transport: str = os.getenv("ODE_ADAPTER_IHE_TRANSPORT", "capture")
    # --- Medplum backend (SMART Backend Services / OAuth2 client_credentials) ---
    # Only used by the `medplum` FHIR backend. Never logged.
    medplum_client_id: str = os.getenv("ODE_ADAPTER_MEDPLUM_CLIENT_ID", "")
    medplum_client_secret: str = field(
        default_factory=lambda: os.getenv("ODE_ADAPTER_MEDPLUM_CLIENT_SECRET", ""),
        repr=False)
    # Optional; when empty the backend derives it from the base URL origin
    # (<origin>/oauth2/token, stripping the /fhir/R4 FHIR path).
    medplum_token_url: str = os.getenv("ODE_ADAPTER_MEDPLUM_TOKEN_URL", "")
    # Adapter's own identifier, recorded in Provenance/AuditEvent.
    adapter_id: str = os.getenv("ODE_ADAPTER_ID", "ohia-360ode-adapter")
    # Where the `http` outbound transport POSTs packaged 360X messages — point this
    # at the stub 360X server (tools/stub_360x_server.py) or a real receiver.
    ihe_outbound_url: str = os.getenv(
        "ODE_ADAPTER_IHE_OUTBOUND_URL", "http://localhost:9000/360x/receive")
    request_timeout_seconds: float = 30.0

    # --- Who the bridge writes 360X messages for, when it places a referral or books an
    # appointment. 360X identifies practices and numbers by OID. The default is in 2.999,
    # the range reserved for examples: set the practice's own. Numbers are assigned under
    # it: .1 patients, .2 referrals, .3 appointments.
    organization_name: str = field(default_factory=lambda: os.getenv(
        "ODE_ADAPTER_ORGANIZATION_NAME", "Example Dental Practice"))
    organization_oid: str = field(default_factory=lambda: os.getenv(
        "ODE_ADAPTER_ORGANIZATION_OID", "2.999.1"))

    # --- `file` backend: where it writes one Bundle for each referral ---
    output_dir: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_OUTPUT_DIR", "./ode-out"))
    # --- The record of each referral (stores.py) ---
    # The SQLite file. Empty = in memory only: after a restart the bridge knows no referral.
    store_file: str = field(default_factory=lambda: os.getenv(
        "ODE_ADAPTER_STORE_FILE", "./ode-data/referrals.sqlite3"))
    # How long a record is kept after its referral closes.
    store_keep_days: float = field(default_factory=lambda: _keep_days())
    # The audit log (audit.py). Empty = none.
    audit_file: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_AUDIT_FILE", "./ode-data/audit.jsonl"))
    # The shared token a sender signs in with at POST /360x/inbound. Empty = every push is
    # refused, so a bridge can not be left open by mistake. Never logged.
    inbound_token: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_INBOUND_TOKEN", ""), repr=False)
    # The largest inbound message or package taken, zipped and unzipped.
    inbound_max_bytes: int = field(default_factory=lambda: int(
        os.getenv("ODE_ADAPTER_INBOUND_MAX_BYTES", str(25 * 1024 * 1024))))

    # --- `ohia-test-server` backend (spec/contract/ohia-test-server.md) ---
    # Shared access token, sent as `Authorization: Bearer <token>`. NEVER logged or
    # echoed in an error (repr=False keeps it out of dumps of this object too).
    ode_native_bearer_token: str = field(
        default_factory=lambda: os.getenv("ODE_ADAPTER_ODE_BEARER_TOKEN", ""),
        repr=False)
    # receive -> POST /ode/receive/{use_case} | hie -> POST /hie/connie/fhir |
    # store -> POST /fhir (a plain transaction: stored, no ARex callback).
    ode_delivery: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_ODE_DELIVERY", "receive"))
    ode_use_case: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_ODE_USE_CASE", "uc03"))

    # --- Attachments (spec/mapping/attachments.md) ---
    # "inline" | "arex". Empty = the spec default: `arex` for the ohia-test-server
    # backend, `inline` otherwise (see resolved_attachment_delivery()).
    attachment_delivery: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_ATTACHMENT_DELIVERY", ""))
    attachment_embed_max_bytes: int = field(default_factory=lambda: int(
        os.getenv("ODE_ADAPTER_ATTACHMENT_EMBED_MAX_BYTES", str(512 * 1024))))
    attachment_inbound_max_bytes: int = field(default_factory=lambda: int(
        os.getenv("ODE_ADAPTER_ATTACHMENT_INBOUND_MAX_BYTES", str(512 * 1024))))
    capability_link_ttl_days: float = field(default_factory=lambda: float(
        os.getenv("ODE_ADAPTER_CAPABILITY_LINK_TTL_DAYS", "7")))
    # HMAC key for capability links. Empty = a random per-process key (links stop
    # working on restart; set it for any real deployment). Never logged.
    capability_link_secret: str = field(
        default_factory=lambda: os.getenv("ODE_ADAPTER_CAPABILITY_LINK_SECRET", ""),
        repr=False)
    # Base for capability links AND the bridge's ARex content URLs. MUST be https and
    # public in arex mode (the receiver refuses anything else).
    bridge_public_base_url: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_BRIDGE_PUBLIC_BASE_URL", ""))

    # --- ARex (consumer + content server) ---
    # The bridge's ARex client id; empty = the adapter id.
    arex_client_id: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_AREX_CLIENT_ID", ""))
    # Signing key: a path to a PEM file, or the PEM itself. Never logged. The public
    # half is served at <bridge_public_base_url>/arex/jwks.json.
    arex_private_key: str = field(
        default_factory=lambda: os.getenv("ODE_ADAPTER_AREX_PRIVATE_KEY", ""),
        repr=False)
    arex_kid: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_AREX_KID", ""))
    arex_manifest_ttl_days: float = field(default_factory=lambda: float(
        os.getenv("ODE_ADAPTER_AREX_MANIFEST_TTL_DAYS", "30")))
    # TEST ONLY: allow http and non-public addresses. Production MUST leave false.
    arex_allow_insecure_targets: bool = field(default_factory=lambda: os.getenv(
        "ODE_ADAPTER_AREX_ALLOW_INSECURE_TARGETS", "false").lower() == "true")
    # Content server: client registry (JSON like the test server's clients.json),
    # where bytes are stored, which client/organization receives manifests.
    arex_clients_file: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_AREX_CLIENTS_FILE", ""))
    arex_data_dir: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_AREX_DATA_DIR", "./arex-data"))
    arex_receiver_client_id: str = field(default_factory=lambda: os.getenv(
        "ODE_ADAPTER_AREX_RECEIVER_CLIENT_ID", "ohia-test-server"))
    # Plugin selection for the two ARex ports. Empty = fetcher "arex"; publisher
    # "arex-server" when attachment delivery is arex, else "none".
    content_fetcher: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_CONTENT_FETCHER", "arex"))
    content_publisher: str = field(default_factory=lambda: os.getenv("ODE_ADAPTER_CONTENT_PUBLISHER", ""))

    def resolved_attachment_delivery(self) -> str:
        if self.attachment_delivery:
            return self.attachment_delivery.lower()
        return "arex" if self.fhir_backend == "ohia-test-server" else "inline"

    def resolved_arex_client_id(self) -> str:
        return self.arex_client_id or self.adapter_id

    def resolved_content_publisher(self) -> str:
        if self.content_publisher:
            return self.content_publisher
        return "arex-server" if self.resolved_attachment_delivery() == "arex" else "none"


settings = Settings()


def patient_numbers_oid(rich: dict) -> str:
    """Who gave the patient's number in a referral that the dental side places: the practice itself."""
    return rich.get("patient_numbers_oid") or f"{settings.organization_oid}.1"
