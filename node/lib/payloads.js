"use strict";
/*
 * Shared payload builders for BOTH harness personas (dental + medical).
 *
 * This is the single source of truth the Node layer uses to construct every 360X
 * envelope and every FHIR body it sends to the bridge — and the same builders back
 * the payload EXPORT feature, so what you export is exactly what gets pushed live.
 *
 * The Node layer never re-implements the mapping logic; it only builds the wire
 * payloads each transaction needs (mirroring python/ode_adapter/hl7v2.py field
 * bindings) and forwards them to the Python bridge:
 *
 *   dental persona:   PMS is FHIR, initiates; simulates the medical 360X replies.
 *   medical persona:  EHR is 360X, initiates; simulates the dental FHIR replies.
 *
 * See spec/mapping/360x-cow-crosswalk.md — this file implements the crosswalk's
 * transaction set on the harness side.
 */

const REFERRAL_SYSTEM = "urn:ohia:referral-id";
const DENTAL_ADDR = "intake@dentalgroup.direct.example.org";
const MEDICAL_ADDR = "referrals@oncology.direct.example.org";

const DEMO_PATIENT = {
  identifier: [{ system: "2.16.840.1.113883.19.5", value: "MRN-558211" }],
  name: [{ given: ["Wilma"], family: "Stonewright" }],
  gender: "female",
  birthDate: "1975-03-12",
};

// Dental-side results (used to demonstrate the loss profile on the 360X bridge).
const DENTAL_RESULTS = [
  {
    resourceType: "ClinicalImpression",
    summary: "Active dental disease treated; no active oral infection.",
  },
  {
    resourceType: "Procedure",
    code: {
      coding: [{ system: "http://www.ada.org/cdt", code: "D7140", display: "Extraction, erupted tooth" }],
      text: "Extraction, erupted tooth",
    },
    bodySite: [{ text: "30 (Universal)" }],
  },
  {
    resourceType: "Observation",
    _dental_perio: true,
    code: { text: "Periodontal pocket depth, tooth 30 distal" },
    valueQuantity: { value: 5, unit: "mm" },
  },
  {
    resourceType: "CarePlan",
    description: "Routine recall in 3 months; maintain oral hygiene during therapy.",
  },
];

const INTERIM_NOTE = [
  {
    resourceType: "ClinicalImpression",
    summary: "Extraction completed; healing as expected. Re-evaluation in 2 weeks.",
  },
];

// Code-system OIDs (mirror config.OID_TO_SYSTEM) so the C-CDA we build is parsed
// back to the right FHIR system by the bridge.
const OID = {
  icd10: "2.16.840.1.113883.6.90",
  snomed: "2.16.840.1.113883.6.96",
  cpt: "2.16.840.1.113883.6.12",
  hcpcs: "2.16.840.1.113883.6.285",
  loinc: "2.16.840.1.113883.6.1",
  rxnorm: "2.16.840.1.113883.6.88",
  cdt: "2.16.840.1.113883.6.13",
  nucc: "2.16.840.1.113883.6.101",
};
const MRN_SYSTEM = "http://hospital.example.org/mrn";

function inDays(n) { return new Date(Date.now() + n * 24 * 3600 * 1000).toISOString().slice(0, 10); }

// --------------------------------------------------------------------------- //
// Referral-grade defaults per direction. A real referral must carry enough for
// the receiver to diagnose, treat, AND bill — plus the referring + rendering
// provider identities. These prefill the intake form and back the fallbacks.
// --------------------------------------------------------------------------- //
// The clinicians, their names and NPIs are fictional, from ohia-test-data (2026-CMS-Connectathon/npi).
// Physician -> dentist: oral evaluation before head & neck radiotherapy.
const DEFAULT_MED_TO_DENTAL = {
  get needed_by() { return inDays(14); },   // a referral says how soon by a date, never by a word
  patient: { given: "Wilma", family: "Stonewright", mrn: "MRN-558211",
    birthDate: "1975-03-12", gender: "female", phone: "555-0142",
    address: { line: "88 Birch Ln", city: "Aurora", state: "IL", postalCode: "60505" } },
  coverage: { payer: "Aetna PPO", member_id: "W123456789", group: "GRP-4415",
    plan: "PPO", relationship: "self" },
  referring_provider: { name: "Marcus Whitfield, MD", given: "Marcus", family: "Whitfield", npi: "2100000019",
    specialty: "Radiation Oncology", organization: "Metro Cancer Center", phone: "555-0100" },
  rendering_provider: { name: "Samuel Okafor, DDS", given: "Samuel", family: "Okafor", npi: "2100000258",
    specialty: "General Dentistry", organization: "Riverside Dental Group" },
  service: { code: "99242", system: "cpt", display: "Office/outpatient consultation — oral evaluation before radiation" },
  diagnoses: [{ code: "C01", system: "icd10", display: "Malignant neoplasm of base of tongue" }],
  medications: [
    { code: "312086", system: "rxnorm", display: "Ondansetron 8 mg oral tablet" },
    { code: "308191", system: "rxnorm", display: "Amoxicillin 500 mg oral capsule" },
  ],
  reason_text: "Oral evaluation before radiation. Evaluate and remediate active dental disease and extract non-restorable teeth prior to head & neck radiotherapy.",
  supporting_info: "Planned IMRT to the oropharynx starting in ~3 weeks; no dental evaluation on file. ECOG 1. Requesting evaluation and treatment promptly to avoid delaying RT.",
};

