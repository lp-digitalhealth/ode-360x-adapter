package net.oralhealthalliance.ode.arex;

import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.URI;
import java.net.URLEncoder;
import java.net.UnknownHostException;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.PrivateKey;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.regex.Pattern;
import net.oralhealthalliance.ode.ports.ContentEntry;
import net.oralhealthalliance.ode.ports.ContentFetcher;
import net.oralhealthalliance.ode.ports.Finding;
import net.oralhealthalliance.ode.ports.PullResult;
import net.oralhealthalliance.ode.ports.PulledObject;

/**
 * ARex content consumer ("arex"). Follows spec/mapping/attachments.md "Pulling": discovery,
 * private_key_jwt assertion (RS384/ES384), one token per manifest, published-manifest check,
 * object pull with size + SHA-256 verification. Only verified bytes are returned.
 *
 * <p>The client private key and the access tokens are never logged or put in a finding.
 * The manifest signature is not verified (finding SIGNATURE_NOT_VERIFIED on every pull).
 */
public final class ArexFetcher implements ContentFetcher {
    public static final String DETAILS_TYPE = "arex-manifest";
    public static final int MAX_OBJECTS = 20;
    public static final long MAX_OBJECT_BYTES = 10L * 1024 * 1024;
    public static final long MAX_PULL_BYTES = 50L * 1024 * 1024;
    private static final long MAX_JSON_BYTES = 2L * 1024 * 1024;
    private static final Pattern FHIR_ID = Pattern.compile("[A-Za-z0-9.\\-]{1,64}");

    private final String clientId;
    private final PrivateKey key;
    private final String kid;
    private final boolean allowInsecure;
    private final Duration timeout;
    private final HttpClient http;

    /**
     * @param allowInsecureTargets TEST ONLY: allow http and non-public addresses. Production MUST be false.
     */
    public ArexFetcher(String clientId, PrivateKey key, String kid, boolean allowInsecureTargets, Duration timeout) {
        this.clientId = clientId;
        this.key = key;
        this.kid = kid;
        this.allowInsecure = allowInsecureTargets;
        this.timeout = timeout;
        this.http = HttpClient.newBuilder().followRedirects(HttpClient.Redirect.NEVER)
            .connectTimeout(timeout).build();
    }

    @Override public String toString() { return "ArexFetcher[clientId=" + clientId + "]"; }

    // ---------------------------------------------------------------------------------- pull

    @Override
    public PullResult pull(String manifestId, String arexBase, List<ContentEntry> entries,
                           Map<String, Object> embedded) {
        return new Run(manifestId, arexBase, entries, embedded).run();
    }

    private final class Run {
        final String manifestId;
        final String base;
        final List<ContentEntry> entries;
        final Map<String, Object> embedded;
        final List<Finding> findings = new ArrayList<>();
        final List<PulledObject> objects = new ArrayList<>();
        URI baseUri;
        String tokenEndpoint;
        String detailsType = DETAILS_TYPE;
        List<String> scopes = List.of("system/List.rs", "system/Binary.r");

        Run(String manifestId, String base, List<ContentEntry> entries, Map<String, Object> embedded) {
            this.manifestId = manifestId;
            this.base = base == null ? "" : base.replaceAll("/+$", "");
            this.entries = entries == null ? List.of() : entries;
            this.embedded = embedded;
        }

        void find(String code, String msg) { findings.add(new Finding(code, msg)); }

        PullResult stop(String code, String msg) {
            find(code, msg);
            find("SIGNATURE_NOT_VERIFIED", "The manifest signature is not verified: this bridge does not check signatures yet. The ARex draft defines the signing form (FHIR Canonical JSON); no key source was found in it.");
            for (ContentEntry e : entries) {
                if (objects.stream().noneMatch(o -> o.entryId().equals(e.id()))) {
                    objects.add(new PulledObject(e.id(), "not-pulled", null, 0, null, null));
                }
            }
            return new PullResult("stopped", code, findings, objects);
        }

