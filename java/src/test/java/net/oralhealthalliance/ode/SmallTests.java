package net.oralhealthalliance.ode;

import static org.junit.jupiter.api.Assertions.*;

import java.security.KeyPair;
import java.util.List;
import java.util.Map;
import net.oralhealthalliance.ode.arex.*;
import net.oralhealthalliance.ode.plugins.PluginRegistry;
import org.junit.jupiter.api.Test;

class SmallTests {
    @Test void every360xMessageIsRefusedWithTheReason() {
        PluginRegistry reg = PluginRegistry.withBuiltins();
        assertEquals(List.of("json-envelope", "xdm-zip"), reg.available(PluginRegistry.CODEC));
        for (String name : reg.available(PluginRegistry.CODEC)) {
            net.oralhealthalliance.ode.ports.IheCodec codec = reg.create(PluginRegistry.CODEC, name, Map.of());
            for (org.junit.jupiter.api.function.Executable call : List.<org.junit.jupiter.api.function.Executable>of(
                    () -> codec.unpack(new byte[] {'P', 'K', 3, 4}), () -> codec.pack(null))) {
                String said = assertThrows(UnsupportedOperationException.class, call).getMessage();
                assertTrue(said.contains("does not read or write 360X messages") && said.contains("Python bridge"));
            }
        }
    }

    @Test void es384SignatureIsP1363AndVerifies() throws Exception {
        KeyPair ec = TestKeys.ec();
        for (int i = 0; i < 50; i++) { // DER integer lengths vary; exercise the conversion repeatedly
            String jwt = Jwt.sign(ec.getPrivate(), "k", Map.of("n", i));
            Jwt.Parsed p = Jwt.parse(jwt);
            assertEquals(96, p.signature().length);
            assertEquals("ES384", p.header().get("alg"));
            assertTrue(Jwt.verify(p, ec.getPublic()));
        }
    }

    @Test void rs384SignsAndVerifies() throws Exception {
        KeyPair rsa = TestKeys.rsa();
        Jwt.Parsed p = Jwt.parse(Jwt.sign(rsa.getPrivate(), "k", Map.of("a", 1)));
        assertEquals("RS384", p.header().get("alg"));
        assertTrue(Jwt.verify(p, rsa.getPublic()));
        assertFalse(Jwt.verify(p, TestKeys.rsa().getPublic()));
    }

    @Test void jwkRoundTrip() throws Exception {
        KeyPair ec = TestKeys.ec();
        assertEquals(ec.getPublic(), Jwk.toPublicKey(Jwk.fromPublicKey(ec.getPublic(), "k")));
        KeyPair rsa = TestKeys.rsa();
        assertEquals(rsa.getPublic(), Jwk.toPublicKey(Jwk.fromPublicKey(rsa.getPublic(), "k")));
    }

    @Test void pemPrivateKeyIsReadable() throws Exception {
        KeyPair rsa = TestKeys.rsa();
        String pem = "-----BEGIN PRIVATE KEY-----\n" + java.util.Base64.getMimeEncoder().encodeToString(rsa.getPrivate().getEncoded())
            + "\n-----END PRIVATE KEY-----";
        assertEquals(rsa.getPrivate(), Jwk.privateKeyFromPem(pem));
        KeyPair ec = TestKeys.ec();
        String pem2 = "-----BEGIN PRIVATE KEY-----" + java.util.Base64.getEncoder().encodeToString(ec.getPrivate().getEncoded()) + "-----END PRIVATE KEY-----";
        assertEquals(ec.getPrivate(), Jwk.privateKeyFromPem(pem2));
    }

    @Test void sniffsByBytes() {
        assertEquals("image/jpeg", TypeSniffer.sniff(TestKeys.jpeg(10, 0)));
        assertEquals("image/png", TypeSniffer.sniff(new byte[] {(byte) 0x89, 'P', 'N', 'G', 13, 10, 26, 10, 0}));
        assertEquals("application/pdf", TypeSniffer.sniff("%PDF-1.7\n".getBytes()));
        assertEquals("text/plain", TypeSniffer.sniff("hello\n".getBytes()));
        assertNull(TypeSniffer.sniff(new byte[] {0, 1, 2}));
        assertEquals("text/plain", TypeSniffer.sniff("<svg onload=x>".getBytes()), "svg is only ever text, never an image");
    }

    @Test void registryHasTheSpecNames() {
        PluginRegistry r = PluginRegistry.withBuiltins();
        assertEquals(List.of("generic-r4", "ohia-test-server"), r.available(PluginRegistry.FHIR));
        assertEquals(List.of("arex"), r.available(PluginRegistry.FETCHER));
        assertEquals(List.of("arex-server", "none"), r.available(PluginRegistry.PUBLISHER));
        Object b = r.create(PluginRegistry.FHIR, "ohia-test-server",
            Map.of("ode_native_base_url", "https://<server-host>", "ode_native_bearer_token", "<your-token>", "dry_run", "true"));
        assertNotNull(b);
        assertThrows(IllegalArgumentException.class, () -> r.create(PluginRegistry.FHIR, "nope", Map.of()));
    }
}