// Dentist -> physician: suspicious oral lesion referred to ENT for biopsy.
const DEFAULT_DENTAL_TO_MED = {
  get needed_by() { return inDays(14); },   // a referral says how soon by a date, never by a word
  patient: { given: "Raymond", family: "Feld", mrn: "MRN-771903",
    birthDate: "1961-08-24", gender: "male", phone: "555-0197",
    address: { line: "12 Kestrel Ct", city: "Naperville", state: "IL", postalCode: "60540" } },
  coverage: { payer: "BlueCross BlueShield PPO", member_id: "BC55120097", group: "GRP-7781",
    plan: "PPO", relationship: "self" },
  referring_provider: { name: "Samuel Okafor, DDS", given: "Samuel", family: "Okafor", npi: "2100000258",
    specialty: "General Dentistry", organization: "Riverside Dental Group", phone: "555-0170" },
  rendering_provider: { name: "Idris Calloway, MD", given: "Idris", family: "Calloway", npi: "2100000274",
    specialty: "Otolaryngology (ENT)", organization: "Metro ENT & Head/Neck Surgery" },
  service: { code: "99244", system: "cpt", display: "Office consultation — evaluation of suspicious oral lesion" },
  // What a dentist finds is text. A medical condition, or a doctor's diagnosis, keeps its code.
  diagnoses: [{ display: "Non-healing, indurated ulcer of the left lateral tongue, 1.5 cm" }],
  medications: [
    { code: "855332", system: "rxnorm", display: "Warfarin sodium 5 mg oral tablet" },
    { code: "617310", system: "rxnorm", display: "Atorvastatin 20 mg oral tablet" },
  ],
  reason_text: "Referral to ENT for evaluation and biopsy of a persistent, non-healing ulcerated lesion of the left lateral tongue; rule out malignancy.",
  supporting_info: "3-week history of a 1.5 cm indurated ulcer, left lateral tongue, no improvement after removing local irritants. 30 pack-year tobacco history. Clinical photograph attached.",
};

function defaultsFor(persona) {
  return persona === "dental" ? DEFAULT_DENTAL_TO_MED : DEFAULT_MED_TO_DENTAL;
}

// --------------------------------------------------------------------------- //
// Form → payload helpers. The UI's data-entry form is the source of the patient,
// referral reason, diagnosis, reply note, and appointment date used below.
// --------------------------------------------------------------------------- //
function pick(v, d) {
  return v !== undefined && v !== null && String(v).trim() !== "" ? v : d;
}

// The page asks for the name in one field. The parts are known only for the example's own clinicians.
function namesOf(form, d) {
  const name = pick(form.name, d.name);
  return name === d.name ? { name, given: d.given, family: d.family } : { name };
}

// Merge the intake form over the persona defaults into the rich referral shape the
// bridge's /ode/referral endpoint and referral-note builder consume.
function richReferral(referralId, form, persona) {
  const d = defaultsFor(persona);
  form = form || {};
  const pf = form.patient || {}, cf = form.coverage || {};
  const rf = form.referringProvider || {}, nf = form.renderingProvider || {};
  const sf = form.service || {}, addr = d.patient.address;
  // Persona -> ODE referral direction (selects the directional ServiceRequest profile).
  const direction = persona === "dental" ? "dental-to-medical" : "medical-to-dental";
  return {
    referral_id: referralId,
    direction,
    needed_by: form.neededBy === undefined ? d.needed_by : form.neededBy,   // cleared by the user: none is sent
    patient: {
      given: pick(pf.given, d.patient.given),
      family: pick(pf.family, d.patient.family),
      mrn: pick(pf.mrn, d.patient.mrn),
      birthDate: pick(pf.birthDate, d.patient.birthDate),
      gender: pick(pf.gender, d.patient.gender),
      phone: pick(pf.phone, d.patient.phone),
      address: {
        line: pick(pf.addressLine, addr.line),
        city: pick(pf.city, addr.city),
        state: pick(pf.state, addr.state),
        postalCode: pick(pf.postalCode, addr.postalCode),
      },
    },
    coverage: {
      payer: pick(cf.payer, d.coverage.payer),
      member_id: pick(cf.memberId, d.coverage.member_id),
      group: pick(cf.group, d.coverage.group),
      plan: pick(cf.plan, d.coverage.plan),
      relationship: pick(cf.relationship, d.coverage.relationship),
    },
    referring_provider: {
      ...namesOf(rf, d.referring_provider),
      npi: pick(rf.npi, d.referring_provider.npi),
      specialty: pick(rf.specialty, d.referring_provider.specialty),
      organization: pick(rf.organization, d.referring_provider.organization),
      phone: pick(rf.phone, d.referring_provider.phone),
    },
    rendering_provider: {
      ...namesOf(nf, d.rendering_provider),
      npi: pick(nf.npi, d.rendering_provider.npi),
      specialty: pick(nf.specialty, d.rendering_provider.specialty),
      organization: pick(nf.organization, d.rendering_provider.organization),
      organization_oid: persona === "dental" ? MEDICAL_OID : DENTAL_OID,
    },
    service: {
      code: pick(sf.code, d.service.code),
      system: sf.code ? (sf.system || "") : pick(sf.system, d.service.system),
      display: pick(sf.display, d.service.display),
    },
    diagnoses: diagnosesFromForm(form, d),
    medications: medicationsFromForm(form, d),
    reason_text: pick(form.reason, d.reason_text),
    supporting_info: pick(form.supporting, d.supporting_info),
  };
}

function diagnosesFromForm(form, d) {
  const list = (form && form.diagnoses) || [];
  const out = list
    .filter((x) => x && (x.code || x.display))
    .map((x) => ({ code: x.code || "", system: x.system || "", display: x.display || x.code }));
  return out.length ? out : d.diagnoses;
}

