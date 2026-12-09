package net.oralhealthalliance.ode.arex;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.PublicKey;
import java.security.SecureRandom;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import net.oralhealthalliance.ode.ports.ContentPublisher;
import net.oralhealthalliance.ode.ports.PublishObject;
import net.oralhealthalliance.ode.ports.PublishedManifest;

/**
 * ARex content server ("arex-server"): the {@link ContentPublisher} plus its HTTP face on the JDK's
 * {@code com.sun.net.httpserver}. Routes under {@code <publicBaseUrl>/arex}: smart-configuration,
 * jwks.json, POST auth/token, GET List/{id}, GET Binary/{id} (Range supported).
 * Rules per spec/mapping/attachments.md "ARex content server": token = one manifest, 300 s; entitlement
 * rechecked on every request, never-entitled answers 404 (never 403); digests verified before serving.
 */
public final class ArexServer implements ContentPublisher {
    public static final String ARex = "http://fhir.onyxhealth.io/us/arex/StructureDefinition/";
    public static final int TOKEN_LIFETIME_SECONDS = 300;
    private static final Duration MAX_ASSERTION_LIFETIME = Duration.ofMinutes(5);
    private static final Duration SKEW = Duration.ofSeconds(30);
    private static final String ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer";
    private static final Set<String> SCOPES = Set.of("system/List.rs", "system/List.r", "system/Binary.r",
            "system/DocumentReference.r", "system/Provenance.r");
    private static final Pattern RANGE = Pattern.compile("bytes=(\\d*)-(\\d*)");

    private record Client(String clientId, String organization, Map<String, Object> jwk, PublicKey key) {}
    private record Stored(byte[] bytes, String contentType, String name, String sha256, String manifestId) {}
    private static final class Manifest {
        final String id; final Map<String, Object> resource; final String receiver; final Instant expires;
        volatile boolean retracted;
        Manifest(String id, Map<String, Object> r, String receiver, Instant expires) {
            this.id = id; this.resource = r; this.receiver = receiver; this.expires = expires;
        }
    }
    private record Token(String clientId, String manifestId, Instant expires) {}

    private final Clock clock;
    private final int manifestTtlDays;
    private final KeyPair serverKey;
    private final String serverKid;
    private volatile String publicBaseUrl;
    private HttpServer http;

    private final Map<String, Client> clients = new ConcurrentHashMap<>();
    private final Map<String, Manifest> manifests = new ConcurrentHashMap<>();
    private final Map<String, Stored> objects = new ConcurrentHashMap<>();
    private final Map<String, Token> tokens = new ConcurrentHashMap<>();
    private final Map<String, Instant> seenJti = new ConcurrentHashMap<>();
    private final SecureRandom random = new SecureRandom();

    /**
     * @param publicBaseUrl base for the bridge's content URLs (https in production; may be null and
     *                      set later with {@link #setPublicBaseUrl} or by {@link #start})
     * @param serverKey     the bridge's own signing key pair (public half served at jwks.json); null generates RSA-2048
     */
    public ArexServer(String publicBaseUrl, KeyPair serverKey, int manifestTtlDays, Clock clock) {
        this.publicBaseUrl = publicBaseUrl == null ? null : publicBaseUrl.replaceAll("/+$", "");
        this.manifestTtlDays = manifestTtlDays;
        this.clock = clock;
        try {
            if (serverKey == null) {
                KeyPairGenerator g = KeyPairGenerator.getInstance("RSA");
                g.initialize(2048);
                serverKey = g.generateKeyPair();
            }
        } catch (Exception e) { throw new IllegalStateException(e); }
        this.serverKey = serverKey;
        this.serverKid = "arex-server-" + UUID.randomUUID().toString().substring(0, 8);
    }

    public ArexServer(String publicBaseUrl) { this(publicBaseUrl, null, 30, Clock.systemUTC()); }

    public void setPublicBaseUrl(String url) { this.publicBaseUrl = url.replaceAll("/+$", ""); }
    public String publicBaseUrl() { return publicBaseUrl; }
    public String issuer() { return publicBaseUrl + "/arex"; }
    public String tokenEndpoint() { return issuer() + "/auth/token"; }

