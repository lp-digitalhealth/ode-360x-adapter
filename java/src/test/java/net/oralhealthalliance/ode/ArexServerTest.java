package net.oralhealthalliance.ode;

import static org.junit.jupiter.api.Assertions.*;

import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.*;
import net.oralhealthalliance.ode.arex.*;
import net.oralhealthalliance.ode.ports.*;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

class ArexServerTest {
    static final class MutableClock extends Clock {
        volatile Instant now = Instant.now();
        public java.time.ZoneId getZone() { return ZoneOffset.UTC; }
        public Clock withZone(java.time.ZoneId z) { return this; }
        public Instant instant() { return now; }
    }

    MutableClock clock = new MutableClock();
    ArexServer server;
    KeyPair client = TestKeys.rsa();
    HttpClient http = HttpClient.newBuilder().followRedirects(HttpClient.Redirect.NEVER).build();
    byte[] img1 = TestKeys.jpeg(900, 3), img2 = TestKeys.jpeg(400, 4);

    @BeforeEach void up() throws Exception {
        server = new ArexServer(null, null, 30, clock);
        server.start("127.0.0.1", 0);
        server.registerClient("ohia-test-server", "Organization/org-x", Jwk.fromPublicKey(client.getPublic(), "k1"));
    }
    @AfterEach void down() { server.stop(); }

    PublishedManifest publish(String receiver) {
        return server.publish("REF-1", "Organization/org-x", receiver,
            List.of(new PublishObject(img1, "image/jpeg", "photo 1"), new PublishObject(img2, "image/jpeg", "photo 2")));
    }

    Map<String, Object> claims(String aud, long expOffset, String jti, String iss, String sub) {
        Map<String, Object> c = new LinkedHashMap<>();
        c.put("iss", iss); c.put("sub", sub); c.put("aud", aud);
        c.put("exp", clock.instant().getEpochSecond() + expOffset);
        c.put("jti", jti);
        return c;
    }
    String goodClaimsJwt(KeyPair k) {
        return Jwt.sign(k.getPrivate(), "k1", claims(server.tokenEndpoint(), 120, UUID.randomUUID().toString(), "ohia-test-server", "ohia-test-server"));
    }

    record R(int status, String body, byte[] bytes, HttpHeadersView h) {}
    record HttpHeadersView(java.net.http.HttpHeaders h) { String first(String n) { return h.firstValue(n).orElse(null); } }

    R call(String method, String url, String form, String bearer, String... headers) throws Exception {
        HttpRequest.Builder b = HttpRequest.newBuilder(URI.create(url));
        if (bearer != null) b.header("Authorization", "Bearer " + bearer);
        for (int i = 0; i < headers.length; i += 2) b.header(headers[i], headers[i + 1]);
        if (form != null) b.header("Content-Type", "application/x-www-form-urlencoded");
        b.method(method, form == null ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString(form));
        HttpResponse<byte[]> r = http.send(b.build(), HttpResponse.BodyHandlers.ofByteArray());
        return new R(r.statusCode(), new String(r.body(), StandardCharsets.UTF_8), r.body(), new HttpHeadersView(r.headers()));
    }
    static String enc(String s) { return URLEncoder.encode(s, StandardCharsets.UTF_8); }

    R tokenCall(String assertion, String manifestId) throws Exception {
        return tokenRaw(assertion, "[{\"type\":\"arex-manifest\",\"manifest\":\"" + manifestId + "\"}]");
    }
    R tokenRaw(String assertion, String details) throws Exception {
        String form = "grant_type=client_credentials&client_assertion_type=" + enc("urn:ietf:params:oauth:client-assertion-type:jwt-bearer")
            + "&client_assertion=" + enc(assertion) + "&scope=" + enc("system/List.rs system/Binary.r")
            + (details == null ? "" : "&authorization_details=" + enc(details));
        return call("POST", server.tokenEndpoint(), form, null);
    }
    String token(String manifestId) throws Exception {
        R r = tokenCall(goodClaimsJwt(client), manifestId);
        assertEquals(200, r.status(), r.body());
        return (String) Json.readMap(r.bytes()).get("access_token");
    }
    List<ContentEntry> entries(PublishedManifest pm) {
        List<ContentEntry> out = new ArrayList<>();
        for (Map<String, Object> dr : pm.contentEntries()) {
            @SuppressWarnings("unchecked") Map<String, Object> att = (Map<String, Object>) ((List<Map<String, Object>>) dr.get("content")).get(0).get("attachment");
            @SuppressWarnings("unchecked") List<Map<String, Object>> dx = (List<Map<String, Object>>) ((Map<String, Object>) ((List<?>) att.get("extension")).get(0)).get("extension");
            String sha = (String) dx.get(1).get("valueString");
            out.add(new ContentEntry((String) dr.get("id"), (String) att.get("url"), (String) att.get("contentType"), ((Number) att.get("size")).longValue(), sha));
        }
        return out;
    }