function medicationsFromForm(form, d) {
  const list = (form && form.medications) || [];
  const out = list
    .filter((x) => x && (x.code || x.display))
    .map((x) => ({ code: x.code || "", system: x.system || "", display: x.display || x.code }));
  return out.length ? out : (d.medications || []);
}

// FHIR Patient (recordTarget / reply subject) from the intake form.
function patientFromForm(form, persona) {
  const d = defaultsFor(persona).patient;
  const f = (form && form.patient) || {};
  const p = {
    identifier: [{ system: MRN_SYSTEM, value: pick(f.mrn, d.mrn) }],
    name: [{ given: [pick(f.given, d.given)].filter(Boolean), family: pick(f.family, d.family) }],
    gender: pick(f.gender, d.gender),
    birthDate: pick(f.birthDate, d.birthDate),
  };
  return p;
}

// An ISO time WITH its zone, as the page sends it. 360X times are UTC, and the bridge
// refuses a time without a zone.
function apptFromForm(form) {
  const v = reply(form).apptStart || (form && form.appointmentStart);
  return v ? toV2Time(v) : futureApptTs();
}
function toV2Time(v) {
  if (!/(Z|[+-]\d\d:?\d\d)$/.test(v)) throw new Error("the appointment time has no time zone: " + v);
  return v2Timestamp(new Date(v)) + "+0000";
}

// The per-reply content the UI collects (minimal, mostly prefilled). See app.js.
function reply(form) { return (form && form.reply) || {}; }

// The rendering/consulting provider (the peer that replies) — used to prefill the
// accepting provider on an accept, and the booking provider on an appointment.
function renderingProviderOf(form, persona) {
  const d = defaultsFor(persona).rendering_provider || {};
  const f = (form && form.renderingProvider) || {};
  return {
    name: pick(f.name, d.name), npi: pick(f.npi, d.npi),
    specialty: pick(f.specialty, d.specialty),
    organization: pick(f.organization, d.organization),
  };
}
function providerString(p) {
  return [p.npi || "", p.name || ""].join("^").replace(/^\^|\^$/g, "");
}

// Dental result resources for the medical persona's outcome reply. Keeps the CDT +
// perio items (to demonstrate the loss profile) and overlays the entered note.
function resultResourcesFromForm(form) {
  const out = DENTAL_RESULTS.map((r) => Object.assign({}, r));
  const ci = out.find((r) => r.resourceType === "ClinicalImpression");
  const r = reply(form);
  if (r.outcomeNote && ci) ci.summary = r.outcomeNote;
  return out;
}

