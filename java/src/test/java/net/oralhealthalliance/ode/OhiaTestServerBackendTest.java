package net.oralhealthalliance.ode;

import static org.junit.jupiter.api.Assertions.*;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.ByteArrayOutputStream;
import java.io.PrintStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.logging.Handler;
import java.util.logging.LogRecord;
import java.util.logging.Logger;
import net.oralhealthalliance.ode.plugins.*;
import net.oralhealthalliance.ode.plugins.OhiaTestServerBackend.Delivery;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

class OhiaTestServerBackendTest {
    static final String TOKEN = "<your-token>-s3cr3t-value";

    record Seen(String method, String path, String query, Map<String, String> headers, String body) {}

    HttpServer srv;
    String root;
    final List<Seen> seen = new CopyOnWriteArrayList<>();
    volatile int nextStatus = 200;
    volatile String nextBody = "{\"resourceType\":\"Bundle\",\"type\":\"transaction-response\",\"entry\":[]}";
    volatile Map<String, String> nextHeaders = Map.of();

    @BeforeEach void up() throws Exception {
        srv = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        srv.createContext("/", this::handle);
        srv.start();
        root = "http://127.0.0.1:" + srv.getAddress().getPort();
    }
    @AfterEach void down() { srv.stop(0); }

    void handle(HttpExchange ex) {
        try {
            Map<String, String> h = new HashMap<>();
            ex.getRequestHeaders().forEach((k, v) -> h.put(k.toLowerCase(), v.get(0)));
            seen.add(new Seen(ex.getRequestMethod(), ex.getRequestURI().getPath(), ex.getRequestURI().getRawQuery(), h,
                new String(ex.getRequestBody().readAllBytes(), StandardCharsets.UTF_8)));
            byte[] b = nextBody.getBytes(StandardCharsets.UTF_8);
            ex.getResponseHeaders().set("Content-Type", "application/fhir+json");
            nextHeaders.forEach((k, v) -> ex.getResponseHeaders().add(k, v));
            ex.sendResponseHeaders(nextStatus, b.length);
            ex.getResponseBody().write(b);
        } catch (Exception e) { /* ignore */ } finally { ex.close(); }
    }

    OhiaTestServerBackend backend(Delivery d) {
        return new OhiaTestServerBackend(root, TOKEN, d, "uc04a", false, Duration.ofSeconds(5));
    }
    Map<String, Object> bundle() {
        return Map.of("resourceType", "Bundle", "type", "transaction", "entry", List.of(Map.of("resource",
            Map.of("resourceType", "Task", "identifier", List.of(Map.of("system", "urn:ohia:referral-id", "value", "REF-7"))))));
    }

    @Test void deliveryModesRouteAndCarryTheBearerToken() {
        nextHeaders = Map.of("X-Receipt-Id", "rcpt-1");
        backend(Delivery.RECEIVE).submitReferralBundle(bundle());
        backend(Delivery.HIE).submitReferralBundle(bundle());
        backend(Delivery.STORE).submitReferralBundle(bundle());
        assertEquals(List.of("/ode/receive/uc04a", "/hie/connie/fhir", "/fhir"), seen.stream().map(Seen::path).toList());
        for (Seen s : seen) {
            assertEquals("POST", s.method());
            assertEquals("Bearer " + TOKEN, s.headers().get("authorization"));
            assertEquals("application/fhir+json", s.headers().get("content-type"));
        }
    }

    @Test void capturesReceiptIdFromHeaderAndFromLink() {
        OhiaTestServerBackend b = backend(Delivery.RECEIVE);
        nextHeaders = Map.of("X-Receipt-Id", "rcpt-42");
        b.submitReferralBundle(bundle());
        assertEquals("rcpt-42", b.lastReceiptId());
        assertEquals("rcpt-42", b.receiptIdFor("REF-7"));
        nextHeaders = Map.of("Link", "<https://server.example/ode/receipts/rcpt-43>; rel=\"receipt\"");
        b.submitReferralBundle(bundle());
        assertEquals("rcpt-43", b.lastReceiptId());
        // store and hie deliveries produce no receipt
        OhiaTestServerBackend s = backend(Delivery.STORE);
        nextHeaders = Map.of("X-Receipt-Id", "ignored");
        s.submitReferralBundle(bundle());
        assertNull(s.lastReceiptId());
    }

    @Test void readsTheReceipt() {
        nextBody = "{\"state\":\"complete\",\"findings\":[{\"code\":\"X\"}],\"objects\":[]}";
        Map<String, Object> r = backend(Delivery.RECEIVE).readReceipt("rcpt-1", true);
        assertEquals("complete", r.get("state"));
        assertEquals("/ode/receipts/rcpt-1", seen.get(0).path());
        assertEquals("wait=true", seen.get(0).query());
        assertEquals("Bearer " + TOKEN, seen.get(0).headers().get("authorization"));
    }