    // ------------------------------------------------------------------ round trip

    @Test void fetcherPullsFromPublisher_rs384() throws Exception {
        PublishedManifest pm = publish("ohia-test-server");
        ArexFetcher f = new ArexFetcher("ohia-test-server", client.getPrivate(), "k1", true, Duration.ofSeconds(5));
        PullResult r = f.pull(pm.manifestId(), server.issuer(), entries(pm), pm.manifest());
        assertEquals("complete", r.state(), r.findings().toString());
        assertEquals(2, r.objects().stream().filter(o -> o.status().equals("saved")).count());
        assertArrayEquals(img1, r.objects().get(0).bytes());
        assertArrayEquals(img2, r.objects().get(1).bytes());
        assertFalse(r.hasFinding("PUBLISHED_MANIFEST_DIFFERS"));
        assertFalse(r.hasFinding("PUBLISHED_MANIFEST_UNAVAILABLE"));
    }

    @Test void fetcherPullsFromPublisher_es384() throws Exception {
        KeyPair ec = TestKeys.ec();
        server.registerClient("ec-client", "Organization/org-x", Jwk.fromPublicKey(ec.getPublic(), "e1"));
        PublishedManifest pm = publish("ec-client");
        ArexFetcher f = new ArexFetcher("ec-client", ec.getPrivate(), "e1", true, Duration.ofSeconds(5));
        PullResult r = f.pull(pm.manifestId(), server.issuer(), entries(pm));
        assertEquals("complete", r.state());
        assertEquals(2, r.objects().stream().filter(o -> o.bytes() != null).count());
    }

    @Test void retractedManifestStopsTheFetcher() throws Exception {
        PublishedManifest pm = publish("ohia-test-server");
        server.retract(pm.manifestId());
        ArexFetcher f = new ArexFetcher("ohia-test-server", client.getPrivate(), "k1", true, Duration.ofSeconds(5));
        PullResult r = f.pull(pm.manifestId(), server.issuer(), entries(pm));
        assertEquals("stopped", r.state());
        assertEquals("TOKEN_REFUSED", r.stoppedBecause());
        assertTrue(r.objects().stream().allMatch(o -> o.bytes() == null));
    }

    @Test void publishedShapeMatchesTheContract() {
        PublishedManifest pm = publish("ohia-test-server");
        Map<String, Object> m = pm.manifest();
        assertEquals("List", m.get("resourceType"));
        assertEquals("current", m.get("status"));
        String json = Json.write(m);
        assertTrue(json.contains("arex-manifest") && json.contains("arex-expires") && json.contains("urn:ohia:referral-id")
            && json.contains("Organization/org-x"));
        assertTrue(json.contains(clock.instant().plus(Duration.ofDays(30)).toString().substring(0, 10)));
        assertEquals(2, pm.contentEntries().size());
        String dr = Json.write(pm.contentEntries().get(0));
        assertTrue(dr.contains("arex-content-entry") && dr.contains("arex-digest") && dr.contains("sha-256")
            && dr.contains(server.issuer() + "/Binary/"));
    }

    // ------------------------------------------------------------------ assertion verification

