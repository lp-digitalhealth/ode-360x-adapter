using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;

namespace Ode.Adapter.Plugins.Arex;

/// <summary>Constants shared by the ARex consumer and server. Finding codes are the shared vocabulary
/// (spec/mapping/attachments.md); the extension URLs follow the ARex IG the OHIA test server uses.</summary>
public static class ArexConst
{
    public const string AssertionType = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer";
    public const string DetailsType = "arex-manifest";
    public const string ExtBase = "http://fhir.onyxhealth.io/us/arex/StructureDefinition/";
    public const string ProfileManifest = ExtBase + "arex-manifest";
    public const string ProfileContentEntry = ExtBase + "arex-content-entry";
    public const string ExtExpires = ExtBase + "arex-expires";
    public const string ExtDigest = ExtBase + "arex-digest";
    public const string ExtRequiresToken = ExtBase + "arex-requires-access-token";
    public const string ExtTransactionContext = ExtBase + "arex-transaction-context";
    public const string ManifestTypeSystem = "http://fhir.onyxhealth.io/us/arex/CodeSystem/arex-manifest-type";
    public const string DefaultFetchScope = "system/List.rs system/Binary.r";
    public const long TokenLifetimeSeconds = 300;

    public const string TokenEndpointNotDiscovered = "TOKEN_ENDPOINT_NOT_DISCOVERED";
    public const string AuthorizationDetailsTypeAdjusted = "AUTHORIZATION_DETAILS_TYPE_ADJUSTED";
    public const string TokenRefused = "TOKEN_REFUSED";
    public const string TokenRequestRetried = "TOKEN_REQUEST_RETRIED";
    public const string ManifestNotCurrent = "MANIFEST_NOT_CURRENT";
    public const string ManifestExpiredPerPayload = "MANIFEST_EXPIRED_PER_PAYLOAD";
    public const string PublishedManifestUnavailable = "PUBLISHED_MANIFEST_UNAVAILABLE";
    public const string PublishedManifestDiffers = "PUBLISHED_MANIFEST_DIFFERS";
    public const string EntryIncomplete = "ENTRY_INCOMPLETE";
    public const string EntryNotInAManifest = "ENTRY_NOT_IN_A_MANIFEST";
    public const string UnsafeUrlRefused = "UNSAFE_URL_REFUSED";
    public const string HostNotFound = "HOST_NOT_FOUND";
    public const string ObjectTooLarge = "OBJECT_TOO_LARGE";
    public const string ObjectLimit = "OBJECT_LIMIT";
    public const string SizeMismatch = "SIZE_MISMATCH";
    public const string DigestMismatch = "DIGEST_MISMATCH";
    public const string TransferError = "TRANSFER_ERROR";
    public const string ContentTypeMismatch = "CONTENT_TYPE_MISMATCH";
    public const string AttachmentKindNotRecognised = "ATTACHMENT_KIND_NOT_RECOGNISED";
    public const string SignatureNotVerified = "SIGNATURE_NOT_VERIFIED";
}

/// <summary>Classify bytes, never the declared type: JPEG, PNG, PDF, plain text, else null.</summary>
public static class ContentSniffer
{
    public const int MaxTextBytes = 1_000_000;

    public static string? Sniff(byte[]? b, string? declared)
    {
        if (b == null) return null;
        if (b.Length >= 3 && b[0] == 0xFF && b[1] == 0xD8 && b[2] == 0xFF) return "image/jpeg";
        if (b.Length >= 8 && b[0] == 0x89 && b[1] == (byte)'P' && b[2] == (byte)'N' && b[3] == (byte)'G'
            && b[4] == 0x0D && b[5] == 0x0A && b[6] == 0x1A && b[7] == 0x0A) return "image/png";
        if (b.Length >= 5 && b[0] == (byte)'%' && b[1] == (byte)'P' && b[2] == (byte)'D' && b[3] == (byte)'F' && b[4] == (byte)'-')
            return "application/pdf";
        if (declared != null && b.Length <= MaxTextBytes
            && declared.Split(';')[0].Trim().Equals("text/plain", StringComparison.OrdinalIgnoreCase) && IsText(b))
            return "text/plain";
        return null;
    }

