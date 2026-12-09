package net.oralhealthalliance.ode;

import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.spec.ECGenParameterSpec;

final class TestKeys {
    private TestKeys() {}
    static KeyPair rsa() {
        try { var g = KeyPairGenerator.getInstance("RSA"); g.initialize(2048); return g.generateKeyPair(); }
        catch (Exception e) { throw new IllegalStateException(e); }
    }
    static KeyPair rsa1024() {
        try { var g = KeyPairGenerator.getInstance("RSA"); g.initialize(1024); return g.generateKeyPair(); }
        catch (Exception e) { throw new IllegalStateException(e); }
    }
    static KeyPair ec() {
        try { var g = KeyPairGenerator.getInstance("EC"); g.initialize(new ECGenParameterSpec("secp384r1")); return g.generateKeyPair(); }
        catch (Exception e) { throw new IllegalStateException(e); }
    }
    /** Bytes that start like a JPEG. */
    static byte[] jpeg(int n, int seed) {
        byte[] b = new byte[n];
        for (int i = 0; i < n; i++) b[i] = (byte) (i * 31 + seed);
        b[0] = (byte) 0xFF; b[1] = (byte) 0xD8; b[2] = (byte) 0xFF;
        return b;
    }
}
