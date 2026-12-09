package net.oralhealthalliance.ode;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.PublicKey;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.atomic.AtomicInteger;
import net.oralhealthalliance.ode.arex.Json;
import net.oralhealthalliance.ode.arex.Jwk;
import net.oralhealthalliance.ode.arex.Jwt;

/** A stand-in dental ARex server with knobs for the negative tests. Independent of ArexServer's routes. */
final class FakeArexServer {
    final HttpServer http;
    final int port;
    final String base;
    final Map<String, byte[]> objects = new LinkedHashMap<>();
    final Map<String, byte[]> served = new LinkedHashMap<>();   // what is actually sent (may be tampered)
    final Set<String> redirects = new HashSet<>();
    final AtomicInteger redirectTargetHits = new AtomicInteger();
    final AtomicInteger requests = new AtomicInteger();
    final AtomicInteger tokenRequests = new AtomicInteger();
    final Set<String> seenJti = new HashSet<>();
    volatile String manifestStatus = "current";
    volatile boolean discovery = true;
    volatile boolean wellKnownOnOrigin = false;
    volatile String detailsType = "arex-manifest";
    volatile boolean failFirstTokenInTransport = false;
    volatile String lastAuthDetails;
    PublicKey clientKey;
    String clientId = "bridge";
    String manifestId = "man-1";
    final Set<String> tokens = new HashSet<>();

    FakeArexServer() throws Exception {
        http = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        port = http.getAddress().getPort();
        base = "http://127.0.0.1:" + port + "/arex";
        http.createContext("/", this::handle);
        http.start();
    }

    String url(String id) { return base + "/Binary/" + id; }
    void stop() { http.stop(0); }

    String sha(String id) throws Exception {
        return java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(objects.get(id)));
    }

    private void handle(HttpExchange ex) {
        try {
            requests.incrementAndGet();
            String path = ex.getRequestURI().getPath();
            if (path.endsWith("/.well-known/smart-configuration")) {
                boolean onOrigin = path.equals("/.well-known/smart-configuration");
                if (!discovery || (onOrigin != wellKnownOnOrigin)) { send(ex, 404, "{}"); return; }
                send(ex, 200, Json.write(Map.of("token_endpoint", base + "/auth/token",
                    "scopes_supported", List.of("system/List.rs", "system/Binary.r"),
                    "authorization_details_types_supported", List.of(detailsType))));
            } else if (path.equals("/arex/auth/token")) {
                tokenRequests.incrementAndGet();
                if (failFirstTokenInTransport) { failFirstTokenInTransport = false; ex.close(); return; }
                token(ex);
            } else if (path.equals("/redirect-target")) {
                redirectTargetHits.incrementAndGet();
                send(ex, 200, "target");
            } else {
                String h = ex.getRequestHeaders().getFirst("Authorization");
                if (h == null || !h.startsWith("Bearer ") || !tokens.contains(h.substring(7))) { send(ex, 401, "{}"); return; }
                if (path.equals("/arex/List/" + manifestId)) {
                    List<Map<String, Object>> entry = new ArrayList<>();
                    for (String id : objects.keySet()) entry.add(Map.of("item", Map.of("reference", "DocumentReference/" + id)));
                    send(ex, 200, Json.write(Map.of("resourceType", "List", "id", manifestId, "status", manifestStatus, "entry", entry)));
                } else if (path.startsWith("/arex/Binary/")) {
                    String id = path.substring("/arex/Binary/".length());
                    if (redirects.contains(id)) {
                        ex.getResponseHeaders().set("Location", "http://127.0.0.1:" + port + "/redirect-target");
                        ex.sendResponseHeaders(302, -1);
                    } else if (served.containsKey(id)) {
                        send(ex, 200, served.get(id), "application/octet-stream");
                    } else if (objects.containsKey(id)) {
                        send(ex, 200, objects.get(id), "application/octet-stream");
                    } else send(ex, 404, "{}");
                } else send(ex, 404, "{}");
            }
        } catch (Exception e) {
            try { send(ex, 500, "{}"); } catch (Exception ignored) { }
        } finally { ex.close(); }
    }

    private void token(HttpExchange ex) throws Exception {
        Map<String, String> f = new HashMap<>();
        for (String p : new String(ex.getRequestBody().readAllBytes(), StandardCharsets.UTF_8).split("&")) {
            int i = p.indexOf('=');
            f.put(URLDecoder.decode(p.substring(0, i), StandardCharsets.UTF_8), URLDecoder.decode(p.substring(i + 1), StandardCharsets.UTF_8));
        }
        lastAuthDetails = f.get("authorization_details");
        boolean ok = false;
        try {
            Jwt.Parsed j = Jwt.parse(f.get("client_assertion"));
            Object jti = j.claims().get("jti");
            ok = clientKey != null && Jwt.verify(j, clientKey)
                && clientId.equals(j.claims().get("iss")) && clientId.equals(j.claims().get("sub"))
                && (base + "/auth/token").equals(j.claims().get("aud"))
                && ((Number) j.claims().get("exp")).longValue() <= Instant.now().getEpochSecond() + 125
                && seenJti.add(String.valueOf(jti));
        } catch (Exception ignored) { }
        if (!ok) { send(ex, 401, "{\"error\":\"invalid_client\"}"); return; }
        String tok = UUID.randomUUID().toString();
        tokens.add(tok);
        send(ex, 200, Json.write(Map.of("access_token", tok, "token_type", "bearer", "expires_in", 300)));
    }

    private void send(HttpExchange ex, int s, String body) throws Exception { send(ex, s, body.getBytes(StandardCharsets.UTF_8), "application/json"); }
    private void send(HttpExchange ex, int s, byte[] body, String type) throws Exception {
        ex.getResponseHeaders().set("Content-Type", type);
        ex.sendResponseHeaders(s, body.length == 0 ? -1 : body.length);
        if (body.length > 0) ex.getResponseBody().write(body);
    }
}