    /// <summary>Valid UTF-8 with no control characters other than tab, LF and CR.</summary>
    private static bool IsText(byte[] b)
    {
        string s;
        try { s = new UTF8Encoding(false, true).GetString(b); }
        catch (ArgumentException) { return false; }
        foreach (var c in s) if (c < 0x20 && c != '\t' && c != '\n' && c != '\r') return false;
        return true;
    }
}

/// <summary>Public-address test used for every URL taken from a payload.</summary>
public static class AddressGuard
{
    public static bool IsPublic(IPAddress a)
    {
        if (a.IsIPv4MappedToIPv6) a = a.MapToIPv4();
        if (IPAddress.IsLoopback(a) || a.Equals(IPAddress.Any) || a.Equals(IPAddress.IPv6Any)) return false;
        if (a.AddressFamily == AddressFamily.InterNetwork)
        {
            var b = a.GetAddressBytes();
            if (b[0] == 10 || b[0] == 0 || b[0] >= 224) return false;
            if (b[0] == 172 && b[1] >= 16 && b[1] <= 31) return false;
            if (b[0] == 192 && b[1] == 168) return false;
            if (b[0] == 169 && b[1] == 254) return false;                 // link-local
            if (b[0] == 100 && b[1] >= 64 && b[1] <= 127) return false;   // CGNAT
            if (b[0] == 192 && b[1] == 0 && b[2] == 0) return false;      // IETF protocol assignments
            if (b[0] == 198 && (b[1] == 18 || b[1] == 19)) return false;  // benchmarking
            return true;
        }
        if (a.AddressFamily == AddressFamily.InterNetworkV6)
        {
            if (a.IsIPv6LinkLocal || a.IsIPv6SiteLocal || a.IsIPv6Multicast) return false;
            var b = a.GetAddressBytes();
            if ((b[0] & 0xFE) == 0xFC) return false;                       // unique local fc00::/7
            return true;
        }
        return false;
    }
}

/// <summary>Minimal JWS / JWK helpers: RS384 (RSA >= 2048) and ES384 (P-384) only.</summary>
public static class Jose
{
    public static string B64(byte[] b) => Convert.ToBase64String(b).TrimEnd('=').Replace('+', '-').Replace('/', '_');

    public static byte[]? UnB64(string s)
    {
        try
        {
            s = s.Replace('-', '+').Replace('_', '/');
            s = s.PadRight(s.Length + (4 - s.Length % 4) % 4, '=');
            return Convert.FromBase64String(s);
        }
        catch (FormatException) { return null; }
    }

    /// <summary>A private signing key (RSA or EC P-384) with its public JWK.</summary>
    public sealed class SigningKey : IDisposable
    {
        public string Alg { get; }
        public string Kid { get; }
        private readonly RSA? _rsa;
        private readonly ECDsa? _ec;

        private SigningKey(RSA? rsa, ECDsa? ec, string? kid)
        {
            _rsa = rsa; _ec = ec;
            Alg = rsa != null ? "RS384" : "ES384";
            Kid = kid ?? Thumbprint();
        }

        public static SigningKey FromPem(string pem, string? kid = null)
        {
            var rsa = RSA.Create();
            try
            {
                rsa.ImportFromPem(pem);
                if (rsa.KeySize < 2048) { rsa.Dispose(); throw new ArgumentException("RSA key must be at least 2048 bits"); }
                return new SigningKey(rsa, null, kid);
            }
            catch (CryptographicException) { rsa.Dispose(); }
            catch (ArgumentException e) when (e.Message.StartsWith("RSA key")) { throw; }
            catch (ArgumentException) { rsa.Dispose(); }
            var ec = ECDsa.Create();
            try
            {
                ec.ImportFromPem(pem);
                if (ec.KeySize != 384) { ec.Dispose(); throw new ArgumentException("EC key must be P-384"); }
                return new SigningKey(null, ec, kid);
            }
            catch (CryptographicException) { ec.Dispose(); throw new ArgumentException("not a usable RSA or EC P-384 PEM private key"); }
        }

        public static SigningKey GenerateRsa(int bits = 2048, string? kid = null) =>
            new(RSA.Create(bits), null, kid);