        PullResult run() {
            if (manifestId == null || !FHIR_ID.matcher(manifestId).matches()) {
                return stop("UNSAFE_URL_REFUSED", "The manifest id is not a valid FHIR id.");
            }
            String bad = urlProblem(base, null);
            if (bad != null) return stop(bad, "The ARex base was refused: " + safeUrl(base));
            baseUri = URI.create(base);

            // Payload-declared expiry (positive stop signal).
            ManifestView emb = embedded == null ? null : ManifestView.of(embedded);
            if (emb != null && emb.expires != null) {
                try {
                    if (Instant.parse(emb.expires).isBefore(Instant.now())) {
                        return stop("MANIFEST_EXPIRED_PER_PAYLOAD", "The manifest's arex-expires has passed.");
                    }
                } catch (Exception ignored) { /* unreadable expiry: not a stop signal */ }
            }

            // Discover.
            Map<String, Object> disc = discover();
            if (disc == null) return stop("TOKEN_ENDPOINT_NOT_DISCOVERED", "No smart-configuration document at the ARex base or its origin.");
            Object te = disc.get("token_endpoint");
            if (!(te instanceof String t) || t.isBlank()) {
                return stop("TOKEN_ENDPOINT_NOT_DISCOVERED", "The discovery document names no token_endpoint.");
            }
            tokenEndpoint = t;
            String tbad = urlProblem(tokenEndpoint, baseUri);
            if (tbad != null) return stop(tbad, "The token endpoint was refused: " + safeUrl(tokenEndpoint));
            if (disc.get("authorization_details_types_supported") instanceof List<?> types && !types.isEmpty()
                && !types.contains(DETAILS_TYPE)) {
                detailsType = String.valueOf(types.get(0));
                find("AUTHORIZATION_DETAILS_TYPE_ADJUSTED", "Server advertises authorization_details type " + detailsType + ".");
            }
            if (disc.get("scopes_supported") instanceof List<?> sup) {
                List<String> s = new ArrayList<>(scopes);
                for (String extra : List.of("system/DocumentReference.r", "system/Provenance.r")) {
                    if (sup.contains(extra)) s.add(extra);
                }
                scopes = s;
            }

            // Token (one per manifest).
            String token;
            try {
                token = requestToken();
            } catch (RefusedException e) {
                return stop("TOKEN_REFUSED", e.getMessage());
            }
            if (token == null) return stop("TOKEN_REFUSED", "The token request failed.");

            // Published manifest.
            Set<String> listed = null;
            Resp m = getQuiet(base + "/List/" + manifestId, token, "application/fhir+json", MAX_JSON_BYTES);
            if (m != null && m.status == 200) {
                try {
                    ManifestView pub = ManifestView.of(Json.readMap(m.body));
                    if (pub.status != null && !"current".equals(pub.status)) {
                        return stop("MANIFEST_NOT_CURRENT", "The published manifest status is " + pub.status + ".");
                    }
                    if (pub.status == null) {
                        find("PUBLISHED_MANIFEST_UNAVAILABLE", "The published manifest carries no status.");
                    }
                    listed = pub.entryIds;
                    if (emb != null && !emb.sameFacts(pub)) {
                        find("PUBLISHED_MANIFEST_DIFFERS", "The published manifest differs from the embedded copy.");
                    }
                } catch (Exception e) {
                    find("PUBLISHED_MANIFEST_UNAVAILABLE", "The published manifest could not be parsed.");
                }
            } else {
                find("PUBLISHED_MANIFEST_UNAVAILABLE", "The published manifest could not be read"
                    + (m == null ? "." : " (http-" + m.status + ")."));
            }
            if (listed == null && emb != null) listed = emb.entryIds;

            // Objects.
            long total = 0;
            int attempted = 0;
            for (ContentEntry e : entries) {
                if (listed != null && !listed.contains(e.id())) {
                    find("ENTRY_NOT_IN_A_MANIFEST", "Entry " + e.id() + " is not listed by the manifest.");
                    objects.add(new PulledObject(e.id(), "not-pulled", null, 0, null, null));
                    continue;
                }
                if (e.url() == null || e.url().isBlank() || e.sha256() == null || e.sha256().isBlank() || e.size() == null) {
                    find("ENTRY_INCOMPLETE", "Entry " + e.id() + " lacks a url, size or SHA-256.");
                    objects.add(new PulledObject(e.id(), "refused", null, 0, null, null));
                    continue;
                }
                if (attempted >= MAX_OBJECTS) {
                    find("OBJECT_LIMIT", "More than " + MAX_OBJECTS + " objects; " + e.id() + " not pulled.");
                    objects.add(new PulledObject(e.id(), "not-pulled", null, 0, null, null));
                    continue;
                }
                String ub = urlProblem(e.url(), baseUri);
                if (ub != null) {
                    find(ub, "Entry " + e.id() + " URL refused: " + safeUrl(e.url()));
                    objects.add(new PulledObject(e.id(), "refused", null, 0, null, null));
                    continue;
                }
                if (e.size() > MAX_OBJECT_BYTES) {
                    find("OBJECT_TOO_LARGE", "Entry " + e.id() + " declares " + e.size() + " bytes (limit " + MAX_OBJECT_BYTES + ").");
                    objects.add(new PulledObject(e.id(), "refused", null, 0, null, null));
                    continue;
                }
                if (total + e.size() > MAX_PULL_BYTES) {
                    find("OBJECT_LIMIT", "Pull would exceed " + MAX_PULL_BYTES + " bytes; " + e.id() + " not pulled.");
                    objects.add(new PulledObject(e.id(), "not-pulled", null, 0, null, null));
                    continue;
                }
                attempted++;
                PulledObject po = pullObject(e, token);
                if (po.bytes() != null) total += po.bytes().length;
                objects.add(po);
            }
            find("SIGNATURE_NOT_VERIFIED", "The manifest signature is not verified: this bridge does not check signatures yet. The ARex draft defines the signing form (FHIR Canonical JSON); no key source was found in it.");
            return new PullResult("complete", null, findings, objects);
        }