    @Test void everyAssertionFailureIsTheSameInvalidClient() throws Exception {
        PublishedManifest pm = publish("ohia-test-server");
        String id = pm.manifestId();
        String ok = goodClaimsJwt(client);
        Map<String, Object> good = claims(server.tokenEndpoint(), 120, "j-x", "ohia-test-server", "ohia-test-server");

        List<String> bad = new ArrayList<>();
        bad.add(Jwt.sign(client.getPrivate(), "k1", claims(server.tokenEndpoint() + "/", 120, "a1", "ohia-test-server", "ohia-test-server"))); // wrong audience
        bad.add(Jwt.sign(client.getPrivate(), "k1", claims("https://elsewhere.example/arex/auth/token", 120, "a2", "ohia-test-server", "ohia-test-server")));
        bad.add(Jwt.sign(client.getPrivate(), "k1", claims(server.tokenEndpoint(), 20 * 60, "a3", "ohia-test-server", "ohia-test-server"))); // exp too far
        bad.add(Jwt.sign(client.getPrivate(), "k1", claims(server.tokenEndpoint(), -600, "a4", "ohia-test-server", "ohia-test-server")));  // expired
        bad.add(Jwt.sign(client.getPrivate(), "k1", claims(server.tokenEndpoint(), 120, "a5", "ohia-test-server", "someone-else")));      // iss != sub
        bad.add(Jwt.sign(client.getPrivate(), "k1", claims(server.tokenEndpoint(), 120, "a6", "unregistered", "unregistered")));          // unknown client
        bad.add(Jwt.sign(TestKeys.rsa().getPrivate(), "k1", claims(server.tokenEndpoint(), 120, "a7", "ohia-test-server", "ohia-test-server"))); // wrong key
        Map<String, Object> noJti = new LinkedHashMap<>(good); noJti.remove("jti");
        bad.add(Jwt.sign(client.getPrivate(), "k1", noJti));
        String[] p = ok.split("\\.");
        String noneHeader = Base64.getUrlEncoder().withoutPadding().encodeToString("{\"alg\":\"none\"}".getBytes());
        bad.add(noneHeader + "." + p[1] + ".");
        String hs256 = Base64.getUrlEncoder().withoutPadding().encodeToString("{\"alg\":\"HS256\",\"kid\":\"k1\"}".getBytes());
        bad.add(hs256 + "." + p[1] + "." + p[2]);
        bad.add("not-a-jwt");
        // tampered payload with a valid-looking signature
        bad.add(p[0] + "." + Base64.getUrlEncoder().withoutPadding().encodeToString(Json.write(claims(server.tokenEndpoint(), 120, "a8", "ohia-test-server", "ohia-test-server")).getBytes()) + "." + p[2]);

        String firstBody = null;
        for (String a : bad) {
            R r = tokenCall(a, id);
            assertEquals(401, r.status(), a);
            assertTrue(r.body().contains("invalid_client"));
            if (firstBody == null) firstBody = r.body();
            assertEquals(firstBody, r.body(), "failure responses must be identical");
        }
        // replay: first use succeeds, second is the same 401
        assertEquals(200, tokenCall(ok, id).status());
        R replay = tokenCall(ok, id);
        assertEquals(401, replay.status());
        assertEquals(firstBody, replay.body());
    }

    @Test void rsa1024ClientKeyIsRejected() throws Exception {
        KeyPair weak = TestKeys.rsa1024();
        server.registerClient("weak", "Organization/org-x", Jwk.fromPublicKey(weak.getPublic(), "w"));
        PublishedManifest pm = publish("weak");
        String a = Jwt.sign(weak.getPrivate(), "w", claims(server.tokenEndpoint(), 120, "w1", "weak", "weak"));
        assertEquals(401, tokenCall(a, pm.manifestId()).status());
    }

    @Test void authorizationDetailsMustBeExactlyOneArexManifest() throws Exception {
        PublishedManifest pm = publish("ohia-test-server");
        String m = pm.manifestId();
        assertEquals(400, tokenRaw(goodClaimsJwt(client), null).status());
        assertEquals(400, tokenRaw(goodClaimsJwt(client), "[{\"type\":\"arex-manifest\",\"manifest\":\"" + m + "\"},{\"type\":\"arex-manifest\",\"manifest\":\"" + m + "\"}]").status());
        assertEquals(400, tokenRaw(goodClaimsJwt(client), "[{\"type\":\"other\",\"manifest\":\"" + m + "\"}]").status());
        assertEquals(400, tokenRaw(goodClaimsJwt(client), "{\"type\":\"arex-manifest\",\"manifest\":\"" + m + "\"}").status());
        R unknown = tokenCall(goodClaimsJwt(client), "no-such-manifest");
        assertEquals(400, unknown.status());
        assertTrue(unknown.body().contains("invalid_grant"));
    }

    @Test void otherClientsCannotGetATokenForTheManifest() throws Exception {
        KeyPair other = TestKeys.rsa();
        server.registerClient("other", "Organization/org-y", Jwk.fromPublicKey(other.getPublic(), "o"));
        PublishedManifest pm = publish("ohia-test-server");
        String a = Jwt.sign(other.getPrivate(), "o", claims(server.tokenEndpoint(), 120, "o1", "other", "other"));
        R r = tokenCall(a, pm.manifestId());
        assertEquals(400, r.status());
        assertTrue(r.body().contains("invalid_grant"));
    }

    // ------------------------------------------------------------------ entitlement: 404, never 403

    @Test void tokenOpensOnlyItsOwnManifestAndContent() throws Exception {
        PublishedManifest a = publish("ohia-test-server");
        PublishedManifest b = publish("ohia-test-server");
        String ta = token(a.manifestId());
        String idA = (String) a.contentEntries().get(0).get("id");
        String idB = (String) b.contentEntries().get(0).get("id");
        assertEquals(200, call("GET", server.issuer() + "/List/" + a.manifestId(), null, ta).status());
        assertEquals(404, call("GET", server.issuer() + "/List/" + b.manifestId(), null, ta).status());
        assertEquals(404, call("GET", server.issuer() + "/List/does-not-exist", null, ta).status());
        assertEquals(200, call("GET", server.issuer() + "/Binary/" + idA, null, ta).status());
        assertEquals(404, call("GET", server.issuer() + "/Binary/" + idB, null, ta).status());
    }