        public static SigningKey GenerateEc(string? kid = null) =>
            new(null, ECDsa.Create(ECCurve.NamedCurves.nistP384), kid);

        private string Thumbprint()
        {
            // RFC 7638: members in lexicographic order, no whitespace.
            string canon;
            if (_rsa != null)
            {
                var p = _rsa.ExportParameters(false);
                canon = "{\"e\":\"" + B64(p.Exponent!) + "\",\"kty\":\"RSA\",\"n\":\"" + B64(p.Modulus!) + "\"}";
            }
            else
            {
                var p = _ec!.ExportParameters(false);
                canon = "{\"crv\":\"P-384\",\"kty\":\"EC\",\"x\":\"" + B64(p.Q.X!) + "\",\"y\":\"" + B64(p.Q.Y!) + "\"}";
            }
            return B64(SHA256.HashData(Encoding.UTF8.GetBytes(canon)));
        }

        /// <summary>The PUBLIC half only.</summary>
        public JsonObject PublicJwk()
        {
            if (_rsa != null)
            {
                var p = _rsa.ExportParameters(false);
                return new JsonObject { ["kty"] = "RSA", ["use"] = "sig", ["alg"] = Alg, ["kid"] = Kid,
                    ["n"] = B64(p.Modulus!), ["e"] = B64(p.Exponent!) };
            }
            var q = _ec!.ExportParameters(false);
            return new JsonObject { ["kty"] = "EC", ["use"] = "sig", ["alg"] = Alg, ["kid"] = Kid, ["crv"] = "P-384",
                ["x"] = B64(q.Q.X!), ["y"] = B64(q.Q.Y!) };
        }

        public JsonObject PublicJwks() => new() { ["keys"] = new JsonArray { PublicJwk() } };

        public string SignJwt(JsonObject claims)
        {
            var header = new JsonObject { ["alg"] = Alg, ["typ"] = "JWT", ["kid"] = Kid };
            var input = B64(Encoding.UTF8.GetBytes(header.ToJsonString())) + "." + B64(Encoding.UTF8.GetBytes(claims.ToJsonString()));
            var data = Encoding.ASCII.GetBytes(input);
            byte[] sig = _rsa != null
                ? _rsa.SignData(data, HashAlgorithmName.SHA384, RSASignaturePadding.Pkcs1)
                : _ec!.SignData(data, HashAlgorithmName.SHA384);   // IEEE P1363 (r||s), as JWS requires
            return input + "." + B64(sig);
        }

        public void Dispose() { _rsa?.Dispose(); _ec?.Dispose(); }
    }

    /// <summary>Verify a JWS signature against a public JWK. RSA keys under 2048 bits never verify.</summary>
    public static bool VerifySignature(string alg, byte[] signingInput, byte[] signature, JsonObject jwk)
    {
        try
        {
            string? kty = (jwk["kty"] as JsonValue)?.GetValue<string>();
            if (alg == "RS384" && kty == "RSA")
            {
                var n = UnB64((string)jwk["n"]!); var e = UnB64((string)jwk["e"]!);
                if (n == null || e == null) return false;
                var trimmed = n.SkipWhile(x => x == 0).ToArray();
                if (trimmed.Length * 8 < 2048) return false;
                using var rsa = RSA.Create();
                rsa.ImportParameters(new RSAParameters { Modulus = n, Exponent = e });
                return rsa.VerifyData(signingInput, signature, HashAlgorithmName.SHA384, RSASignaturePadding.Pkcs1);
            }
            if (alg == "ES384" && kty == "EC" && (string?)jwk["crv"] == "P-384")
            {
                var x = UnB64((string)jwk["x"]!); var y = UnB64((string)jwk["y"]!);
                if (x == null || y == null) return false;
                using var ec = ECDsa.Create(new ECParameters
                {
                    Curve = ECCurve.NamedCurves.nistP384,
                    Q = new ECPoint { X = x, Y = y },
                });
                return ec.VerifyData(signingInput, signature, HashAlgorithmName.SHA384);
            }
        }
        catch (Exception e) when (e is CryptographicException or FormatException or InvalidCastException
                                      or ArgumentException or NullReferenceException) { }
        return false;
    }
}