        String currentToken; // set by pullObject when it refreshes

        PulledObject pullObject(ContentEntry e, String token) {
            String tok = currentToken != null ? currentToken : token;
            Resp r;
            try {
                r = get(e.url(), tok, e.contentType() == null ? "*/*" : e.contentType(), MAX_OBJECT_BYTES);
                if (r.status == 401) {
                    try {
                        currentToken = requestToken();
                    } catch (RefusedException x) {
                        currentToken = null;
                    }
                    if (currentToken == null) {
                        find("TOKEN_REFUSED", "A new token was refused after a 401 on " + e.id() + ".");
                        return new PulledObject(e.id(), "http-401", null, 0, null, null);
                    }
                    r = get(e.url(), currentToken, e.contentType() == null ? "*/*" : e.contentType(), MAX_OBJECT_BYTES);
                }
            } catch (TooLargeException x) {
                find("OBJECT_TOO_LARGE", "Entry " + e.id() + " exceeded " + MAX_OBJECT_BYTES + " bytes in transfer.");
                return new PulledObject(e.id(), "refused", null, 0, null, null);
            } catch (IOException | InterruptedException x) {
                if (x instanceof InterruptedException) Thread.currentThread().interrupt();
                find("TRANSFER_ERROR", "Transfer failed for " + e.id() + ".");
                return new PulledObject(e.id(), "not-pulled", null, 0, null, null);
            }
            if (r.status >= 300 && r.status < 400) {
                find("UNSAFE_URL_REFUSED", "Entry " + e.id() + " answered a redirect (" + r.status + "); redirects are never followed.");
                return new PulledObject(e.id(), "http-" + r.status, null, 0, null, null);
            }
            if (r.status != 200) {
                return new PulledObject(e.id(), "http-" + r.status, null, 0, null, null);
            }
            byte[] b = r.body;
            String actualSha = sha256(b);
            if (b.length != e.size()) {
                find("SIZE_MISMATCH", "Entry " + e.id() + " declared " + e.size() + " bytes, received " + b.length + ".");
                return new PulledObject(e.id(), "size-mismatch", null, b.length, actualSha, null);
            }
            if (!actualSha.equalsIgnoreCase(e.sha256())) {
                find("DIGEST_MISMATCH", "Entry " + e.id() + " SHA-256 does not match; bytes discarded.");
                return new PulledObject(e.id(), "digest-mismatch", null, b.length, actualSha, null);
            }
            String sniffed = TypeSniffer.sniff(b);
            if (sniffed == null) {
                find("ATTACHMENT_KIND_NOT_RECOGNISED", "Entry " + e.id() + " is not a recognised JPEG, PNG, PDF or text object.");
            } else if (e.contentType() != null && !e.contentType().toLowerCase(Locale.ROOT).startsWith(sniffed)) {
                find("CONTENT_TYPE_MISMATCH", "Entry " + e.id() + " declares " + e.contentType() + " but the bytes are " + sniffed + ".");
            }
            return new PulledObject(e.id(), "saved", sniffed == null ? "application/octet-stream" : sniffed,
                b.length, actualSha, b);
        }