    /** Operator registry: a receiver's client id, the organization it plays, and its public JWK. */
    public void registerClient(String clientId, String organization, Map<String, Object> publicJwk) {
        try {
            clients.put(clientId, new Client(clientId, organization, publicJwk, Jwk.toPublicKey(publicJwk)));
        } catch (Exception e) {
            throw new IllegalArgumentException("unusable public JWK for client " + clientId);
        }
    }

    // ------------------------------------------------------------------------- publisher

    @Override
    public PublishedManifest publish(String referralId, String requestingOrganization,
                                     String receiverClientId, List<PublishObject> objs) {
        if (publicBaseUrl == null) throw new IllegalStateException("publicBaseUrl is not set");
        if (objs == null || objs.isEmpty()) throw new IllegalArgumentException("no objects to publish");
        String mid = "arex-manifest-" + UUID.randomUUID().toString().substring(0, 12);
        Instant now = clock.instant();
        Instant expires = now.plus(Duration.ofDays(manifestTtlDays));
        String org = requestingOrganization.contains("/") ? requestingOrganization : "Organization/" + requestingOrganization;

        List<Map<String, Object>> entries = new ArrayList<>();
        List<Map<String, Object>> listEntries = new ArrayList<>();
        int n = 0;
        for (PublishObject o : objs) {
            n++;
            String eid = mid + "-entry-" + n;
            String sha = ArexFetcher.sha256(o.bytes());
            objects.put(eid, new Stored(o.bytes().clone(), o.contentType(), o.name(), sha, mid));
            Map<String, Object> digest = ext(ARex + "arex-digest", "extension",
                List.of(Map.of("url", "algorithm", "valueCode", "sha-256"), Map.of("url", "value", "valueString", sha)));
            Map<String, Object> att = new LinkedHashMap<>();
            att.put("extension", List.of(digest));
            att.put("contentType", o.contentType());
            att.put("url", issuer() + "/Binary/" + eid);
            att.put("size", o.bytes().length);
            if (o.name() != null) att.put("title", o.name());
            Map<String, Object> dr = new LinkedHashMap<>();
            dr.put("resourceType", "DocumentReference");
            dr.put("id", eid);
            dr.put("meta", Map.of("profile", List.of(ARex + "arex-content-entry")));
            dr.put("status", "current");
            dr.put("type", Map.of("text", o.name() == null ? "Attachment" : o.name()));
            dr.put("content", List.of(Map.of("attachment", att)));
            entries.add(dr);
            listEntries.add(Map.of("item", Map.of("reference", "DocumentReference/" + eid)));
        }

        Map<String, Object> ctx = ext(ARex + "arex-transaction-context", "extension", List.of(
            Map.of("url", "businessIdentifier", "valueIdentifier", Map.of("system", "urn:ohia:referral-id", "value", referralId)),
            Map.of("url", "requestingOrganization", "valueReference", Map.of("reference", org))));
        Map<String, Object> list = new LinkedHashMap<>();
        list.put("resourceType", "List");
        list.put("id", mid);
        list.put("meta", Map.of("profile", List.of(ARex + "arex-manifest")));
        list.put("extension", List.of(
            Map.of("url", ARex + "arex-expires", "valueInstant", expires.toString()),
            Map.of("url", ARex + "arex-requires-access-token", "valueBoolean", true),
            ctx));
        list.put("identifier", List.of(Map.of("system", issuer() + "/manifest-id", "value", mid)));
        list.put("status", "current");
        list.put("mode", "snapshot");
        list.put("title", "Attachments for referral " + referralId);
        list.put("date", now.toString());
        list.put("entry", listEntries);
        manifests.put(mid, new Manifest(mid, list, receiverClientId, expires));
        return new PublishedManifest(mid, list, entries);
    }

    @Override
    public void retract(String manifestId) {
        Manifest m = manifests.get(manifestId);
        if (m != null) {
            m.retracted = true;
            m.resource.put("status", "entered-in-error");
        }
    }