    @Test void patchGetAndFindUseFhirRootWithToken() {
        nextBody = "{\"resourceType\":\"Task\",\"id\":\"t1\",\"status\":\"accepted\"}";
        OhiaTestServerBackend b = backend(Delivery.RECEIVE);
        b.updateTaskStatus("t1", "accepted", "because");
        b.updateRequestStatus("sr1", "completed", null);
        b.getTask("t1");
        nextBody = "{\"resourceType\":\"Bundle\",\"entry\":[{\"resource\":{\"resourceType\":\"Task\",\"id\":\"t1\"}}]}";
        List<Map<String, Object>> found = b.findByReferral("REF-7");
        assertEquals(2, found.size());

        assertEquals("PATCH", seen.get(0).method());
        assertEquals("/fhir/Task/t1", seen.get(0).path());
        assertEquals("application/json-patch+json", seen.get(0).headers().get("content-type"));
        assertTrue(seen.get(0).body().contains("\"/status\"") && seen.get(0).body().contains("accepted"));
        assertEquals("/fhir/ServiceRequest/sr1", seen.get(1).path());
        assertEquals("GET", seen.get(2).method());
        assertEquals("/fhir/Task/t1", seen.get(2).path());
        assertEquals("/fhir/Task", seen.get(3).path());
        assertEquals("/fhir/ServiceRequest", seen.get(4).path());
        assertTrue(seen.get(3).query().contains("identifier=urn%3Aohia%3Areferral-id%7CREF-7"));
        for (Seen s : seen) assertEquals("Bearer " + TOKEN, s.headers().get("authorization"));
    }

    @Test void errorsMapAndNeverEchoTheToken() {
        nextStatus = 401;
        nextBody = "{\"resourceType\":\"OperationOutcome\",\"issue\":[{\"diagnostics\":\"bad token " + TOKEN + "\"}]}";
        BackendException e = assertThrows(BackendException.class, () -> backend(Delivery.RECEIVE).submitReferralBundle(bundle()));
        assertEquals(401, e.status());
        assertFalse(e.getMessage().contains(TOKEN));
        assertFalse(String.valueOf(e).contains(TOKEN));

        nextStatus = 422;
        assertThrows(BadInputException.class, () -> backend(Delivery.RECEIVE).submitReferralBundle(bundle()));
        assertEquals(1 + 1, seen.size(), "422 is never retried");

        nextStatus = 502;
        BackendException e502 = assertThrows(BackendException.class, () -> backend(Delivery.HIE).submitReferralBundle(bundle()));
        assertEquals(502, e502.status());
        assertFalse(e502.getMessage().contains(TOKEN));
    }

    @Test void transportErrorDoesNotLeakTheToken() {
        srv.stop(0);
        BackendException e = assertThrows(BackendException.class, () -> backend(Delivery.RECEIVE).getTask("t"));
        assertEquals(0, e.status());
        assertFalse(e.getMessage().contains(TOKEN));
        assertNull(e.getCause());
    }

    @Test void nothingIsLoggedOrPrintedWithTheToken() {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        PrintStream so = System.out, se = System.err;
        System.setOut(new PrintStream(out)); System.setErr(new PrintStream(out));
        List<String> logs = new ArrayList<>();
        Handler h = new Handler() {
            public void publish(LogRecord r) { logs.add(r.getMessage() + Arrays.toString(r.getParameters())); }
            public void flush() { } public void close() { }
        };
        Logger.getLogger("").addHandler(h);
        try {
            OhiaTestServerBackend b = backend(Delivery.RECEIVE);
            b.submitReferralBundle(bundle());
            b.getTask("t");
            nextStatus = 401;
            assertThrows(BackendException.class, () -> b.getTask("t"));
            assertFalse(b.toString().contains(TOKEN));
        } finally {
            System.setOut(so); System.setErr(se);
            Logger.getLogger("").removeHandler(h);
        }
        assertFalse(out.toString().contains(TOKEN));
        assertTrue(logs.stream().noneMatch(l -> l.contains(TOKEN)));
    }

    @Test void dryRunDoesNoHttp() {
        OhiaTestServerBackend b = new OhiaTestServerBackend(root, null, Delivery.RECEIVE, "uc03", true, Duration.ofSeconds(1));
        Map<String, Object> r = b.submitReferralBundle(bundle());
        assertEquals("transaction-response", r.get("type"));
        assertEquals("accepted", b.updateTaskStatus("t", "accepted", null).get("status"));
        assertEquals("completed", b.updateRequestStatus("s", "completed", null).get("status"));
        assertEquals("requested", b.getTask("t").get("status"));
        assertTrue(b.findByReferral("REF").isEmpty());
        assertTrue(b.fetchResults("t").isEmpty());
        assertEquals("complete", b.readReceipt("r1", false).get("state"));
        assertEquals(0, seen.size());
    }

    @Test void liveModeRequiresAToken() {
        assertThrows(IllegalArgumentException.class, () -> new OhiaTestServerBackend(root, " ", Delivery.RECEIVE, "uc03", false, Duration.ofSeconds(1)));
    }

    @Test void genericR4SharesTheCode() {
        GenericR4Backend g = new GenericR4Backend(root + "/fhir/", false, Duration.ofSeconds(5));
        g.submitReferralBundle(bundle());
        assertEquals("/fhir", seen.get(0).path());
        assertNull(seen.get(0).headers().get("authorization"));
    }
}
