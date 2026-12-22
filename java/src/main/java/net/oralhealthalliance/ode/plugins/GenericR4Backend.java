package net.oralhealthalliance.ode.plugins;

import com.fasterxml.jackson.core.type.TypeReference;
import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import net.oralhealthalliance.ode.arex.Json;
import net.oralhealthalliance.ode.ports.FhirBackend;

/**
 * "generic-r4": any conformant FHIR R4 server. Minimal: transaction POST to the base, JSON-Patch
 * status updates, reads, and find_by_referral by {@code identifier}. Dry-run does no HTTP.
 * Subclasses add authentication ({@link #authHeaders}), a different FHIR root and delivery routing.
 */
public class GenericR4Backend implements FhirBackend {
    public static final String SYS_REFERRAL_ID = "urn:ohia:referral-id";
    public static final String SUB_STATUS_SYSTEM = "http://hl7.org/fhir/us/ode/CodeSystem/ode-referral-sub-status";

    protected final String baseUrl;
    protected final boolean dryRun;
    protected final Duration timeout;
    private final HttpClient http;

    public GenericR4Backend(String baseUrl, boolean dryRun, Duration timeout) {
        this.baseUrl = baseUrl == null ? "" : baseUrl.replaceAll("/+$", "");
        this.dryRun = dryRun;
        this.timeout = timeout;
        this.http = HttpClient.newBuilder().connectTimeout(timeout).followRedirects(HttpClient.Redirect.NEVER).build();
    }

    /** The FHIR REST root: the base itself for a generic server. */
    protected String fhirRoot() { return baseUrl; }

    /** Extra request headers (authentication). Values are never logged. */
    protected Map<String, String> authHeaders() { return Map.of(); }

    /** Where {@link #submitReferralBundle} posts. */
    protected String submitUrl() { return baseUrl; }

    /** Hook: response headers of a submit. */
    protected void onSubmitResponse(Map<String, Object> bundle, Map<String, List<String>> headers) {}

    // -------------------------------------------------------------------------- writes

    @Override
    public Map<String, Object> submitReferralBundle(Map<String, Object> bundle) {
        if (dryRun) return echo(bundle);
        Resp r = send("POST", submitUrl(), "application/fhir+json", Json.write(bundle));
        Map<String, Object> out = parse(r);
        onSubmitResponse(bundle, r.headers());
        return out;
    }

    @Override
    public Map<String, Object> updateTaskStatus(String taskId, String status, String reason) {
        return updateTaskStatus(taskId, status, reason, null, null);
    }

    @Override
    public Map<String, Object> updateTaskStatus(String taskId, String status, String reason,
                                                String businessStatus, List<Map<String, Object>> outputs) {
        Map<String, Object> reasonVal = reason == null ? null : Map.of("text", reason);
        Map<String, Object> bs = businessStatus == null ? null
            : Map.of("coding", List.of(Map.of("system", SUB_STATUS_SYSTEM, "code", businessStatus)));
        if (dryRun) {
            Map<String, Object> t = new LinkedHashMap<>();
            t.put("resourceType", "Task");
            t.put("id", taskId);
            t.put("status", status);
            if (reasonVal != null) t.put("statusReason", reasonVal);
            if (bs != null) t.put("businessStatus", bs);
            if (outputs != null && !outputs.isEmpty()) t.put("output", outputs);
            return t;
        }
        List<Map<String, Object>> patch = new ArrayList<>();
        patch.add(op("replace", "/status", status));
        if (reasonVal != null) patch.add(op("add", "/statusReason", reasonVal));
        if (bs != null) patch.add(op("add", "/businessStatus", bs));
        if (outputs != null && !outputs.isEmpty()) patch.add(op("add", "/output", outputs));
        return parse(send("PATCH", fhirRoot() + "/Task/" + enc(taskId), "application/json-patch+json", Json.write(patch)));
    }

    @Override
    public Map<String, Object> updateRequestStatus(String requestId, String status, String reason) {
        if (dryRun) {
            Map<String, Object> sr = new LinkedHashMap<>();
            sr.put("resourceType", "ServiceRequest");
            sr.put("id", requestId);
            sr.put("status", status);
            return sr;
        }
        return parse(send("PATCH", fhirRoot() + "/ServiceRequest/" + enc(requestId), "application/json-patch+json",
            Json.write(List.of(op("replace", "/status", status)))));
    }

    // -------------------------------------------------------------------------- reads

    @Override
    public Map<String, Object> getTask(String taskId) {
        if (dryRun) return Map.of("resourceType", "Task", "id", taskId, "status", "requested");
        return parse(send("GET", fhirRoot() + "/Task/" + enc(taskId), null, null));
    }

