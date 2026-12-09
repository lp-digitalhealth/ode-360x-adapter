package net.oralhealthalliance.ode.arex;

import java.math.BigInteger;
import java.security.AlgorithmParameters;
import java.security.KeyFactory;
import java.security.PrivateKey;
import java.security.PublicKey;
import java.security.interfaces.ECPublicKey;
import java.security.interfaces.RSAPublicKey;
import java.security.spec.ECGenParameterSpec;
import java.security.spec.ECParameterSpec;
import java.security.spec.ECPoint;
import java.security.spec.ECPublicKeySpec;
import java.security.spec.PKCS8EncodedKeySpec;
import java.security.spec.RSAPublicKeySpec;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.Map;

/** Public keys as JWKs (RSA, EC P-384) and a PKCS#8 PEM reader. No private material is ever written. */
public final class Jwk {
    private Jwk() {}

    static String b64u(byte[] b) { return Base64.getUrlEncoder().withoutPadding().encodeToString(b); }
    static byte[] unb64u(String s) { return Base64.getUrlDecoder().decode(s); }

    private static byte[] unsigned(BigInteger v, int len) {
        byte[] b = v.toByteArray();
        if (len < 0) { return b.length > 1 && b[0] == 0 ? java.util.Arrays.copyOfRange(b, 1, b.length) : b; }
        byte[] out = new byte[len];
        int copy = Math.min(b.length, len);
        System.arraycopy(b, b.length - copy, out, len - copy, copy);
        return out;
    }

    public static Map<String, Object> fromPublicKey(PublicKey key, String kid) {
        Map<String, Object> m = new LinkedHashMap<>();
        if (key instanceof RSAPublicKey rsa) {
            m.put("kty", "RSA");
            m.put("n", b64u(unsigned(rsa.getModulus(), -1)));
            m.put("e", b64u(unsigned(rsa.getPublicExponent(), -1)));
        } else if (key instanceof ECPublicKey ec) {
            m.put("kty", "EC");
            m.put("crv", "P-384");
            m.put("x", b64u(unsigned(ec.getW().getAffineX(), 48)));
            m.put("y", b64u(unsigned(ec.getW().getAffineY(), 48)));
        } else {
            throw new IllegalArgumentException("unsupported key type");
        }
        m.put("use", "sig");
        m.put("kid", kid);
        return m;
    }

    /** Throws on a malformed or unsupported JWK. */
    public static PublicKey toPublicKey(Map<String, ?> jwk) throws Exception {
        String kty = String.valueOf(jwk.get("kty"));
        if ("RSA".equals(kty)) {
            BigInteger n = new BigInteger(1, unb64u((String) jwk.get("n")));
            BigInteger e = new BigInteger(1, unb64u((String) jwk.get("e")));
            return KeyFactory.getInstance("RSA").generatePublic(new RSAPublicKeySpec(n, e));
        }
        if ("EC".equals(kty) && "P-384".equals(jwk.get("crv"))) {
            AlgorithmParameters p = AlgorithmParameters.getInstance("EC");
            p.init(new ECGenParameterSpec("secp384r1"));
            ECParameterSpec spec = p.getParameterSpec(ECParameterSpec.class);
            ECPoint w = new ECPoint(new BigInteger(1, unb64u((String) jwk.get("x"))),
                                    new BigInteger(1, unb64u((String) jwk.get("y"))));
            return KeyFactory.getInstance("EC").generatePublic(new ECPublicKeySpec(w, spec));
        }
        throw new IllegalArgumentException("unsupported JWK");
    }

    /** Reads a PKCS#8 PEM ("BEGIN PRIVATE KEY") RSA or EC private key. */
    public static PrivateKey privateKeyFromPem(String pem) throws Exception {
        String body = pem.replaceAll("-----[A-Z ]+-----", "").replaceAll("\\s", "");
        byte[] der = Base64.getDecoder().decode(body);
        try { return KeyFactory.getInstance("RSA").generatePrivate(new PKCS8EncodedKeySpec(der)); }
        catch (java.security.spec.InvalidKeySpecException e) {
            return KeyFactory.getInstance("EC").generatePrivate(new PKCS8EncodedKeySpec(der));
        }
    }
}
