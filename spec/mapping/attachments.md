# Attachments & supporting images

How supporting information — images (intraoral photos, radiographs, dosimetry maps),
PDFs, additional documents — moves across the ODE/360X boundary. This is an **ODE
bridge convention**: neither 360X nor CDex defines the cross-paradigm linking below,
so the adapter owns it.

**Revision (ARex).** The ODE side now moves attachments with **ARex** (the draft
*Attachment Reference Exchange* specification, v0.2.0): the referral carries a
**manifest** (a FHIR `List`) that points at each object by URL with a SHA-256
digest, and the receiver **pulls** each object with a short-lived, single-manifest
token. This replaces the earlier plan of a Da Vinci CDex `$submit-attachment` push
and a bridge "service credentials" pull. The OHIA test server
(`lp-digitalhealth/ohia-fhir-test-server`) is the first ARex implementation the
bridge talks to; its behavior is recorded in
[`../contract/ohia-test-server.md`](../contract/ohia-test-server.md).

ARex is a **draft**. Where the draft is silent (the `authorization_details` type
value, the key source for the manifest signature), the choices below follow the test
server and are **provisional**; see *Open items*.

## Background: the 360X constraint

Every 360X transaction is an IHE XDM package limited to **"simple part" documents**,
and each clinical transaction carries exactly **two Document Entries — the HL7 v2
workflow message and one CDA clinical document**. There is no separate attachment
slot, and the Referral Request content table explicitly marks *Diagnostic Imaging
Report* as N/A. The only conformant way to put an image *inside* 360X is to embed it
in that single CDA as base64 (`observationMedia`, referenced from the narrative), or
to carry a link in it.

On the ODE Native (FHIR) side there is no such limit. An attachment is a
**DocumentReference** whose content is either inline bytes (`attachment.data`) or a
retrievable pointer (`attachment.url`). With ARex the pointer is an ARex content URL,
and the DocumentReference is a **content entry** listed by a manifest.

## Terms

| Term | Meaning |
|---|---|
| **Manifest** | An ARex `List` (profile `arex-manifest`): the set of objects that belong together for one referral, the requesting organization, an expiry (`arex-expires`), a status, and a transaction identifier (the referral id, system `urn:ohia:referral-id`). |
| **Content entry** | A `DocumentReference` (profile `arex-content-entry`): one object, with `content.attachment.url`, `contentType`, `size`, and a SHA-256 digest in the `arex-digest` extension. |
| **Content server** | Serves a manifest and its objects behind ARex tokens. |
| **Content consumer** | Pulls a manifest's objects: discovery, token, manifest, objects, digest check. |

The bridge plays **both roles**: a content consumer for objects an ODE sender
publishes (outbound toward 360X), and a content server for objects that arrived
embedded in a 360X message (inbound toward ODE). Each role is a port
(`ContentFetcher`, `ContentPublisher`; see [`../contract/ports.md`](../contract/ports.md)).

## The three cases

| # | Direction | Size | Mechanism on 360X side | Adapter action |
|---|---|---|---|---|
| 1 | physician → dentist (inbound) | any | embedded base64 in CDA | extract → keep the verified bytes → **publish under an ARex manifest** (or inline, see below) → ODE Native `DocumentReference` entries in the referral Bundle |
| 2 | dentist → physician (outbound) | small (≤ threshold) | embedded base64 in CDA | **pull via ARex** (content consumer) → verify → embed bytes in CDA |
| 3 | dentist → physician (outbound) | large (> threshold) | **capability link** in CDA | mint bridge-hosted link → human click → bridge **pulls via ARex at click time** and proxies the bytes |

The embed-vs-link decision in cases 2 and 3 is the **adapter's**, made on a
configurable byte threshold (see Configuration).

---

## Case 1 — inbound, physician → dentist (embed-only on the 360X side)

The initiating system is a 360X EHR, so any supporting image arrives **embedded** in
the inbound Referral Note CDA (base64 `observationMedia`). The adapter:

1. extracts each embedded media object from the CDA, takes its media type, computes
   its **SHA-256** and its size;