const esc = (s) => String(s || "").replace(/[<>&]/g, (c) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;" }[c]));

// Trailing newline per <item> so the bridge parser reads one line per item.
function xhtmlList(items) {
  return "<list>" + items.filter(Boolean).map((i) => "<item>" + esc(i) + "</item>\n").join("") + "</list>";
}

// The other names of the systems above, and how a code is written when no system is stated (as config.py has them).
const ALSO = {
  icd10cm: "icd10", snomedct: "snomed", sct: "snomed", cpt4: "cpt",
  "hl7.org/fhir/sid/icd-10-cm": "icd10", "snomed.info/sct": "snomed", "ada.org/cdt": "cdt", "ama-assn.org/go/cpt": "cpt",
  "cms.gov/medicare/coding/hcpcsreleasecodesets": "hcpcs", "loinc.org": "loinc", "nlm.nih.gov/research/umls/rxnorm": "rxnorm",
};
const WRITTEN = { icd10: /^(?!D\d{4}$)[A-Z]\d[0-9AB]\.?[0-9A-Z]{0,4}$/i, cpt: /^\d{4}[0-9A-Z]$/i, rxnorm: /^\d{1,7}$/ };
// "" when nobody can tell the system: the code is then sent in words only, never under another system's name.
function oidOf(item, usual) {
  const said = String(item.system || "").trim().toLowerCase();
  if (!said || (usual === "icd10" && said === "icd")) return WRITTEN[usual].test(String(item.code || "").trim()) ? OID[usual] : "";
  const oid = said.replace(/^urn:oid:/, "");
  if (/^[0-2](\.\d+)+$/.test(oid)) return oid;
  const name = /^https?:/.test(said) ? said.replace(/^https?:\/\/(www\.)?/, "").replace(/\/+$/, "") : said.replace(/[^a-z0-9]/g, "");
  return OID[ALSO[name] || name] || "";
}

// Enriched Referral Note C-CDA carrying the referral-grade dataset (referring +
// rendering providers in the header, coded diagnoses, requested service, coverage,
// date to be seen by, clinical justification). Structure mirrors
// python/ode_adapter/fhir_to_ccda._build_rich_referral_note so the bridge's
// transform_referral_note reconstructs the full FHIR the receiver reads.
function referralNoteCda(rich) {
  const ts = v2Timestamp();
  const p = rich.patient || {}, a = rich.address || p.address || {};
  const ref = rich.referring_provider || {}, rnd = rich.rendering_provider || {};
  const cov = rich.coverage || {}, svc = rich.service || {};
  const gender = { male: "M", female: "F" }[(p.gender || "").toLowerCase()] || "UN";
  const bd = (p.birthDate || "").replace(/-/g, "");

  const addr = (p.address || {});
  const addrXml = (addr.line || addr.city || addr.state || addr.postalCode)
    ? "<addr>" +
      (addr.line ? "<streetAddressLine>" + esc(addr.line) + "</streetAddressLine>" : "") +
      (addr.city ? "<city>" + esc(addr.city) + "</city>" : "") +
      (addr.state ? "<state>" + esc(addr.state) + "</state>" : "") +
      (addr.postalCode ? "<postalCode>" + esc(addr.postalCode) + "</postalCode>" : "") +
      "</addr>"
    : "";
  const telXml = p.phone ? '<telecom value="tel:' + esc(p.phone) + '"/>' : "";

  const authorSpec = ref.specialty ? '<code codeSystem="' + OID.nucc + '" displayName="' + esc(ref.specialty) + '"/>' : "";
  const authorOrg = ref.organization ? "<representedOrganization><name>" + esc(ref.organization) + "</name></representedOrganization>" : "";
  const author =
    (ref.npi ? '<id root="http://hl7.org/fhir/sid/us-npi" extension="' + esc(ref.npi) + '"/>' : '<id nullFlavor="UNK"/>') +
    authorSpec + "<assignedPerson><name>" + esc(ref.name || "Unknown Provider") + "</name></assignedPerson>" + authorOrg;

  const rndSpec = rnd.specialty ? '<code codeSystem="' + OID.nucc + '" displayName="' + esc(rnd.specialty) + '"/>' : "";
  const rndOrg = rnd.organization ? "<receivedOrganization><name>" + esc(rnd.organization) + "</name></receivedOrganization>" : "";
  const recipient =
    (rnd.npi ? '<id root="http://hl7.org/fhir/sid/us-npi" extension="' + esc(rnd.npi) + '"/>' : '<id nullFlavor="UNK"/>') +
    rndSpec + "<informationRecipient><name>" + esc(rnd.name || "Unknown Provider") + "</name></informationRecipient>" + rndOrg;

  // Sections.
  const sections = [];
  sections.push(section("42349-1", "Reason for Referral", "Reason for Referral",
    xhtmlList([rich.reason_text || "Referral for evaluation."])));

  const dxLines = [], dxEntries = [], dentalDx = [];
  (rich.diagnoses || []).forEach((dx) => {
    const oid = oidOf(dx, "icd10");
    if (oid === OID.cdt) { dentalDx.push("Dental diagnosis (CDT): " + (dx.display || dx.code)); return; }
    if (dx.code && oid) dxEntries.push('<entry><observation classCode="OBS" moodCode="EVN"><value code="' + esc(dx.code) + '" codeSystem="' + oid + '" displayName="' + esc(dx.display || "") + '"/></observation></entry>');
    dxLines.push((dx.display || "") + (dx.code ? " (" + dx.code + ")" : ""));
  });
  if (dxLines.length) sections.push(sectionEntries("11450-4", "Problem List", "Problems / Diagnoses", dxLines, dxEntries));

  const medLines = [], medEntries = [];
  (rich.medications || []).forEach((m) => {
    if (m.code && oidOf(m, "rxnorm")) {
      medEntries.push('<entry><substanceAdministration classCode="SBADM" moodCode="EVN">' +
        '<consumable><manufacturedProduct><manufacturedMaterial>' +
        '<code code="' + esc(m.code) + '" codeSystem="' + oidOf(m, "rxnorm") + '" displayName="' + esc(m.display || "") + '"/>' +
        '</manufacturedMaterial></manufacturedProduct></consumable>' +
        '</substanceAdministration></entry>');
    }
    medLines.push((m.display || "") + (m.code ? " (" + m.code + ")" : ""));
  });
  if (medLines.length) sections.push(sectionEntries("10160-0", "Medications", "Current Medications", medLines, medEntries));

  const seenBy = rich.needed_by ? ["To be seen by: " + rich.needed_by] : [];
  if (svc.code || svc.display) {
    const codeAttr = svc.code && oidOf(svc, "cpt") ? 'code="' + esc(svc.code) + '" codeSystem="' + oidOf(svc, "cpt") + '" ' : "";
    const svcEntry = '<entry><procedure classCode="PROC" moodCode="RQO"><code ' + codeAttr + 'displayName="' + esc(svc.display || "") + '"/></procedure></entry>';
    sections.push(sectionEntries("18776-5", "Plan of Treatment", "Requested Service",
      ["Requested: " + (svc.display || svc.code) + (svc.code ? " (" + svc.code + ")" : "")].concat(seenBy), [svcEntry]));
  } else if (seenBy.length) {
    sections.push(section("18776-5", "Plan of Treatment", "Requested Service", xhtmlList(seenBy)));
  }

  const covLines = [];
  if (cov.payer) covLines.push("Payer: " + cov.payer);
  if (cov.member_id) covLines.push("Member ID: " + cov.member_id);
  if (cov.group) covLines.push("Group: " + cov.group);
  if (cov.plan) covLines.push("Plan: " + cov.plan);
  if (cov.relationship) covLines.push("Relationship: " + cov.relationship);
  if (covLines.length) sections.push(section("48768-6", "Payers", "Insurance / Coverage", xhtmlList(covLines)));

  if (rich.supporting_info) sections.push(section("10164-2", "History of Present Illness", "Clinical Information", xhtmlList([rich.supporting_info])));
  if (dentalDx.length) sections.push(section("34109-9", "Note", "Dental Findings (narrative)", xhtmlList(dentalDx)));

  return (
    '<?xml version="1.0" encoding="UTF-8"?>\n' +
    '<ClinicalDocument xmlns="urn:hl7-org:v3">\n' +
    '  <realmCode code="US"/>\n' +
    '  <templateId root="2.16.840.1.113883.10.20.22.1.4"/>\n' +
    '  <code code="57133-1" codeSystem="2.16.840.1.113883.6.1" displayName="Referral Note"/>\n' +
    "  <title>Referral Request</title>\n" +
    '  <effectiveTime value="' + ts + '"/>\n' +
    "  <recordTarget><patientRole>" +
    '<id root="' + MRN_SYSTEM + '" extension="' + esc(p.mrn || "") + '"/>' + addrXml + telXml +
    "<patient><name><given>" + esc(p.given || "") + "</given><family>" + esc(p.family || "") + "</family></name>" +
    '<administrativeGenderCode code="' + gender + '"/>' + (bd ? '<birthTime value="' + esc(bd) + '"/>' : "") +
    "</patient></patientRole></recordTarget>\n" +
    '  <author><time value="' + ts + '"/><assignedAuthor>' + author + "</assignedAuthor></author>\n" +
    "  <informationRecipient><intendedRecipient>" + recipient + "</intendedRecipient></informationRecipient>\n" +
    "  <component><structuredBody>\n" + sections.join("\n") + "\n  </structuredBody></component>\n" +
    "</ClinicalDocument>\n"
  );
}

function section(code, name, title, textXml) {
  return "    <component><section>\n" +
    '      <code code="' + code + '" codeSystem="2.16.840.1.113883.6.1" displayName="' + esc(name) + '"/>\n' +
    "      <title>" + esc(title) + "</title>\n" +
    "      <text>" + textXml + "</text>\n" +
    "    </section></component>";
}

function sectionEntries(code, name, title, lines, entries) {
  return "    <component><section>\n" +
    '      <code code="' + code + '" codeSystem="2.16.840.1.113883.6.1" displayName="' + esc(name) + '"/>\n' +
    "      <title>" + esc(title) + "</title>\n" +
    "      <text>" + xhtmlList(lines) + "</text>\n" +
    "      " + entries.join("") + "\n" +
    "    </section></component>";
}

// --------------------------------------------------------------------------- //
// HL7 v2 builders — mirror python/ode_adapter/hl7v2.py so the bridge parses the
// referral id, the status and the appointment time exactly.
// --------------------------------------------------------------------------- //
function v2Timestamp(d) {
  d = d || new Date();
  const p = (n, w = 2) => String(n).padStart(w, "0");
  return (
    d.getUTCFullYear() +
    p(d.getUTCMonth() + 1) +
    p(d.getUTCDate()) +
    p(d.getUTCHours()) +
    p(d.getUTCMinutes()) +
    p(d.getUTCSeconds())
  );
}

// Event -> [message type, ORC-1, ORC-5], as in python/ode_adapter/hl7v2.py EVENTS.
const EVENTS = {
  "request": ["OMG^O19^OMG_O19", "NW", ""],
  "accept": ["OSU^O51^OSU_O51", "OK", "IP"],
  "decline": ["OSU^O51^OSU_O51", "UA", "CA"],
  "interim": ["OSU^O51^OSU_O51", "SC", "A"],
  "outcome": ["OSU^O51^OSU_O51", "SC", "CM"],
  "cancel-request": ["OSU^O51^OSU_O51", "CA", "CA"],
  "appointment-booked": ["SIU^S12^SIU_S12", "", ""],
  "no-show": ["SIU^S26^SIU_S12", "", ""],
};
// 2.999 is the OID range reserved for examples. .1 is the bridge's default for the dental
// practice (ODE_ADAPTER_ORGANIZATION_OID); .2 is the medical practice this page simulates.
// Under each: .1 patient numbers, .2 referral ids, .3 appointment ids.
const DENTAL_OID = "2.999.1", MEDICAL_OID = "2.999.2";
const LN = "2.16.840.1.113883.6.1", NPI = "2.16.840.1.113883.4.6";

const V2_ESC = { "\\": "\\E\\", "|": "\\F\\", "^": "\\S\\", "&": "\\T\\", "~": "\\R\\" };
function v2esc(t) {
  return String(t || "").replace(/[\\|^&~]/g, (c) => V2_ESC[c]).replace(/\r\n|\r|\n/g, "\\.br\\");
}
function seg(name, fields) {
  const last = Math.max.apply(null, Object.keys(fields).filter((k) => fields[k]).map(Number));
  const out = [name];
  for (let i = 1; i <= last; i++) out.push(fields[i] || "");
  return out.join("|");
}
function xcn(p) {
  return v2esc(p.npi) + "^" + v2esc(p.name) + "^^^^^^^&" + NPI + "&ISO^L^^^NPI";
}

// One 360X message. `rich` is the referral (richReferral), `initiator` who placed it:
// every message repeats the ids and the patient as the initiator gave them.
// opts: { reason, note, appointmentStart }
function buildV2(event, rich, initiator, opts) {
  opts = opts || {};
  const type = EVENTS[event][0], control = EVENTS[event][1], state = EVENTS[event][2];
  const mine = initiator === "dental" ? DENTAL_OID : MEDICAL_OID;
  const theirs = initiator === "dental" ? MEDICAL_OID : DENTAL_OID;
  const by = rich.referring_provider, to = rich.rendering_provider, p = rich.patient;
  const initiatorHd = v2esc(by.organization) + "^" + mine + "^ISO";
  const recipientHd = v2esc(to.organization) + "^" + theirs + "^ISO";
  const fromInitiator = event === "request" || event === "cancel-request";
  const id = v2esc(rich.referral_id) + "^^" + mine + ".2^ISO";
  const now = v2Timestamp();
  const msh = ["MSH", "^~\\&", "", fromInitiator ? initiatorHd : recipientHd, "",
    fromInitiator ? recipientHd : initiatorHd, now + "+0000", "", type,
    "UI" + now + Math.random().toString(36).slice(2, 6), "P", "2.5.1", "", "", "NE", "NE",
    "", "UNICODE UTF-8", "", "", "360X"].join("|");
  const pid = seg("PID", { 1: "1", 3: v2esc(p.mrn) + "^^^&" + mine + ".1&ISO^MR",
    5: v2esc(p.family) + "^" + v2esc(p.given) + "^^^^^L", 7: (p.birthDate || "").replace(/-/g, ""),
    8: { male: "M", female: "F", other: "O", unknown: "U" }[(p.gender || "").toLowerCase()] || "" });
  const nte = opts.note ? [seg("NTE", { 1: "1", 3: v2esc(opts.note) })] : [];
  let rest;
  if (type.indexOf("SIU") === 0) {
    const action = event === "no-show" ? "D" : "A";
    rest = [seg("SCH", { 2: "APT-" + v2esc(rich.referral_id) + "^^" + theirs + ".3^ISO",
        6: "57133-1^^LN^^^^^^^^^^^" + LN, 16: "^Referral Coordinator", 20: "^SYSTEM", 26: id }),
      seg("TQ1", { 7: opts.appointmentStart })].concat(nte, [pid,
      seg("RGS", { 1: "1", 2: action }), seg("AIP", { 1: "1", 2: action, 3: xcn(to) })]);
  } else {
    rest = [pid, seg("ORC", { 1: control, 2: id, 5: state,
      12: fromInitiator ? xcn(by) : "", 16: opts.reason ? "^" + v2esc(opts.reason) : "" })];
    if (event === "request") {
      if (rich.needed_by) rest.push(seg("TQ1", { 8: rich.needed_by.replace(/-/g, "") }));
      rest.push(seg("OBR", { 2: id, 4: "57133-1^Referral note^LN^^^^^^^^^^^" + LN, 16: xcn(by),
          31: "^" + v2esc(rich.reason_text) }));
    }
    rest = rest.concat(nte);
  }
  return [msh].concat(rest).join("\r") + "\r";
}

function msgId() {
  return "<" + Date.now() + "-" + Math.random().toString(16).slice(2) + "@harness>";
}

function envelope(referralId, transaction, v2, documents, opts) {
  opts = opts || {};
  return {
    direct_message_id: msgId(),
    submission_set_id: "urn:ohia:submissionset:" + referralId,
    sender_direct_address: opts.sender || MEDICAL_ADDR,
    recipient_direct_address: opts.recipient || DENTAL_ADDR,
    transaction: transaction,
    hl7v2: v2,
    documents: documents || [],
  };
}

// A minimal Consultation Note C-CDA the bridge's transform_consultation_note can
// parse (section 51847-2 Assessment and Plan). Used for simulated medical replies
// (PCC-57 outcome / PCC-59 interim) in the dental persona.
function consultationNoteCda(patient, assessment, plan, opts) {
  opts = opts || {};
  const ts = v2Timestamp();
  const ident = (patient && patient.identifier && patient.identifier[0]) || {};
  const name = (patient && patient.name && patient.name[0]) || {};
  const given = (name.given || []).join(" ");
  const esc = (s) => String(s || "").replace(/[<>&]/g, (c) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;" }[c]));
  const title = opts.interim ? "Interim Consultation Note" : "Referral Outcome — Consultation Note";
  const items = [];
  if (opts.result) items.push("Result: " + opts.result);
  if (assessment) items.push("Assessment: " + assessment);
  if (plan) items.push("Plan: " + plan);
  const list = "<list>" + items.map((i) => "<item>" + esc(i) + "</item>\n").join("") + "</list>";
  return (
    '<?xml version="1.0" encoding="UTF-8"?>\n' +
    '<ClinicalDocument xmlns="urn:hl7-org:v3">\n' +
    '  <realmCode code="US"/>\n' +
    '  <code code="11488-4" codeSystem="2.16.840.1.113883.6.1" displayName="Consultation Note"/>\n' +
    "  <title>" + esc(title) + "</title>\n" +
    '  <effectiveTime value="' + ts + '"/>\n' +
    "  <recordTarget><patientRole>" +
    '<id root="' + esc(ident.system || "urn:ohia") + '" extension="' + esc(ident.value || "") + '"/>' +
    "<patient><name><given>" + esc(given) + "</given><family>" + esc(name.family || "") + "</family></name></patient>" +
    "</patientRole></recordTarget>\n" +
    "  <component><structuredBody>\n" +
    "    <component><section>\n" +
    '      <code code="51847-2" codeSystem="2.16.840.1.113883.6.1" displayName="Assessment and Plan"/>\n' +
    "      <title>Assessment and Plan</title>\n" +
    "      <text>" + list + "</text>\n" +
    "    </section></component>\n" +
    "  </structuredBody></component>\n" +
    "</ClinicalDocument>\n"
  );
}

function task(referralId, status) {
  return {
    resourceType: "Task",
    id: "task-" + referralId,
    status: status,
    identifier: [{ system: REFERRAL_SYSTEM, value: referralId }],
  };
}

function futureApptTs() {
  const d = new Date(Date.now() + 7 * 24 * 3600 * 1000);
  d.setUTCHours(14, 30, 0, 0);
  return v2Timestamp(d) + "+0000";
}

// --------------------------------------------------------------------------- //
// DENTAL persona — PMS (FHIR) initiates; simulates the medical peer's 360X replies.
// initiate -> POST /ode/referral ; replies -> POST /360x/inbound
// --------------------------------------------------------------------------- //
function dentalInitiate(referralId, sampleReferralCda, form) {
  const rich = richReferral(referralId, form, "dental");
  rich.sender = DENTAL_ADDR;
  rich.recipient = MEDICAL_ADDR;
  return { endpoint: "/ode/referral", kind: "fhir-out", body: rich };
}

function dentalReply(id, referralId, form) {
  const back = { sender: MEDICAL_ADDR, recipient: DENTAL_ADDR };
  const patient = patientFromForm(form, "dental");
  const r = reply(form);
  const rich = richReferral(referralId, form, "dental");
  const v2 = (event, opts) => buildV2(event, rich, "dental", opts);
  switch (id) {
    case "accept":
      return { endpoint: "/360x/inbound", kind: "360x-in",
        payload: envelope(referralId, "PCC-55", v2("accept", {
          note: pick(r.acceptNote, "Referral received and accepted; patient will be seen.") +
            (r.expectedBy ? " Expected by " + r.expectedBy + "." : ""),
        }), [], back) };
    case "decline":
      return { endpoint: "/360x/inbound", kind: "360x-in",
        payload: envelope(referralId, "PCC-55", v2("decline", {
          reason: pick(r.declineReason, "insufficient-info"),
          note: pick(r.declineComment, "Unable to accept this referral."),
        }), [], back) };
    case "pcc59-interim":
      return { endpoint: "/360x/inbound", kind: "360x-in",
        payload: envelope(referralId, "PCC-59", v2("interim", {
          note: pick(r.interimNote, "Evaluation underway; findings pending."),
        }),
          [{ id: referralId + "-interim", mime_type: "text/xml",
             content: consultationNoteCda(patient,
               pick(r.interimNote, "Extraction completed; healing well."),
               "Re-evaluate in 2 weeks.", { interim: true }) }], back) };
    case "pcc57-outcome":
      return { endpoint: "/360x/inbound", kind: "360x-in",
        payload: envelope(referralId, "PCC-57", v2("outcome", {
          note: pick(r.outcomeResult, "treatment complete"),
        }),
          [{ id: referralId + "-outcome", mime_type: "text/xml",
             content: consultationNoteCda(patient,
               pick(r.outcomeNote, "Active disease treated; no active oral infection."),
               "Routine recall in 3 months.",
               { result: pick(r.outcomeResult, "treatment complete") }) }], back) };
    case "pcc60-appointment":
      return { endpoint: "/360x/inbound", kind: "360x-in",
        payload: envelope(referralId, "PCC-60", v2("appointment-booked", {
          appointmentStart: apptFromForm(form),
          note: pick(r.location, "Main clinic, Suite 200") + " (" + pick(r.apptType, "in-person") + ")",
        }), [], back) };
    case "pcc61-noshow":
      return { endpoint: "/360x/inbound", kind: "360x-in",
        payload: envelope(referralId, "PCC-61", v2("no-show", {
          appointmentStart: apptFromForm(form),
          note: pick(r.noshowReason, "no-show") + ". " +
            pick(r.reschedule, "Attempting to reschedule; will advise."),
        }), [], back) };
    default:
      return null;
  }
}

// --------------------------------------------------------------------------- //
// MEDICAL persona — EHR (360X) initiates; simulates the dental FHIR replies.
// initiate -> POST /360x/inbound ; replies -> POST /ode/task-event | /ode/appointment-event
// --------------------------------------------------------------------------- //
function medicalInitiate(referralId, sampleReferralCda, form) {
  // Build the enriched Referral Note from the intake so the FHIR the bridge
  // reconstructs (what the dentist reads) carries the full diagnose/treat/bill set.
  const rich = richReferral(referralId, form, "medical");
  return {
    endpoint: "/360x/inbound",
    kind: "360x-in",
    payload: envelope(referralId, "PCC-55", buildV2("request", rich, "medical"),
      [{ id: referralId + "-referral", mime_type: "text/xml", content: referralNoteCda(rich) }],
      { sender: MEDICAL_ADDR, recipient: DENTAL_ADDR }),
  };
}

function medicalReply(id, referralId, form) {
  const patient = patientFromForm(form, "medical");
  const r = reply(form);
  const acc = renderingProviderOf(form, "medical");   // dentist peer accepts
  switch (id) {
    case "accept": {
      const t = task(referralId, "in-progress");
      t.owner = { display: acc.name };
      if (acc.npi) t.owner.identifier = [{ system: "http://hl7.org/fhir/sid/us-npi", value: acc.npi }];
      t.note = [{ text: pick(r.acceptNote, "Referral received and accepted; patient will be seen.") }];
      if (r.expectedBy) t.restriction = { period: { end: r.expectedBy } };
      return { endpoint: "/ode/task-event", kind: "fhir-out", body: { task: t, result_resources: [] } };
    }
    case "decline": {
      const t = task(referralId, "rejected");
      const code = pick(r.declineReason, "insufficient-info");
      t.statusReason = { coding: [{ system: "urn:ohia:cow:decline-reason", code: code }], text: code };
      t.note = [{ text: pick(r.declineComment, "Unable to accept this referral.") }];
      return { endpoint: "/ode/task-event", kind: "fhir-out", body: { task: t, result_resources: [] } };
    }
    case "pcc59-interim": {
      const interim = [{ resourceType: "ClinicalImpression",
        summary: pick(r.interimNote, INTERIM_NOTE[0].summary) }];
      const t = task(referralId, "in-progress");
      t.note = [{ text: pick(r.interimNote, "Evaluation underway; findings pending.") }];
      return { endpoint: "/ode/task-event", kind: "fhir-out",
        body: { task: t, interim: true, result_resources: interim, patient: patient } };
    }
    case "pcc57-outcome": {
      const res = resultResourcesFromForm(form);
      const result = pick(r.outcomeResult, "treatment complete");
      const ci = res.find((x) => x.resourceType === "ClinicalImpression");
      if (ci) ci.summary = "Result: " + result + ". " + (r.outcomeNote || ci.summary);
      return { endpoint: "/ode/task-event", kind: "fhir-out",
        body: { task: task(referralId, "completed"), result_resources: res, patient: patient } };
    }
    case "pcc60-appointment":
      return { endpoint: "/ode/appointment-event", kind: "fhir-out",
        body: { referral_id: referralId, no_show: false,
          appointment_start: apptFromForm(form),
          location: pick(r.location, "Main clinic, Suite 200"),
          provider: providerString(acc), appt_type: pick(r.apptType, "in-person") } };
    case "pcc61-noshow":
      return { endpoint: "/ode/appointment-event", kind: "fhir-out",
        body: { referral_id: referralId, no_show: true,
          reason: pick(r.noshowReason, "no-show"),
          reschedule: pick(r.reschedule, "Attempting to reschedule; will advise.") } };
    default:
      return null;
  }
}

// PCC-58 Referral Cancellation — an INITIATOR action (Step 1 side). The initiator
// asks to stop the referral, and the other side confirms: dental-initiated asks via a FHIR
// Task change (the bridge emits ORC CA/CA); medical-initiated via an inbound ORC CA/CA.
function dentalCancel(referralId, form) {
  return { endpoint: "/ode/task-event", kind: "fhir-out",
    body: { task: task(referralId, "cancelled"), result_resources: [] } };
}
function medicalCancel(referralId, form) {
  return { endpoint: "/360x/inbound", kind: "360x-in",
    payload: envelope(referralId, "PCC-58", buildV2("cancel-request",
      richReferral(referralId, form, "medical"), "medical"), [],
      { sender: MEDICAL_ADDR, recipient: DENTAL_ADDR }) };
}

// Transaction catalog shared with the UI (labels + descriptions per persona).
const REPLY_CATALOG = [
  { id: "accept", label: "PCC-55 — Accept", tx: "PCC-55" },
  { id: "decline", label: "PCC-55 — Decline (PCC-56 after an accept)", tx: "PCC-55" },
  { id: "pcc59-interim", label: "PCC-59 — Interim Consultation Note", tx: "PCC-59" },
  { id: "pcc57-outcome", label: "PCC-57 — Referral Outcome", tx: "PCC-57" },
  { id: "pcc60-appointment", label: "PCC-60 — Appointment", tx: "PCC-60" },
  { id: "pcc61-noshow", label: "PCC-61 — No-Show", tx: "PCC-61" },
];

const DENTAL_REPLY_DESC = {
  "accept": "The physician accepts (OSU^O51, ORC OK/IP), with a note. Bridge writes Task.status=accepted.",
  "decline": "The physician declines (OSU^O51, ORC UA/CA) with a reason (ORC-16) and a comment. Bridge sets Task.status=rejected (failed after an accept). The ServiceRequest stays active.",
  "pcc59-interim": "The physician sends an interim note and finding (OSU^O51, ORC SC/A, with a C-CDA). Bridge parses the C-CDA to resources in Task.output; businessStatus=interim-results.",
  "pcc57-outcome": "The physician sends the final outcome (OSU^O51, ORC SC/CM, with a C-CDA). Bridge parses the C-CDA, adds the result as an Observation and completes the loop.",
  "pcc60-appointment": "The physician books an appointment (SIU^S12): time, provider, type, location. Bridge writes an Appointment (booked).",
  "pcc61-noshow": "The patient did not come (SIU^S26). Bridge writes a Communication.",
};

const MEDICAL_REPLY_DESC = {
  "accept": "The dental side accepts. Bridge emits OSU^O51 (ORC OK/IP); 360X has no field for who accepted or the expected date, so these go as comments (NTE).",
  "decline": "The dental side declines with a reason. Bridge emits OSU^O51 (ORC UA/CA) with the reason in ORC-16.",
  "pcc59-interim": "The dental side sends an interim finding. Bridge builds a C-CDA Consultation Note and emits OSU^O51 (ORC SC/A) with the document.",
  "pcc57-outcome": "The dental work is complete. Bridge builds the outcome C-CDA (with loss notes for dental content) and emits OSU^O51 (ORC SC/CM) with the document.",
  "pcc60-appointment": "The dental side books an appointment. Bridge emits SIU^S12.",
  "pcc61-noshow": "The patient did not come to the booked appointment (book one first). Bridge emits SIU^S26.",
};

module.exports = {
  REFERRAL_SYSTEM, DENTAL_ADDR, MEDICAL_ADDR, DEMO_PATIENT, DENTAL_RESULTS, INTERIM_NOTE,
  REPLY_CATALOG, DENTAL_REPLY_DESC, MEDICAL_REPLY_DESC,
  DEFAULT_MED_TO_DENTAL, DEFAULT_DENTAL_TO_MED, defaultsFor, richReferral, referralNoteCda,
  v2Timestamp, buildV2, msgId, envelope, consultationNoteCda, task, futureApptTs,
  dentalInitiate, dentalReply, medicalInitiate, medicalReply,
  dentalCancel, medicalCancel,
};