    @Test void noOrBadTokenIs401() throws Exception {
        PublishedManifest a = publish("ohia-test-server");
        assertEquals(401, call("GET", server.issuer() + "/List/" + a.manifestId(), null, null).status());
        assertEquals(401, call("GET", server.issuer() + "/List/" + a.manifestId(), null, "garbage").status());
    }

    @Test void retractionEndsRetrievalAtOnce() throws Exception {
        PublishedManifest a = publish("ohia-test-server");
        String t = token(a.manifestId());
        String eid = (String) a.contentEntries().get(0).get("id");
        assertEquals(200, call("GET", server.issuer() + "/Binary/" + eid, null, t).status());
        server.retract(a.manifestId());
        assertEquals(404, call("GET", server.issuer() + "/Binary/" + eid, null, t).status());
        assertEquals(404, call("GET", server.issuer() + "/List/" + a.manifestId(), null, t).status());
        assertEquals(400, tokenCall(goodClaimsJwt(client), a.manifestId()).status());
    }

    @Test void expiryEndsRetrievalWhateverTheTokenSays() throws Exception {
        PublishedManifest a = publish("ohia-test-server");
        String t = token(a.manifestId());
        clock.now = clock.now.plus(Duration.ofDays(31));
        assertEquals(401, call("GET", server.issuer() + "/List/" + a.manifestId(), null, t).status()); // token itself also lapsed
        // a fresh token cannot be issued either
        assertEquals(400, tokenCall(Jwt.sign(client.getPrivate(), "k1", claims(server.tokenEndpoint(), 120, "late", "ohia-test-server", "ohia-test-server")), a.manifestId()).status());
    }

    @Test void tokenLivesThreeHundredSeconds() throws Exception {
        PublishedManifest a = publish("ohia-test-server");
        R r = tokenCall(goodClaimsJwt(client), a.manifestId());
        assertEquals(300, ((Number) Json.readMap(r.bytes()).get("expires_in")).intValue());
        String t = (String) Json.readMap(r.bytes()).get("access_token");
        clock.now = clock.now.plusSeconds(299);
        assertEquals(200, call("GET", server.issuer() + "/List/" + a.manifestId(), null, t).status());
        clock.now = clock.now.plusSeconds(2);
        assertEquals(401, call("GET", server.issuer() + "/List/" + a.manifestId(), null, t).status());
    }

    // ------------------------------------------------------------------ Binary: Range, fhir+json

    @Test void rangeIsSupported() throws Exception {
        PublishedManifest a = publish("ohia-test-server");
        String t = token(a.manifestId());
        String url = server.issuer() + "/Binary/" + a.contentEntries().get(0).get("id");
        R part = call("GET", url, null, t, "Range", "bytes=0-9");
        assertEquals(206, part.status());
        assertEquals("bytes 0-9/900", part.h().first("Content-Range"));
        assertArrayEquals(Arrays.copyOfRange(img1, 0, 10), part.bytes());
        R suffix = call("GET", url, null, t, "Range", "bytes=-5");
        assertArrayEquals(Arrays.copyOfRange(img1, 895, 900), suffix.bytes());
        assertEquals(416, call("GET", url, null, t, "Range", "bytes=5000-").status());
        R full = call("GET", url, null, t);
        assertEquals("image/jpeg", full.h().first("Content-Type"));
        assertArrayEquals(img1, full.bytes());
        R fhir = call("GET", url, null, t, "Accept", "application/fhir+json");
        assertTrue(fhir.body().contains("\"resourceType\":\"Binary\""));
    }

    // ------------------------------------------------------------------ open routes

    @Test void discoveryAndJwksAreOpenAndJwksHasNoPrivateParts() throws Exception {
        R d = call("GET", server.issuer() + "/.well-known/smart-configuration", null, null);
        assertEquals(200, d.status());
        Map<String, Object> m = Json.readMap(d.bytes());
        assertEquals(server.tokenEndpoint(), m.get("token_endpoint"));
        assertEquals(List.of("RS384", "ES384"), m.get("token_endpoint_auth_signing_alg_values_supported"));
        assertEquals(List.of("arex-manifest"), m.get("authorization_details_types_supported"));
        R j = call("GET", server.issuer() + "/jwks.json", null, null);
        assertEquals(200, j.status());
        assertTrue(j.h().first("Content-Type").startsWith("application/jwk-set+json"));
        for (String priv : List.of("\"d\"", "\"p\"", "\"q\"", "\"dp\"", "\"dq\"", "\"qi\"")) assertFalse(j.body().contains(priv));
        assertTrue(j.body().contains("\"kty\":\"RSA\""));
    }
}
