package net.oralhealthalliance.ode.arex;

import java.nio.charset.StandardCharsets;
import java.security.PrivateKey;
import java.security.PublicKey;
import java.security.Signature;
import java.security.interfaces.ECPrivateKey;
import java.security.interfaces.RSAPublicKey;
import java.util.LinkedHashMap;
import java.util.Map;

/** Compact JWS for ARex client assertions: RS384 and ES384 only. */
public final class Jwt {
    private Jwt() {}

    /** Header alg for a private key: RS384 (RSA) or ES384 (EC). */
    public static String algFor(PrivateKey key) {
        if (key instanceof ECPrivateKey) return "ES384";
        if ("RSA".equals(key.getAlgorithm())) return "RS384";
        throw new IllegalArgumentException("unsupported key type: " + key.getAlgorithm());
    }

    public static String sign(PrivateKey key, String kid, Map<String, Object> claims) {
        try {
            String alg = algFor(key);
            Map<String, Object> header = new LinkedHashMap<>();
            header.put("alg", alg);
            header.put("typ", "JWT");
            header.put("kid", kid);
            String input = Jwk.b64u(Json.write(header).getBytes(StandardCharsets.UTF_8)) + "."
                + Jwk.b64u(Json.write(claims).getBytes(StandardCharsets.UTF_8));
            Signature s = Signature.getInstance(alg.equals("RS384") ? "SHA384withRSA" : "SHA384withECDSA");
            s.initSign(key);
            s.update(input.getBytes(StandardCharsets.US_ASCII));
            byte[] sig = s.sign();
            if (alg.equals("ES384")) sig = derToP1363(sig, 48);
            return input + "." + Jwk.b64u(sig);
        } catch (Exception e) {
            throw new IllegalStateException("could not sign assertion", e);
        }
    }

    /** A parsed (not yet verified) JWT. */
    public record Parsed(Map<String, Object> header, Map<String, Object> claims,
                         String signingInput, byte[] signature) {}

    public static Parsed parse(String jwt) throws Exception {
        String[] p = jwt.split("\\.", -1);
        if (p.length != 3) throw new IllegalArgumentException("not a compact JWS");
        return new Parsed(Json.readMap(Jwk.unb64u(p[0])), Json.readMap(Jwk.unb64u(p[1])),
            p[0] + "." + p[1], Jwk.unb64u(p[2]));
    }

    public static boolean verify(Parsed jwt, PublicKey key) throws Exception {
        String alg = String.valueOf(jwt.header().get("alg"));
        byte[] sig = jwt.signature();
        Signature s;
        if (alg.equals("RS384") && key instanceof RSAPublicKey rsa) {
            if (rsa.getModulus().bitLength() < 2048) return false;
            s = Signature.getInstance("SHA384withRSA");
        } else if (alg.equals("ES384") && key instanceof java.security.interfaces.ECPublicKey) {
            s = Signature.getInstance("SHA384withECDSA");
            if (sig.length != 96) return false;
            sig = p1363ToDer(sig);
        } else {
            return false;
        }
        s.initVerify(key);
        s.update(jwt.signingInput().getBytes(StandardCharsets.US_ASCII));
        return s.verify(sig);
    }

    /** ASN.1 DER ECDSA signature -> fixed-width r||s (JWS ES384 form). */
    static byte[] derToP1363(byte[] der, int size) {
        int i = 2; // SEQUENCE header (short or long form)
        if ((der[1] & 0x80) != 0) i = 2 + (der[1] & 0x7f);
        int rLen = der[i + 1] & 0xff;
        byte[] r = java.util.Arrays.copyOfRange(der, i + 2, i + 2 + rLen);
        int j = i + 2 + rLen;
        int sLen = der[j + 1] & 0xff;
        byte[] s = java.util.Arrays.copyOfRange(der, j + 2, j + 2 + sLen);
        byte[] out = new byte[size * 2];
        copyRight(r, out, 0, size);
        copyRight(s, out, size, size);
        return out;
    }

    private static void copyRight(byte[] v, byte[] out, int off, int size) {
        int start = 0;
        while (start < v.length - 1 && v[start] == 0) start++;
        int len = v.length - start;
        if (len > size) throw new IllegalArgumentException("bad ECDSA integer");
        System.arraycopy(v, start, out, off + size - len, len);
    }

    static byte[] p1363ToDer(byte[] raw) {
        int half = raw.length / 2;
        byte[] r = derInt(java.util.Arrays.copyOfRange(raw, 0, half));
        byte[] s = derInt(java.util.Arrays.copyOfRange(raw, half, raw.length));
        int len = r.length + s.length;
        byte[] hdr = len < 128 ? new byte[] {0x30, (byte) len} : new byte[] {0x30, (byte) 0x81, (byte) len};
        byte[] out = new byte[hdr.length + len];
        System.arraycopy(hdr, 0, out, 0, hdr.length);
        System.arraycopy(r, 0, out, hdr.length, r.length);
        System.arraycopy(s, 0, out, hdr.length + r.length, s.length);
        return out;
    }

    private static byte[] derInt(byte[] v) {
        int start = 0;
        while (start < v.length - 1 && v[start] == 0) start++;
        boolean pad = (v[start] & 0x80) != 0;
        int len = v.length - start + (pad ? 1 : 0);
        byte[] out = new byte[2 + len];
        out[0] = 0x02;
        out[1] = (byte) len;
        System.arraycopy(v, start, out, 2 + (pad ? 1 : 0), v.length - start);
        return out;
    }
}