    @Override
    @SuppressWarnings("unchecked")
    public List<Map<String, Object>> fetchResults(String taskId) {
        if (dryRun) return List.of();
        List<Map<String, Object>> out = new ArrayList<>();
        Object outputs = getTask(taskId).get("output");
        if (outputs instanceof List<?> l) {
            for (Object o : l) {
                if (o instanceof Map<?, ?> m && m.get("valueReference") instanceof Map<?, ?> vr
                    && vr.get("reference") instanceof String ref && ref.matches("[A-Za-z]+/[A-Za-z0-9.\\-]+")) {
                    out.add(parse(send("GET", fhirRoot() + "/" + ref, null, null)));
                }
            }
        }
        return out;
    }

    @Override
    @SuppressWarnings("unchecked")
    public List<Map<String, Object>> findByReferral(String referralId) {
        if (dryRun) return List.of();
        String ident = URLEncoder.encode(SYS_REFERRAL_ID + "|" + referralId, StandardCharsets.UTF_8);
        List<Map<String, Object>> out = new ArrayList<>();
        for (String type : List.of("Task", "ServiceRequest")) {
            Map<String, Object> bundle = parse(send("GET", fhirRoot() + "/" + type + "?identifier=" + ident, null, null));
            if (bundle.get("entry") instanceof List<?> es) {
                for (Object e : es) {
                    if (e instanceof Map<?, ?> em && em.get("resource") instanceof Map<?, ?> r) {
                        out.add((Map<String, Object>) r);
                    }
                }
            }
        }
        return out;
    }

    // -------------------------------------------------------------------------- helpers

    protected record Resp(int status, byte[] body, Map<String, List<String>> headers) {}

    /** Sends one request. Auth headers are added here; failures never echo them. */
    protected Resp send(String method, String url, String contentType, String body) {
        HttpRequest.Builder b = HttpRequest.newBuilder(URI.create(url)).timeout(timeout)
            .header("Accept", "application/fhir+json, application/json");
        if (contentType != null) b.header("Content-Type", contentType);
        authHeaders().forEach(b::header);
        b.method(method, body == null ? HttpRequest.BodyPublishers.noBody()
            : HttpRequest.BodyPublishers.ofString(body, StandardCharsets.UTF_8));
        try {
            HttpResponse<byte[]> r = http.send(b.build(), HttpResponse.BodyHandlers.ofByteArray());
            Resp resp = new Resp(r.statusCode(), r.body(), r.headers().map());
            if (resp.status() >= 400) throw failure(resp);
            return resp;
        } catch (IOException e) {
            throw new BackendException(0, scrub("Transport failure calling " + method + " " + url + " (" + e.getClass().getSimpleName() + ")"));
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new BackendException(0, "Interrupted");
        }
    }

    /** Maps an error status to the bridge's errors: 422 bad input, everything else a backend failure. */
    protected BackendException failure(Resp r) {
        String text = scrub(diagnostics(r.body()));
        if (r.status() == 422) return new BadInputException("Server refused the content as bad input" + text);
        return new BackendException(r.status(), "Backend answered http-" + r.status() + text);
    }

    private static String diagnostics(byte[] body) {
        try {
            Map<String, Object> m = Json.readMap(body);
            if (m.get("issue") instanceof List<?> l && !l.isEmpty() && l.get(0) instanceof Map<?, ?> i) {
                Object d = i.get("diagnostics");
                if (d != null) return ": " + (String.valueOf(d).length() > 300 ? String.valueOf(d).substring(0, 300) : d);
            }
        } catch (Exception ignored) { /* no usable body */ }
        return "";
    }

    /** Subclasses hide secrets from any message they build. */
    protected String scrub(String s) { return s; }

    protected Map<String, Object> parse(Resp r) {
        try {
            return Json.MAPPER.readValue(r.body(), new TypeReference<Map<String, Object>>() {});
        } catch (IOException e) {
            throw new BackendException(r.status(), "Backend answer was not a JSON object");
        }
    }

    private static Map<String, Object> op(String op, String path, Object value) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("op", op);
        m.put("path", path);
        m.put("value", value);
        return m;
    }

    private static String enc(String s) { return URLEncoder.encode(s, StandardCharsets.UTF_8); }

    @SuppressWarnings("unchecked")
    static Map<String, Object> echo(Map<String, Object> bundle) {
        List<Map<String, Object>> entries = new ArrayList<>();
        int i = 0;
        if (bundle.get("entry") instanceof List<?> es) {
            for (Object e : es) {
                i++;
                Map<String, Object> res = new LinkedHashMap<>((Map<String, Object>) ((Map<String, Object>) e).get("resource"));
                String type = String.valueOf(res.get("resourceType"));
                res.put("id", type.toLowerCase() + "-" + i);
                Map<String, Object> entry = new LinkedHashMap<>();
                entry.put("response", Map.of("status", "201 Created", "location", type + "/" + res.get("id")));
                entry.put("resource", res);
                entries.add(entry);
            }
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("resourceType", "Bundle");
        out.put("type", "transaction-response");
        out.put("entry", entries);
        return out;
    }
}
