package net.oralhealthalliance.ode;

import static org.junit.jupiter.api.Assertions.*;

import java.security.KeyPair;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import net.oralhealthalliance.ode.arex.ArexFetcher;
import net.oralhealthalliance.ode.ports.ContentEntry;
import net.oralhealthalliance.ode.ports.PullResult;
import net.oralhealthalliance.ode.ports.PulledObject;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

class ArexFetcherTest {
    FakeArexServer srv;
    KeyPair kp;
    byte[] img1 = TestKeys.jpeg(600, 1), img2 = TestKeys.jpeg(700, 2);

    @BeforeEach void up() throws Exception {
        srv = new FakeArexServer();
        kp = TestKeys.rsa();
        srv.clientKey = kp.getPublic();
        srv.objects.put("e1", img1);
        srv.objects.put("e2", img2);
    }
    @AfterEach void down() { srv.stop(); }

    ArexFetcher fetcher(KeyPair k, boolean insecure) {
        return new ArexFetcher("bridge", k.getPrivate(), "k1", insecure, Duration.ofSeconds(5));
    }
    List<ContentEntry> entries() throws Exception {
        return List.of(new ContentEntry("e1", srv.url("e1"), "image/jpeg", (long) img1.length, srv.sha("e1")),
                       new ContentEntry("e2", srv.url("e2"), "image/jpeg", (long) img2.length, srv.sha("e2")));
    }
    PulledObject obj(PullResult r, String id) { return r.objects().stream().filter(o -> o.entryId().equals(id)).findFirst().orElseThrow(); }

