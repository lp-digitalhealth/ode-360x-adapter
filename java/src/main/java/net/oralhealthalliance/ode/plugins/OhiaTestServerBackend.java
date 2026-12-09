package net.oralhealthalliance.ode.plugins;

import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * "ohia-test-server": drives the OHIA FHIR test server (spec/contract/ohia-test-server.md).
 * Bearer token on every call ({@code Authorization: Bearer <token>}), never logged or echoed.
 * Delivery: receive (POST /ode/receive/{uc}) | hie (POST /hie/connie/fhir) | store (POST /fhir).
 * The receipt id of a receive delivery is captured from {@code X-Receipt-Id} (else the {@code Link}
 * header with rel="receipt"); read it later with {@link #readReceipt}.
 */
public final class OhiaTestServerBackend extends GenericR4Backend {
    public enum Delivery { RECEIVE, HIE, STORE }
    private static final Pattern LINK_RECEIPT = Pattern.compile("<[^>]*/ode/receipts/([^>/?]+)[^>]*>\\s*;\\s*rel=\"?receipt\"?");

    private final String token;
    private final Delivery delivery;
    private final String useCase;
    private volatile String lastReceiptId;
    private final Map<String, String> receiptsByReferral = new ConcurrentHashMap<>();

    /** @param rootUrl the server root (https://&lt;server-host&gt;), no /fhir, no trailing slash. */
    public OhiaTestServerBackend(String rootUrl, String bearerToken, Delivery delivery, String useCase,
                                 boolean dryRun, Duration timeout) {
        super(rootUrl, dryRun, timeout);
        if (!dryRun && (bearerToken == null || bearerToken.isBlank())) {
            throw new IllegalArgumentException("ode_native_bearer_token is required unless dry_run");
        }
        this.token = bearerToken == null ? "" : bearerToken;
        this.delivery = delivery == null ? Delivery.RECEIVE : delivery;
        this.useCase = useCase == null ? "uc03" : useCase;
    }

    @Override public String toString() { return "OhiaTestServerBackend[" + baseUrl + ", " + delivery + "]"; }

    @Override protected String fhirRoot() { return baseUrl + "/fhir"; }

    @Override protected Map<String, String> authHeaders() {
        return Map.of("Authorization", "Bearer " + token);
    }

    @Override protected String submitUrl() {
        return switch (delivery) {
            case RECEIVE -> baseUrl + "/ode/receive/" + useCase;
            case HIE -> baseUrl + "/hie/connie/fhir";
            case STORE -> baseUrl + "/fhir";
        };
    }

    @Override protected String scrub(String s) {
        return token.isEmpty() ? s : s.replace(token, "***");
    }

    @Override
    protected void onSubmitResponse(Map<String, Object> bundle, Map<String, List<String>> headers) {
        if (delivery != Delivery.RECEIVE) return;
        String id = null;
        for (var e : headers.entrySet()) {
            if (e.getKey().equalsIgnoreCase("X-Receipt-Id") && !e.getValue().isEmpty()) id = e.getValue().get(0).trim();
        }
        if (id == null || id.isEmpty()) {
            for (var e : headers.entrySet()) {
                if (!e.getKey().equalsIgnoreCase("Link")) continue;
                for (String v : e.getValue()) {
                    Matcher m = LINK_RECEIPT.matcher(v);
                    if (m.find()) id = m.group(1);
                }
            }
        }
        if (id == null || id.isEmpty()) return;
        lastReceiptId = id;
        String ref = referralId(bundle);
        if (ref != null) receiptsByReferral.put(ref, id);
    }

    /** The receipt id of the most recent receive delivery, or null. */
    public String lastReceiptId() { return lastReceiptId; }

    /** The receipt id recorded for a referral id, or null. */
    public String receiptIdFor(String referralId) { return receiptsByReferral.get(referralId); }

    /** GET /ode/receipts/{id}; with wait=true the server waits (tests only). A failed pull is a result, not an error. */
    public Map<String, Object> readReceipt(String receiptId, boolean wait) {
        if (dryRun) return Map.of("state", "complete", "findings", List.of(), "objects", List.of());
        if (!receiptId.matches("[A-Za-z0-9._\\-]+")) throw new IllegalArgumentException("bad receipt id");
        return parse(send("GET", baseUrl + "/ode/receipts/" + receiptId + (wait ? "?wait=true" : ""), null, null));
    }

    @SuppressWarnings("unchecked")
    private static String referralId(Map<String, Object> bundle) {
        if (!(bundle.get("entry") instanceof List<?> es)) return null;
        for (Object e : es) {
            if (e instanceof Map<?, ?> em && em.get("resource") instanceof Map<?, ?> r
                && r.get("identifier") instanceof List<?> ids) {
                for (Object i : ids) {
                    if (i instanceof Map<?, ?> im && SYS_REFERRAL_ID.equals(im.get("system")) && im.get("value") instanceof String v) {
                        return v;
                    }
                }
            }
        }
        return null;
    }
}