        // ------------------------------------------------------------------ discovery + token

        Map<String, Object> discover() {
            String origin = originOf(baseUri);
            for (String url : List.of(base + "/.well-known/smart-configuration",
                                      origin + "/.well-known/smart-configuration")) {
                Resp r = getQuiet(url, null, "application/json", MAX_JSON_BYTES);
                if (r != null && r.status == 200) {
                    try { return Json.readMap(r.body); } catch (Exception ignored) { /* try next */ }
                }
            }
            return null;
        }

        /** One token for this manifest. Transport error: retry once with a NEW assertion. */
        String requestToken() throws RefusedException {
            for (int attempt = 0; attempt < 2; attempt++) {
                String form = "grant_type=client_credentials"
                    + "&client_assertion_type=" + enc("urn:ietf:params:oauth:client-assertion-type:jwt-bearer")
                    + "&client_assertion=" + enc(assertion())
                    + "&scope=" + enc(String.join(" ", scopes))
                    + "&authorization_details=" + enc(Json.write(List.of(Map.of("type", detailsType, "manifest", manifestId))));
                try {
                    HttpRequest req = HttpRequest.newBuilder(URI.create(tokenEndpoint)).timeout(timeout)
                        .header("Content-Type", "application/x-www-form-urlencoded")
                        .header("Accept", "application/json")
                        .POST(HttpRequest.BodyPublishers.ofString(form)).build();
                    HttpResponse<InputStream> resp = http.send(req, HttpResponse.BodyHandlers.ofInputStream());
                    byte[] body = readLimited(resp.body(), MAX_JSON_BYTES);
                    if (resp.statusCode() != 200) {
                        throw new RefusedException("The token endpoint answered http-" + resp.statusCode() + ".");
                    }
                    Object at = Json.readMap(body).get("access_token");
                    if (at instanceof String s && !s.isBlank()) return s;
                    throw new RefusedException("The token response held no access_token.");
                } catch (RefusedException e) {
                    throw e;
                } catch (IOException e) {
                    if (attempt == 0) {
                        find("TOKEN_REQUEST_RETRIED", "Token request failed in transport; retried once with a new assertion.");
                        continue;
                    }
                    throw new RefusedException("The token request failed in transport.");
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw new RefusedException("The token request was interrupted.");
                }
            }
            return null;
        }

        String assertion() {
            Map<String, Object> c = new LinkedHashMap<>();
            c.put("iss", clientId);
            c.put("sub", clientId);
            c.put("aud", tokenEndpoint);
            c.put("exp", Instant.now().plusSeconds(120).getEpochSecond());
            c.put("jti", UUID.randomUUID().toString());
            return Jwt.sign(key, kid, c);
        }
    }

    // -------------------------------------------------------------------------- HTTP helpers

    private record Resp(int status, byte[] body) {}

    private static final class RefusedException extends Exception {
        RefusedException(String m) { super(m); }
    }

    private static final class TooLargeException extends IOException {}

    private Resp get(String url, String token, String accept, long max) throws IOException, InterruptedException {
        HttpRequest.Builder b = HttpRequest.newBuilder(URI.create(url)).timeout(timeout).header("Accept", accept).GET();
        if (token != null) b.header("Authorization", "Bearer " + token);
        HttpResponse<InputStream> resp = http.send(b.build(), HttpResponse.BodyHandlers.ofInputStream());
        try (InputStream in = resp.body()) {
            if (resp.statusCode() >= 300 && resp.statusCode() < 400) return new Resp(resp.statusCode(), new byte[0]);
            return new Resp(resp.statusCode(), readLimited(in, max));
        }
    }

    /** Like get, but a transport error or oversized body is reported as null. */
    private Resp getQuiet(String url, String token, String accept, long max) {
        try {
            return get(url, token, accept, max);
        } catch (IOException e) {
            return null;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return null;
        }
    }

    private static byte[] readLimited(InputStream in, long max) throws IOException {
        byte[] b = in.readNBytes((int) max + 1);
        if (b.length > max) throw new TooLargeException();
        return b;
    }

    // ------------------------------------------------------------------------- safety rules