    @Test void pullsAndVerifiesWithRs384() throws Exception {
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, entries());
        assertEquals("complete", r.state());
        assertEquals("saved", obj(r, "e1").status());
        assertArrayEquals(img1, obj(r, "e1").bytes());
        assertEquals("image/jpeg", obj(r, "e2").contentType());
        assertEquals(1, srv.tokenRequests.get(), "one token per manifest");
        assertTrue(srv.lastAuthDetails.contains("\"arex-manifest\"") && srv.lastAuthDetails.contains("man-1"));
        assertTrue(r.hasFinding("SIGNATURE_NOT_VERIFIED"));
    }

    @Test void pullsWithEs384() throws Exception {
        KeyPair ec = TestKeys.ec();
        srv.clientKey = ec.getPublic();
        PullResult r = fetcher(ec, true).pull("man-1", srv.base, entries());
        assertEquals("complete", r.state());
        assertEquals("saved", obj(r, "e1").status());
    }

    @Test void discoveryFallsBackToOrigin() throws Exception {
        srv.wellKnownOnOrigin = true;
        assertEquals("complete", fetcher(kp, true).pull("man-1", srv.base, entries()).state());
    }

    @Test void noDiscoveryStops() throws Exception {
        srv.discovery = false;
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, entries());
        assertEquals("stopped", r.state());
        assertEquals("TOKEN_ENDPOINT_NOT_DISCOVERED", r.stoppedBecause());
        assertTrue(r.objects().stream().allMatch(o -> o.bytes() == null));
    }

    @Test void unknownKeyIsTokenRefusedAndNothingPulled() throws Exception {
        PullResult r = fetcher(TestKeys.rsa(), true).pull("man-1", srv.base, entries());
        assertEquals("stopped", r.state());
        assertEquals("TOKEN_REFUSED", r.stoppedBecause());
        assertTrue(r.objects().stream().allMatch(o -> o.bytes() == null && o.status().equals("not-pulled")));
    }

    @Test void notCurrentManifestStops() throws Exception {
        srv.manifestStatus = "entered-in-error";
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, entries());
        assertEquals("MANIFEST_NOT_CURRENT", r.stoppedBecause());
        assertTrue(r.objects().stream().allMatch(o -> o.bytes() == null));
    }

    @Test void expiredPerPayloadStops() throws Exception {
        Map<String, Object> emb = Map.of("resourceType", "List", "status", "current", "extension", List.of(
            Map.of("url", "http://x/arex-expires", "valueInstant", "2020-01-01T00:00:00Z")));
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, entries(), emb);
        assertEquals("MANIFEST_EXPIRED_PER_PAYLOAD", r.stoppedBecause());
        assertEquals(0, srv.tokenRequests.get());
    }

    @Test void digestMismatchIsNotReturned() throws Exception {
        byte[] evil = img1.clone();
        evil[10] ^= 0x55;
        srv.served.put("e1", evil);
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, entries());
        PulledObject o = obj(r, "e1");
        assertEquals("digest-mismatch", o.status());
        assertNull(o.bytes());
        assertTrue(r.hasFinding("DIGEST_MISMATCH"));
        assertEquals("saved", obj(r, "e2").status());
    }

    @Test void sizeMismatchIsNotReturned() throws Exception {
        srv.served.put("e2", java.util.Arrays.copyOf(img2, 650));
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, entries());
        assertEquals("size-mismatch", obj(r, "e2").status());
        assertNull(obj(r, "e2").bytes());
        assertTrue(r.hasFinding("SIZE_MISMATCH"));
    }

    @Test void privateAddressRefusedWithoutInsecureFlag() throws Exception {
        PullResult r = fetcher(kp, false).pull("man-1", srv.base, entries());
        assertEquals("stopped", r.state());
        assertEquals("UNSAFE_URL_REFUSED", r.stoppedBecause());
        assertEquals(0, srv.requests.get(), "no request may reach a loopback target");
    }

    @Test void redirectIsNotFollowed() throws Exception {
        srv.redirects.add("e1");
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, entries());
        assertEquals("http-302", obj(r, "e1").status());
        assertNull(obj(r, "e1").bytes());
        assertEquals(0, srv.redirectTargetHits.get());
        assertTrue(r.hasFinding("UNSAFE_URL_REFUSED"));
    }

    @Test void entryOffTheBaseOriginIsRefused() throws Exception {
        List<ContentEntry> es = List.of(new ContentEntry("e1", "http://127.0.0.1:" + (srv.port + 1) + "/arex/Binary/e1", "image/jpeg", (long) img1.length, srv.sha("e1")));
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, es);
        assertEquals("refused", obj(r, "e1").status());
        assertTrue(r.hasFinding("UNSAFE_URL_REFUSED"));
    }

    @Test void entryNotListedByManifestIsNotPulled() throws Exception {
        srv.objects.put("stray", TestKeys.jpeg(100, 9));
        srv.objects.remove("stray"); // served by the object route but not listed
        srv.served.put("stray", TestKeys.jpeg(100, 9));
        List<ContentEntry> es = new ArrayList<>(entries());
        es.add(new ContentEntry("stray", srv.url("stray"), "image/jpeg", 100L, "00"));
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, es);
        assertEquals("not-pulled", obj(r, "stray").status());
        assertTrue(r.hasFinding("ENTRY_NOT_IN_A_MANIFEST"));
    }

    @Test void declaredTypeIsNotTrusted() throws Exception {
        List<ContentEntry> es = List.of(new ContentEntry("e1", srv.url("e1"), "application/pdf", (long) img1.length, srv.sha("e1")));
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, es);
        assertEquals("image/jpeg", obj(r, "e1").contentType());
        assertTrue(r.hasFinding("CONTENT_TYPE_MISMATCH"));
    }

    @Test void unrecognisedKindIsAFindingNotARefusal() throws Exception {
        byte[] blob = {0, 1, 2, 3, (byte) 200, (byte) 201};
        srv.objects.put("e3", blob);
        List<ContentEntry> es = List.of(new ContentEntry("e3", srv.url("e3"), "application/octet-stream", 6L, srv.sha("e3")));
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, es);
        assertEquals("saved", obj(r, "e3").status());
        assertTrue(r.hasFinding("ATTACHMENT_KIND_NOT_RECOGNISED"));
    }

    @Test void objectCountAndSizeLimits() throws Exception {
        List<ContentEntry> es = new ArrayList<>();
        for (int i = 0; i < 21; i++) {
            srv.objects.put("o" + i, TestKeys.jpeg(50, i));
            es.add(new ContentEntry("o" + i, srv.url("o" + i), "image/jpeg", 50L, srv.sha("o" + i)));
        }
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, es);
        assertEquals(20, r.objects().stream().filter(o -> o.status().equals("saved")).count());
        assertEquals("not-pulled", obj(r, "o20").status());
        assertTrue(r.hasFinding("OBJECT_LIMIT"));

        PullResult big = fetcher(kp, true).pull("man-1", srv.base,
            List.of(new ContentEntry("e1", srv.url("e1"), "image/jpeg", 10L * 1024 * 1024 + 1, srv.sha("e1"))));
        assertEquals("refused", obj(big, "e1").status());
        assertTrue(big.hasFinding("OBJECT_TOO_LARGE"));
    }

    @Test void incompleteEntryIsAFinding() throws Exception {
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, List.of(new ContentEntry("e1", srv.url("e1"), "image/jpeg", null, null)));
        assertTrue(r.hasFinding("ENTRY_INCOMPLETE"));
    }

    @Test void transportErrorOnTokenIsRetriedOnceWithNewAssertion() throws Exception {
        srv.failFirstTokenInTransport = true;
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, entries());
        assertEquals("complete", r.state());
        assertTrue(r.hasFinding("TOKEN_REQUEST_RETRIED"));
        assertEquals(2, srv.tokenRequests.get());
    }

    @Test void advertisedDetailsTypeIsUsedAndReported() throws Exception {
        srv.detailsType = "other-type";
        PullResult r = fetcher(kp, true).pull("man-1", srv.base, entries());
        assertTrue(r.hasFinding("AUTHORIZATION_DETAILS_TYPE_ADJUSTED"));
        assertTrue(srv.lastAuthDetails.contains("other-type"));
    }

    @Test void unreachableHostIsHostNotFound() throws Exception {
        PullResult r = fetcher(kp, true).pull("man-1", "http://no-such-host.invalid/arex", entries());
        assertEquals("HOST_NOT_FOUND", r.stoppedBecause());
    }

    @Test void fetcherToStringHidesKey() {
        String s = fetcher(kp, true).toString();
        assertFalse(s.contains(java.util.Base64.getEncoder().encodeToString(kp.getPrivate().getEncoded()).substring(0, 20)));
    }
}