    private static Map<String, Object> ext(String url, String key, Object value) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("url", url);
        m.put(key, value);
        return m;
    }

    // ------------------------------------------------------------------------- HTTP face

    /** Starts the HTTP face. A null public base URL becomes http://127.0.0.1:port (tests). */
    public synchronized void start(String host, int port) throws IOException {
        http = HttpServer.create(new InetSocketAddress(InetAddress.getByName(host), port), 0);
        http.createContext("/arex", this::handle);
        http.start();
        if (publicBaseUrl == null) publicBaseUrl = "http://" + host + ":" + http.getAddress().getPort();
    }

    public int port() { return http.getAddress().getPort(); }
    public synchronized void stop() { if (http != null) { http.stop(0); http = null; } }

    private void handle(HttpExchange ex) throws IOException {
        try {
            String path = ex.getRequestURI().getPath().substring("/arex".length());
            String method = ex.getRequestMethod();
            if (method.equals("GET") && path.equals("/.well-known/smart-configuration")) {
                json(ex, 200, discovery());
            } else if (method.equals("GET") && path.equals("/jwks.json")) {
                reply(ex, 200, "application/jwk-set+json",
                    Json.write(Map.of("keys", List.of(Jwk.fromPublicKey(serverKey.getPublic(), serverKid)))).getBytes(StandardCharsets.UTF_8), null);
            } else if (method.equals("POST") && path.equals("/auth/token")) {
                token(ex);
            } else if (method.equals("GET") && path.startsWith("/List/")) {
                manifest(ex, path.substring(6));
            } else if (method.equals("GET") && path.startsWith("/Binary/")) {
                binary(ex, path.substring(8));
            } else {
                notFound(ex);
            }
        } catch (RuntimeException e) {
            json(ex, 500, outcome("exception", "Server error."));
        } finally {
            ex.close();
        }
    }

    private Map<String, Object> discovery() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("issuer", issuer());
        m.put("token_endpoint", tokenEndpoint());
        m.put("grant_types_supported", List.of("client_credentials"));
        m.put("token_endpoint_auth_methods_supported", List.of("private_key_jwt"));
        m.put("token_endpoint_auth_signing_alg_values_supported", List.of("RS384", "ES384"));
        m.put("scopes_supported", List.of("system/Binary.r", "system/List.rs"));
        m.put("authorization_details_types_supported", List.of(ArexFetcher.DETAILS_TYPE));
        return m;
    }

    private void token(HttpExchange ex) throws IOException {
        Map<String, String> form = parseForm(new String(ex.getRequestBody().readNBytes(64 * 1024), StandardCharsets.UTF_8));
        if (!"client_credentials".equals(form.get("grant_type"))) {
            oauthError(ex, 400, "unsupported_grant_type", "Only client_credentials is supported."); return;
        }
        String assertion = form.get("client_assertion");
        Client client = null;
        if (ASSERTION_TYPE.equals(form.get("client_assertion_type")) && assertion != null && !assertion.isBlank()) {
            client = verifyAssertion(assertion);
        }
        if (client == null) { oauthError(ex, 401, "invalid_client", "Client authentication failed."); return; }

        List<String> scopes = new ArrayList<>();
        String requested = form.get("scope");
        if (requested == null || requested.isBlank()) {
            scopes.addAll(List.of("system/Binary.r", "system/List.rs"));
        } else {
            for (String s : requested.trim().split("\\s+")) {
                if (!SCOPES.contains(s)) { oauthError(ex, 400, "invalid_scope", "Unsupported scope: " + s); return; }
                scopes.add(s);
            }
        }
        String manifestId = singleManifest(form.get("authorization_details"));
        if (manifestId == null) {
            oauthError(ex, 400, "invalid_request",
                "authorization_details must be a JSON array with one {\"type\":\"arex-manifest\",\"manifest\":\"<manifest id>\"} object.");
            return;
        }
        if (!entitled(client.clientId(), manifestId)) {
            oauthError(ex, 400, "invalid_grant", "The requested manifest is not available to this client."); return;
        }
        byte[] raw = new byte[32];
        random.nextBytes(raw);
        String tok = Base64.getUrlEncoder().withoutPadding().encodeToString(raw);
        Instant now = clock.instant();
        tokens.values().removeIf(t -> t.expires().isBefore(now));
        tokens.put(tok, new Token(client.clientId(), manifestId, now.plusSeconds(TOKEN_LIFETIME_SECONDS)));
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("access_token", tok);
        out.put("token_type", "bearer");
        out.put("expires_in", TOKEN_LIFETIME_SECONDS);
        out.put("scope", String.join(" ", scopes));
        out.put("authorization_details", List.of(Map.of("type", ArexFetcher.DETAILS_TYPE, "manifest", manifestId)));
        reply(ex, 200, "application/json", Json.write(out).getBytes(StandardCharsets.UTF_8),
            Map.of("Cache-Control", "no-store", "Pragma", "no-cache"));
    }

    private static String singleManifest(String raw) {
        if (raw == null || raw.isBlank()) return null;
        try {
            Object o = Json.MAPPER.readValue(raw, Object.class);
            if (o instanceof List<?> l && l.size() == 1 && l.get(0) instanceof Map<?, ?> d
                && ArexFetcher.DETAILS_TYPE.equals(d.get("type")) && d.get("manifest") instanceof String s && !s.isBlank()) {
                return s;
            }
        } catch (IOException ignored) { /* same error */ }
        return null;
    }

    /** The authenticated client, or null for ANY failure (caller answers one identical 401). */
    Client verifyAssertion(String assertion) {
        try {
            Jwt.Parsed jwt = Jwt.parse(assertion);
            String alg = String.valueOf(jwt.header().get("alg"));
            if (!alg.equals("RS384") && !alg.equals("ES384")) return null;
            Object iss = jwt.claims().get("iss");
            if (!(iss instanceof String is) || !is.equals(jwt.claims().get("sub"))) return null;
            Client c = clients.get(is);
            if (c == null) return null;
            Object kid = jwt.header().get("kid");
            if (kid != null && c.jwk().get("kid") != null && !kid.equals(c.jwk().get("kid"))) return null;
            if (!Jwt.verify(jwt, c.key())) return null;
            Object aud = jwt.claims().get("aud");
            boolean audOk = aud instanceof String a ? a.equals(tokenEndpoint())
                : aud instanceof List<?> l && l.contains(tokenEndpoint());
            if (!audOk) return null;
            if (!(jwt.claims().get("exp") instanceof Number en)) return null;
            Instant exp = Instant.ofEpochSecond(en.longValue());
            Instant now = clock.instant();
            if (!exp.isAfter(now.minus(SKEW)) || exp.isAfter(now.plus(MAX_ASSERTION_LIFETIME).plus(SKEW))) return null;
            Object jti = jwt.claims().get("jti");
            if (!(jti instanceof String j) || j.isBlank()) return null;
            seenJti.values().removeIf(t -> t.isBefore(now));
            if (seenJti.putIfAbsent(c.clientId() + "|" + j, exp.plus(SKEW)) != null) return null;
            return c;
        } catch (Exception e) {
            return null;
        }
    }

    private boolean entitled(String clientId, String manifestId) {
        Manifest m = manifests.get(manifestId);
        return m != null && !m.retracted && m.receiver.equals(clientId) && clock.instant().isBefore(m.expires);
    }

    /** The token's own manifest only; anything else looks exactly like missing. */
    private Manifest entitledManifest(Token t, String manifestId) {
        if (!t.manifestId().equals(manifestId) || !entitled(t.clientId(), manifestId)) return null;
        return manifests.get(manifestId);
    }

    private Token bearer(HttpExchange ex) {
        String h = ex.getRequestHeaders().getFirst("Authorization");
        if (h == null || h.length() < 8 || !h.regionMatches(true, 0, "Bearer ", 0, 7)) return null;
        Token t = tokens.get(h.substring(7).trim());
        return t != null && clock.instant().isBefore(t.expires()) ? t : null;
    }

    private void manifest(HttpExchange ex, String id) throws IOException {
        Token t = bearer(ex);
        if (t == null) { unauthorized(ex); return; }
        Manifest m = entitledManifest(t, id);
        if (m == null) { notFound(ex); return; }
        reply(ex, 200, "application/fhir+json", Json.write(m.resource).getBytes(StandardCharsets.UTF_8), null);
    }

    private void binary(HttpExchange ex, String id) throws IOException {
        Token t = bearer(ex);
        if (t == null) { unauthorized(ex); return; }
        Manifest m = entitledManifest(t, t.manifestId());
        Stored s = objects.get(id);
        if (m == null || s == null || !s.manifestId().equals(m.id)) { notFound(ex); return; }
        if (!ArexFetcher.sha256(s.bytes()).equals(s.sha256())) {
            json(ex, 500, outcome("exception", "The stored content object failed its integrity check.")); return;
        }
        String accept = ex.getRequestHeaders().getFirst("Accept");
        if (accept != null && (accept.contains("fhir+json") || accept.contains("application/json"))) {
            Map<String, Object> b = new LinkedHashMap<>();
            b.put("resourceType", "Binary");
            b.put("id", id);
            b.put("contentType", s.contentType());
            b.put("data", Base64.getEncoder().encodeToString(s.bytes()));
            reply(ex, 200, "application/fhir+json", Json.write(b).getBytes(StandardCharsets.UTF_8), null);
            return;
        }
        byte[] data = s.bytes();
        String range = ex.getRequestHeaders().getFirst("Range");
        if (range == null) {
            reply(ex, 200, s.contentType(), data, Map.of("Accept-Ranges", "bytes"));
            return;
        }
        Matcher rm = RANGE.matcher(range.trim());
        if (!rm.matches() || (rm.group(1).isEmpty() && rm.group(2).isEmpty())) { unsatisfiable(ex, data.length); return; }
        long start, end;
        try {
            if (rm.group(1).isEmpty()) {
                start = Math.max(0, data.length - Long.parseLong(rm.group(2)));
                end = data.length - 1L;
            } else {
                start = Long.parseLong(rm.group(1));
                end = rm.group(2).isEmpty() ? data.length - 1L : Math.min(Long.parseLong(rm.group(2)), data.length - 1L);
            }
        } catch (NumberFormatException e) { unsatisfiable(ex, data.length); return; }
        if (start >= data.length || start > end) { unsatisfiable(ex, data.length); return; }
        reply(ex, 206, s.contentType(), java.util.Arrays.copyOfRange(data, (int) start, (int) end + 1),
            Map.of("Accept-Ranges", "bytes", "Content-Range", "bytes " + start + "-" + end + "/" + data.length));
    }

    // ------------------------------------------------------------------------- responses

    private void unsatisfiable(HttpExchange ex, int len) throws IOException {
        reply(ex, 416, "application/octet-stream", new byte[0], Map.of("Content-Range", "bytes */" + len));
    }

    private void notFound(HttpExchange ex) throws IOException { json(ex, 404, outcome("not-found", "Not found.")); }

    private void unauthorized(HttpExchange ex) throws IOException {
        reply(ex, 401, "application/fhir+json", Json.write(outcome("login", "A valid access token is required.")).getBytes(StandardCharsets.UTF_8),
            Map.of("WWW-Authenticate", "Bearer error=\"invalid_token\""));
    }

    private void oauthError(HttpExchange ex, int status, String error, String description) throws IOException {
        reply(ex, status, "application/json",
            Json.write(Map.of("error", error, "error_description", description)).getBytes(StandardCharsets.UTF_8),
            Map.of("Cache-Control", "no-store"));
    }

    private static Map<String, Object> outcome(String code, String text) {
        return Map.of("resourceType", "OperationOutcome",
            "issue", List.of(Map.of("severity", "error", "code", code, "details", Map.of("text", text))));
    }

    private void json(HttpExchange ex, int status, Object body) throws IOException {
        reply(ex, status, "application/json", Json.write(body).getBytes(StandardCharsets.UTF_8), null);
    }

    private void reply(HttpExchange ex, int status, String type, byte[] body, Map<String, String> headers) throws IOException {
        ex.getResponseHeaders().set("Content-Type", type);
        if (headers != null) headers.forEach((k, v) -> ex.getResponseHeaders().set(k, v));
        boolean head = ex.getRequestMethod().equals("HEAD");
        ex.sendResponseHeaders(status, head || body.length == 0 ? -1 : body.length);
        if (!head && body.length > 0) try (OutputStream os = ex.getResponseBody()) { os.write(body); }
    }

    private static Map<String, String> parseForm(String body) {
        Map<String, String> m = new LinkedHashMap<>();
        for (String pair : body.split("&")) {
            if (pair.isEmpty()) continue;
            int i = pair.indexOf('=');
            String k = URLDecoder.decode(i < 0 ? pair : pair.substring(0, i), StandardCharsets.UTF_8);
            String v = i < 0 ? "" : URLDecoder.decode(pair.substring(i + 1), StandardCharsets.UTF_8);
            m.putIfAbsent(k, v);
        }
        return m;
    }

    /** Test/operator helper: the set of manifest ids published. */
    public Set<String> manifestIds() { return new LinkedHashSet<>(manifests.keySet()); }
}