    /**
     * Null if the URL is acceptable; else UNSAFE_URL_REFUSED or HOST_NOT_FOUND.
     * Rules: https (unless insecure), public address (unless insecure), same origin as the base.
     */
    String urlProblem(String url, URI baseUri) {
        URI u;
        try { u = URI.create(url); } catch (Exception e) { return "UNSAFE_URL_REFUSED"; }
        String scheme = u.getScheme() == null ? "" : u.getScheme().toLowerCase(Locale.ROOT);
        if (u.getHost() == null || u.getUserInfo() != null) return "UNSAFE_URL_REFUSED";
        if (!(scheme.equals("https") || (allowInsecure && scheme.equals("http")))) return "UNSAFE_URL_REFUSED";
        if (baseUri != null && !originOf(u).equals(originOf(baseUri))) return "UNSAFE_URL_REFUSED";
        InetAddress[] addrs;
        try { addrs = InetAddress.getAllByName(u.getHost()); }
        catch (UnknownHostException e) { return "HOST_NOT_FOUND"; }
        if (!allowInsecure) {
            for (InetAddress a : addrs) if (!isPublic(a)) return "UNSAFE_URL_REFUSED";
        }
        return null;
    }

    static boolean isPublic(InetAddress a) {
        if (a.isAnyLocalAddress() || a.isLoopbackAddress() || a.isLinkLocalAddress()
            || a.isSiteLocalAddress() || a.isMulticastAddress()) return false;
        byte[] b = a.getAddress();
        if (b.length == 4) {
            int b0 = b[0] & 0xff, b1 = b[1] & 0xff;
            if (b0 == 0) return false;
            if (b0 == 100 && b1 >= 64 && b1 <= 127) return false;   // CGNAT
            if (b0 == 192 && b1 == 0 && (b[2] & 0xff) == 0) return false; // 192.0.0.0/24
            if (b0 >= 240) return false;
        } else if (b.length == 16) {
            if ((b[0] & 0xfe) == 0xfc) return false;                  // fc00::/7 unique local
        }
        return true;
    }

    static String originOf(URI u) {
        String scheme = u.getScheme().toLowerCase(Locale.ROOT);
        int port = u.getPort() != -1 ? u.getPort() : (scheme.equals("https") ? 443 : 80);
        return scheme + "://" + u.getHost().toLowerCase(Locale.ROOT) + ":" + port;
    }

    private static String safeUrl(String url) { return url == null ? "" : (url.length() > 200 ? url.substring(0, 200) : url); }
    private static String enc(String s) { return URLEncoder.encode(s, StandardCharsets.UTF_8); }

    static String sha256(byte[] b) {
        try {
            return java.util.HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(b));
        } catch (Exception e) { throw new IllegalStateException(e); }
    }

    // -------------------------------------------------------------------- manifest facts

    /** The facts a consumer acts on, read from a manifest List (JSON map). */
    static final class ManifestView {
        String status, expires, requestingOrg;
        final Set<String> entryIds = new HashSet<>();

        @SuppressWarnings("unchecked")
        static ManifestView of(Map<String, Object> m) {
            ManifestView v = new ManifestView();
            v.status = m.get("status") instanceof String s ? s : null;
            if (m.get("extension") instanceof List<?> exts) {
                for (Object o : exts) {
                    if (!(o instanceof Map<?, ?> e)) continue;
                    String url = String.valueOf(e.get("url"));
                    if (url.endsWith("arex-expires")) {
                        v.expires = e.get("valueInstant") instanceof String s ? s : null;
                    } else if (url.endsWith("arex-transaction-context") && e.get("extension") instanceof List<?> parts) {
                        for (Object po : parts) {
                            if (po instanceof Map<?, ?> p && "requestingOrganization".equals(p.get("url"))
                                && p.get("valueReference") instanceof Map<?, ?> vr) {
                                v.requestingOrg = String.valueOf(vr.get("reference"));
                            }
                        }
                    }
                }
            }
            if (m.get("entry") instanceof List<?> es) {
                for (Object o : es) {
                    if (o instanceof Map<?, ?> e && e.get("item") instanceof Map<?, ?> it && it.get("reference") instanceof String r) {
                        v.entryIds.add(r.substring(r.lastIndexOf('/') + 1));
                    }
                }
            }
            return v;
        }

        boolean sameFacts(ManifestView o) {
            return java.util.Objects.equals(expires, o.expires)
                && java.util.Objects.equals(requestingOrg, o.requestingOrg)
                && entryIds.equals(o.entryIds);
        }
    }
}