2. applies the inbound size ceiling (a stated ceiling; content above it is expected to
   be downsampled or omitted by the sender, and the adapter records a loss note when an
   expected image is missing);
3. delivers it to the ODE Native receiver according to the backend's
   **attachment delivery mode** (`attachment_delivery`, per backend, see Configuration):

   | Mode | What goes in the referral transaction Bundle | Used for |
   |---|---|---|
   | `arex` | one manifest `List` + one content-entry `DocumentReference` per object (`attachment.url` points at the **bridge's** ARex content server, digest and size filled in), the manifest's requesting organization, a fresh `arex-expires` and `status` `current`; the bridge registers the receiver as an ARex client for that manifest | ARex-capable ODE receivers, including the OHIA test server |
   | `inline` | one `DocumentReference` per object with `attachment.data` (base64) | plain FHIR R4 receivers that cannot pull; only up to the inbound ceiling |

4. links the manifest/DocumentReference to the referral (`ServiceRequest` / `Task`)
   and the patient, and records the manifest id on the episode.

**Intentional asymmetry — no inbound pull on the 360X side.** There is deliberately
*no* inbound mirror of case 3 (no link-resolution / TEFCA pull). Direct-only EHRs are
not building new retrieval functionality for us, so inbound is embed-only.

**The bridge's ARex content server** (mode `arex`) serves exactly what the test server
documents for its own: discovery, `private_key_jwt` token endpoint, `List` and
`Binary` reads. See *ARex content server* below.

---

## Case 2 — outbound, dentist → physician, small (embed)

The dental system publishes an ARex manifest alongside the outcome or interim note.
The adapter:

1. reads the manifest and its content entries from the ODE Native Bundle (the manifest
   `List` plus its `DocumentReference` entries), or, for a bare `DocumentReference`
   with `attachment.data`, uses the inline bytes;
2. **pulls each object via ARex** (content consumer, *Pulling*, below) and verifies it;
3. if the object is at or below the embed threshold, embeds it as base64
   `observationMedia` in the outbound CDA (Referral Outcome / Interim Note);
4. emits a loss note recording that the image was carried as embedded narrative.

"Send as binary" here means **raw bytes embedded in the CDA** — there is no FHIR
`Binary` on the 360X side.

---

## Case 3 — outbound, dentist → physician, large (capability link + proxy)

Images too large to embed (radiograph series, CBCT, multi-MB panos) are sent as a
**link the bridge hosts**, not a raw pointer to the dental system. Retrieval is
**human-click**: a physician-side user clicks the link in the forwarded message.

```mermaid
sequenceDiagram
    participant Dent as Dental system (ARex content server)
    participant Br as Bridge (adapter)
    participant Phys as Physician-side user (browser)
    Dent->>Br: manifest + content entry (url, digest, size)
    Br->>Br: mint capability link (signed, expiring token)
    Br->>Phys: outbound CDA carries the bridge link
    Phys->>Br: HTTPS GET capability link (human click)
    Br->>Br: validate token (unexpired, scope)
    Br->>Dent: ARex pull (discovery, assertion, token, object) with the bridge's client key
    Dent-->>Br: object bytes
    Br->>Br: verify SHA-256 and size
    Br-->>Phys: stream verified bytes back
```

### Two trust hops — the bridge owns both
1. **Physician-clicker → bridge.** With human-click and no shared login, the link is a
   **capability URL**: the bridge mints a signed, expiring token when it builds the
   outbound CDA. Possession of the link is the credential.
2. **Bridge → dental ARex server.** The bridge authenticates as an **ARex client**: a
   signed client assertion with its own key, one access token per manifest. The
   physician's office has no account on the dental system and never will.

The bridge therefore **proxies** (streams verified bytes back through itself) — it
does **not** redirect the clicker to the dental endpoint.

### Retrieval mechanisms
- **Default: capability link, bridge pulls by ARex.** Works for a typical Direct-only
  physician office (a human clicks; the browser does an ordinary GET).
- **Alternative: IHE imaging query.** For sites where both sides are on an
  imaging-exchange network, the bridge may proxy **WADO-RS / DICOMweb**. Documented as
  an option; ARex is the default.
- ARex objects expire (the test server's default is **30 days**) and manifests can be
  **retracted**. A capability link must not outlive the manifest: the link TTL is
  capped at the manifest's `arex-expires`, and a click on a retracted or expired
  manifest returns an explanatory page, not the bytes.

### Security model — capability URL is bearer security
Whoever holds the link can retrieve the image until it expires. Accepted given the
EHR constraints, with these mitigations (all configurable):
- **Short, bounded token lifetime** — default **7 days**, never beyond the manifest expiry.
- **Multi-use within the lifetime** — a human may click more than once.
- **Every retrieval audit-logged** (who/when/which token).
- Tokens are signed; tampered/expired tokens are rejected.

---

## Pulling (content consumer)

An adapter that pulls ARex content MUST follow these steps, which are the ARex draft
as the test server reads it:

1. **Base.** The ARex base is everything in a content URL before `/Binary/`.
2. **Discover.** `GET <base>/.well-known/smart-configuration`, else
   `GET <origin>/.well-known/smart-configuration`. Read `token_endpoint` and, if
   present, `authorization_details_types_supported`. If neither document exists, stop
   with `TOKEN_ENDPOINT_NOT_DISCOVERED`.
3. **Assertion.** A JWT signed with the bridge's key: header `alg` `RS384` (RSA ≥ 2048)
   or `ES384` (P-384) and `kid`; claims `iss` = `sub` = the bridge's client id, `aud` =
   the `token_endpoint` **exactly**, `exp` ≤ 2 minutes ahead (the ceiling is 5), unique
   `jti`. A verifier tolerates 30 seconds of clock skew on `exp`/`nbf`. Every assertion is used once.
4. **Token.** `POST <token_endpoint>`, `application/x-www-form-urlencoded`:
   `grant_type=client_credentials`,
   `client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer`,
   `client_assertion=<jwt>`, `scope=system/List.rs system/Binary.r` (add
   `system/DocumentReference.r` or `system/Provenance.r` **only if** the server's
   `scopes_supported` lists them; the OHIA test server offers just `system/List.rs` and `system/Binary.r`), and
   `authorization_details=[{"type":"arex-manifest","manifest":"<manifest id>"}]`.
   **One token per manifest.** If the server advertises a different type, use its first;
   record `AUTHORIZATION_DETAILS_TYPE_ADJUSTED`. A transport error on the token request
   is retried once with a **new** assertion (`TOKEN_REQUEST_RETRIED`). On `401` for an
   object, request one new token and retry once. A refused token stops the pull
   (`TOKEN_REFUSED`).
5. **Published manifest.** `GET <base>/List/<manifest id>`. If its `status` is not
   `current`, **stop** (`MANIFEST_NOT_CURRENT`). If it cannot be read, continue and
   record `PUBLISHED_MANIFEST_UNAVAILABLE`; if it differs from the embedded copy, record
   `PUBLISHED_MANIFEST_DIFFERS`.
6. **Objects.** `GET <content url>` with the token and `Accept` the declared type.
   Verify **size and SHA-256 against the entry**; save only verified bytes.

### Safety rules (MUST)
- Every URL is `https`, resolves to a **public** address (never loopback, private,
  link-local), and is on the **ARex base's origin**. **Never follow redirects.**
  (`UNSAFE_URL_REFUSED`, `HOST_NOT_FOUND`.) Test configurations may relax `https` and
  the public-address rule; production MUST NOT.
- Limits: 20 objects per pull, 10 MB per object, 50 MB per pull (`OBJECT_LIMIT`,
  `OBJECT_TOO_LARGE`).
- Several manifests in one payload: pull each on its own, with its own token. A content
  entry belongs to the manifest that lists it; one that no manifest lists is not
  pulled (`ENTRY_NOT_IN_A_MANIFEST`).
- Never trust the declared content type: classify by bytes (JPEG, PNG, PDF, plain
  text); record `CONTENT_TYPE_MISMATCH` or `ATTACHMENT_KIND_NOT_RECOGNISED`.
- **Report first:** a gap the draft leaves open is a named **finding**, not a refusal.
  Positive stop signals (retracted/expired manifest, refused token, `MANIFEST_NOT_CURRENT`)
  end the pull. The manifest **signature is not verified** by this reference
  (`SIGNATURE_NOT_VERIFIED`; the draft defines the signing form, FHIR Canonical
  JSON, but the key source is not settled): an implementation MUST name it as a finding and MUST NOT claim verification.

Finding codes (shared with the test server so reports line up): `TOKEN_ENDPOINT_NOT_DISCOVERED`,
`AUTHORIZATION_DETAILS_TYPE_ADJUSTED`, `TOKEN_REFUSED`, `TOKEN_REQUEST_RETRIED`,
`MANIFEST_NOT_CURRENT`, `MANIFEST_EXPIRED_PER_PAYLOAD`, `PUBLISHED_MANIFEST_UNAVAILABLE`,
`PUBLISHED_MANIFEST_DIFFERS`, `ENTRY_INCOMPLETE`, `ENTRY_NOT_IN_A_MANIFEST`,
`UNSAFE_URL_REFUSED`, `HOST_NOT_FOUND`, `OBJECT_TOO_LARGE`, `OBJECT_LIMIT`, `SIZE_MISMATCH`,
`DIGEST_MISMATCH`, `TRANSFER_ERROR`, `CONTENT_TYPE_MISMATCH`, `ATTACHMENT_KIND_NOT_RECOGNISED`,
`SIGNATURE_NOT_VERIFIED`.

---

## ARex content server (publisher)

Used by case 1 in mode `arex`. The bridge exposes, under `<bridge_public_base_url>/arex`:

| Route | Auth | Behavior |
|---|---|---|
| `GET /.well-known/smart-configuration` | open | `issuer`, `token_endpoint`, `grant_types_supported` `["client_credentials"]`, `token_endpoint_auth_methods_supported` `["private_key_jwt"]`, `token_endpoint_auth_signing_alg_values_supported` `["RS384","ES384"]`, `scopes_supported`, `authorization_details_types_supported` `["arex-manifest"]` |
| `GET /jwks.json` | open | The bridge's **public** key (`application/jwk-set+json`), so a receiver can verify the bridge when the bridge pulls from it |
| `POST /auth/token` | signed assertion | Accepts scopes `system/List.rs`, `system/List.r`, `system/Binary.r`, `system/DocumentReference.r` and `system/Provenance.r` (other ARex clients request the longer set; the test server's own requests `List.r`) and advertises only `system/List.rs` and `system/Binary.r`; issues an opaque access token valid for **one manifest**, **300 seconds**; every failure of the assertion returns the same `401 invalid_client` |
| `GET /List/{manifestId}` | ARex token | The manifest |
| `GET /Binary/{id}` | ARex token | Raw bytes with the declared type (or a FHIR `Binary` for `Accept: application/fhir+json`); `Range` supported |

Rules (MUST): the assertion is validated as in *Pulling* step 3 (issuer = subject =
registered client, audience exact, `exp` ≤ 5 minutes, `jti` single-use, RSA ≥ 2048,
algorithms `RS384`/`ES384` only); a token opens **only its own manifest and that
manifest's content**; entitlement is rechecked on every request and a request that is
not entitled returns **404, never 403**; digests are verified before serving; expiry
(default **30 days**) and retraction end retrieval whatever the token says.

Receivers are registered by the operator (client id, the organization they play, their
public JWK). The registry is configuration, not a spec matter.

---

## DICOM / large imaging

Rendered images (JPEG/PNG/PDF) fit the ARex content-entry model directly. **DICOM**
does not: dental radiographs are frequently DICOM and CBCT volumes are hundreds of MB.
For those the FHIR shape is **`ImagingStudy` + WADO-RS/DICOMweb** (an `ImagingStudy`
pointer references its ARex manifest by business identifier: the manifest's
transaction identifier on `ImagingStudy.identifier`). In case 3 the bridge may proxy
the DICOMweb endpoint. Embedding (cases 1–2) is never appropriate for DICOM volumes.

---

## Adapter configuration (suggested defaults)

| Setting | Default | Purpose |
|---|---|---|
| `attachment_embed_max_bytes` | 512 KB | embed if ≤, else case-3 link (outbound) |
| `attachment_inbound_max_bytes` | 512 KB | inbound size ceiling (case 1) |
| `attachment_delivery` | `inline` (`arex` for the `ohia-test-server` backend) | case 1 delivery mode |
| `capability_link_ttl` | 7 days (≤ manifest expiry) | capability token lifetime (case 3) |
| `capability_link_reuse` | multi-use | allow repeat clicks within TTL |
| `bridge_public_base_url` | — | base for capability links **and** the bridge's ARex content URLs |
| `arex_client_id` | the adapter id | the bridge's ARex client id |
| `arex_private_key` | — | the bridge's signing key (never logged); public half at `/arex/jwks.json` |
| `arex_manifest_ttl_days` | 30 | `arex-expires` on manifests the bridge publishes |
| `arex_allow_insecure_targets` | false | **test only**: allow `http` and private addresses |

Base64 inflates payloads ~33% and large CDAs strain receivers, so the embed threshold
should be tuned conservatively to the receiving community's document-size limits.

---

## DocumentReference representation

- `content.attachment.contentType` — the real media type (image/jpeg, application/pdf,
  application/dicom, …), as classified from the bytes.
- `content.attachment.data` (inline) **or** `content.attachment.url` (an ARex content
  URL), plus `size` and, for ARex, the `arex-digest` extension (SHA-256).
- linked to the referral (Task/ServiceRequest) and to the patient.
- An ARex content entry is listed by exactly one manifest `List`.

The claims-oriented Da Vinci CDex `$submit-attachment` operation is **not** used by the
bridge. If a future flow wants a dental system to invoke a CDex operation against the
adapter, that is a separate decision.

## Loss-profile integration

Every degraded path emits a loss note that names the retrieval method, so the
recipient is never left guessing:
- case 1: "image received embedded; published to the receiver as an ARex manifest entry"
  (or "…surfaced as an inline DocumentReference").
- case 2: "image pulled via ARex, digest verified; carried as embedded CDA narrative."
- case 3: "image available at <bridge capability link>; expires <ttl>; human retrieval;
  bridge pulls via ARex."
- any pull that stopped early: the finding code and what was not retrieved.

## Conformance

- An adapter MUST extract embedded inbound media (case 1) and deliver it per the
  configured `attachment_delivery` mode.
- In `arex` mode it MUST publish a manifest and serve the objects per *ARex content
  server*, with the listed MUST rules.
- An adapter MUST pull ARex content per *Pulling*, including the safety rules, and MUST
  save only digest-verified bytes.
- An adapter MUST choose embed vs link by the configured threshold (cases 2/3).
- For case 3 it MUST mint a signed, expiring capability link capped at the manifest's
  expiry, proxy the pull (never redirect), and audit each retrieval.
- An adapter MUST emit a loss note describing the retrieval path for any non-inline
  image, and MUST name unverified items (such as the manifest signature) as findings.
- DICOM volumes MUST use ImagingStudy + WADO-RS/DICOMweb, never embedding.

## Open items

- The capability-link route is a bridge detail; the Python reference serves it at `GET /attachments/{token}`.
- C-CDA's `observationMedia` image value set does not cover PDFs; a PDF is carried as a capability link (case 3), or embedded only where the receiver accepts it, and the loss note says which.

- The `authorization_details` `type` value `arex-manifest` is **the test server's own
  choice**; the ARex draft read so far does not name one.
- Manifest signature verification is not implemented. The draft defines the signing
  form (FHIR Canonical JSON); the signature algorithm and the key source were not
  found in the pages read.
- Whether to offer single-use capability tokens alongside the multi-use default.
- TEFCA/QHIN as a future inbound pull path (out of scope per the inbound asymmetry).
- Re-read ARex statements 8, 22, 39, 43, 48 and 59 against the specification itself
  (they were read through a summary).
