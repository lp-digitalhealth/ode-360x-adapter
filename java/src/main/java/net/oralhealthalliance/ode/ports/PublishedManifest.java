package net.oralhealthalliance.ode.ports;

import java.util.List;
import java.util.Map;

/** The manifest List and its content-entry DocumentReferences (FHIR JSON as maps). */
public record PublishedManifest(String manifestId, Map<String, Object> manifest,
                                List<Map<String, Object>> contentEntries) {}
