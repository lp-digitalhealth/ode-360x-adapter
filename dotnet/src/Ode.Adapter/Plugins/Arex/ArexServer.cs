using System.Collections.Concurrent;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using Ode.Adapter.Ports;

namespace Ode.Adapter.Plugins.Arex;

/// <summary>A receiver registered by the operator: client id, the organizations it plays, its PUBLIC JWK set.</summary>
public sealed record ArexClient(string ClientId, IReadOnlyList<string> Organizations, JsonObject Jwks)
{
    public bool Plays(string? organization) =>
        organization != null && Organizations.Contains(ManifestFacts.NormalizeRef(organization) ?? organization);
}

/// <summary>Operator-configured registry of ARex receivers. Configuration, not a spec matter.</summary>
public sealed class ArexClientRegistry
{
    private readonly ConcurrentDictionary<string, ArexClient> _clients = new();

    public void Register(string clientId, IEnumerable<string> organizations, JsonObject jwks) =>
        _clients[clientId] = new ArexClient(clientId,
            organizations.Select(o => ManifestFacts.NormalizeRef(o) ?? o).ToList(), jwks);

    public ArexClient? Find(string clientId) => _clients.TryGetValue(clientId, out var c) ? c : null;

    /// <summary>Load [{"clientId","organizations":[..],"jwks":{"keys":[..]}}].</summary>
    public static ArexClientRegistry FromFile(string path)
    {
        var reg = new ArexClientRegistry();
        foreach (var n in (JsonNode.Parse(File.ReadAllText(path)) as JsonArray) ?? new JsonArray())
        {
            var id = JsonX.Str(n?["clientId"]) ?? throw new InvalidDataException("client entry without clientId");
            var orgs = (JsonX.Arr(n?["organizations"]) ?? new JsonArray()).Select(JsonX.Str).Where(s => s != null).Select(s => s!);
            reg.Register(id, orgs, JsonX.Clone((JsonObject)n!["jwks"]!));
        }
        return reg;
    }
}

public sealed record ArexRequest(string Method, string Path, IReadOnlyDictionary<string, string> Headers, byte[] Body)
{
    public string? Header(string name) =>
        Headers.FirstOrDefault(h => h.Key.Equals(name, StringComparison.OrdinalIgnoreCase)).Value;
}

public sealed record ArexResponse(int Status, string ContentType, byte[] Body, IReadOnlyDictionary<string, string>? Headers = null);

/// <summary>ARex content server ("arex-server"): the ContentPublisher plus its HTTP face, as a framework-neutral
/// request handler (<see cref="Handle"/>) that Ode.Adapter.Host maps and <see cref="ArexHttpListenerHost"/> serves.
/// Routes (relative to <c>&lt;bridge_public_base_url&gt;/arex</c>): smart-configuration, jwks.json, POST auth/token,
/// GET List/{id}, GET Binary/{id}.</summary>
public sealed class ArexServer : IContentPublisher
{
    public string Name => "arex-server";

    private static readonly string[] SupportedScopes =
        { "system/List.rs", "system/List.r", "system/Binary.r" };
    private static readonly string[] AdvertisedScopes = { "system/List.rs", "system/Binary.r" };
    private static readonly TimeSpan MaxAssertionLifetime = TimeSpan.FromMinutes(5);
    private static readonly TimeSpan Skew = TimeSpan.FromSeconds(30);

    private sealed class StoredObject
    {
        public string BinaryId = "", ContentType = "", Sha256 = "";
        public byte[] Bytes = Array.Empty<byte>();
    }

    private sealed class ManifestRecord
    {
        public string ManifestId = "", ClientId = "", RequestingOrganization = "";
        public DateTimeOffset ExpiresAt;
        public bool Retracted;
        public JsonObject Manifest = new();
        public List<StoredObject> Objects = new();
    }

    private sealed record TokenInfo(string ClientId, string ManifestId, DateTimeOffset ExpiresAt);

    private readonly string _baseUrl;                 // <bridge_public_base_url>/arex
    private readonly Jose.SigningKey _key;
    private readonly ArexClientRegistry _registry;
    private readonly int _ttlDays;
    private readonly Func<DateTimeOffset> _clock;
    private readonly ConcurrentDictionary<string, ManifestRecord> _manifests = new();
    private readonly ConcurrentDictionary<string, TokenInfo> _tokens = new();    // key: SHA-256 of the token
    private readonly ConcurrentDictionary<string, DateTimeOffset> _seenJti = new();

    public ArexServer(string bridgePublicBaseUrl, Jose.SigningKey key, ArexClientRegistry registry,
                      int manifestTtlDays = 30, Func<DateTimeOffset>? clock = null)
    {
        _baseUrl = bridgePublicBaseUrl.TrimEnd('/') + "/arex";
        _key = key;
        _registry = registry;
        _ttlDays = manifestTtlDays;
        _clock = clock ?? (() => DateTimeOffset.UtcNow);
    }

    public string Issuer => _baseUrl;
    public string TokenEndpoint => _baseUrl + "/auth/token";

    /// <summary>Process-wide instance built from configuration, or null when ARex is not configured.</summary>
    public static ArexServer? FromConfig()
    {
        var baseUrl = Config.Settings.BridgePublicBaseUrl;
        var pem = Config.Settings.ArexPrivateKey;
        if (baseUrl == null || pem == null) return null;
        var reg = Config.Settings.ArexClientsFile is { } f ? ArexClientRegistry.FromFile(f) : new ArexClientRegistry();
        return new ArexServer(baseUrl, Jose.SigningKey.FromPem(pem), reg, Config.Settings.ArexManifestTtlDays);
    }

    // ------------------------------------------------------------------ ContentPublisher

    public PublishResult Publish(string referralId, string requestingOrganization, string receiverClientId,
                                 IReadOnlyList<ContentObject> objects)
    {
        var now = _clock();
        var manifestId = "man-" + RandomId();
        var expires = now.AddDays(_ttlDays);
        var rec = new ManifestRecord
        {
            ManifestId = manifestId, ClientId = receiverClientId, ExpiresAt = expires,
            RequestingOrganization = ManifestFacts.NormalizeRef(requestingOrganization) ?? requestingOrganization,
        };
        var entries = new List<JsonObject>();
        var items = new JsonArray();
        foreach (var o in objects)
        {
            var id = "arex-entry-" + RandomId();
            var sha = Convert.ToHexString(SHA256.HashData(o.Bytes)).ToLowerInvariant();
            rec.Objects.Add(new StoredObject { BinaryId = id, ContentType = o.ContentType, Sha256 = sha, Bytes = (byte[])o.Bytes.Clone() });
            entries.Add(new JsonObject
            {
                ["resourceType"] = "DocumentReference",
                ["id"] = id,
                ["meta"] = new JsonObject { ["profile"] = new JsonArray { ArexConst.ProfileContentEntry } },
                ["status"] = "current",
                ["content"] = new JsonArray
                {
                    new JsonObject
                    {
                        ["attachment"] = new JsonObject
                        {
                            ["extension"] = new JsonArray
                            {
                                new JsonObject
                                {
                                    ["url"] = ArexConst.ExtDigest,
                                    ["extension"] = new JsonArray
                                    {
                                        new JsonObject { ["url"] = "algorithm", ["valueCode"] = "sha-256" },
                                        new JsonObject { ["url"] = "value", ["valueString"] = sha },
                                    },
                                },
                            },
                            ["contentType"] = o.ContentType,
                            ["url"] = $"{_baseUrl}/Binary/{id}",
                            ["size"] = o.Bytes.Length,
                            ["title"] = o.Name,
                        },
                    },
                },
            });
            items.Add(new JsonObject { ["item"] = new JsonObject { ["reference"] = "DocumentReference/" + id } });
        }
        rec.Manifest = new JsonObject
        {
            ["resourceType"] = "List",
            ["id"] = manifestId,
            ["meta"] = new JsonObject { ["profile"] = new JsonArray { ArexConst.ProfileManifest } },
            ["extension"] = new JsonArray
            {
                new JsonObject { ["url"] = ArexConst.ExtExpires, ["valueInstant"] = expires.UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") },
                new JsonObject { ["url"] = ArexConst.ExtRequiresToken, ["valueBoolean"] = true },
                new JsonObject
                {
                    ["url"] = ArexConst.ExtTransactionContext,
                    ["extension"] = new JsonArray
                    {
                        new JsonObject
                        {
                            ["url"] = "businessIdentifier",
                            ["valueIdentifier"] = new JsonObject { ["system"] = Config.SysReferralId, ["value"] = referralId },
                        },
                        new JsonObject
                        {
                            ["url"] = "requestingOrganization",
                            ["valueReference"] = new JsonObject { ["reference"] = rec.RequestingOrganization },
                        },
                    },
                },
            },
            ["identifier"] = new JsonArray { new JsonObject { ["system"] = _baseUrl + "/manifest-id", ["value"] = manifestId } },
            ["status"] = "current",
            ["mode"] = "snapshot",
            ["code"] = new JsonObject
            {
                ["coding"] = new JsonArray
                {
                    new JsonObject { ["system"] = ArexConst.ManifestTypeSystem, ["code"] = "attachment-set", ["display"] = "Attachment set" },
                },
            },
            ["date"] = now.UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'"),
            ["entry"] = items,
        };
        _manifests[manifestId] = rec;
        return new PublishResult(JsonX.Clone(rec.Manifest), entries);
    }

    public void Retract(string manifestId)
    {
        if (_manifests.TryGetValue(manifestId, out var m)) m.Retracted = true;
    }

    private static string RandomId() => Convert.ToHexString(RandomNumberGenerator.GetBytes(8)).ToLowerInvariant();

    // ------------------------------------------------------------------ entitlement (checked on every request)

    private ManifestRecord? Entitled(string clientId, string manifestId)
    {
        if (!_manifests.TryGetValue(manifestId, out var m)) return null;
        if (m.ClientId != clientId || m.Retracted || _clock() >= m.ExpiresAt) return null;
        var client = _registry.Find(clientId);
        return client != null && client.Plays(m.RequestingOrganization) ? m : null;
    }

    // ------------------------------------------------------------------ HTTP face

    /// <summary>Handle one request. <paramref name="req"/>.Path is relative to the /arex mount (e.g. "/List/man-1").</summary>
    public ArexResponse Handle(ArexRequest req)
    {
        var path = req.Path.Split('?')[0];
        var method = req.Method.ToUpperInvariant();
        if (method == "GET" && path == "/.well-known/smart-configuration") return Discovery();
        if (method == "GET" && path == "/jwks.json")
            return new ArexResponse(200, "application/jwk-set+json", Utf8(_key.PublicJwks().ToJsonString()));
        if (method == "POST" && path == "/auth/token") return Token(req);
        if (method == "GET" && path.StartsWith("/List/")) return ManifestRead(req, Uri.UnescapeDataString(path["/List/".Length..]));
        if (method == "GET" && path.StartsWith("/Binary/")) return BinaryRead(req, Uri.UnescapeDataString(path["/Binary/".Length..]));
        return NotFound();
    }

    private ArexResponse Discovery()
    {
        var doc = new JsonObject
        {
            ["issuer"] = Issuer,
            ["token_endpoint"] = TokenEndpoint,
            ["grant_types_supported"] = new JsonArray { "client_credentials" },
            ["token_endpoint_auth_methods_supported"] = new JsonArray { "private_key_jwt" },
            ["token_endpoint_auth_signing_alg_values_supported"] = new JsonArray { "RS384", "ES384" },
            ["scopes_supported"] = new JsonArray(AdvertisedScopes.Select(s => (JsonNode)s).ToArray()),
            ["authorization_details_types_supported"] = new JsonArray { ArexConst.DetailsType },
        };
        return Json(200, "application/json", doc);
    }

    private ArexResponse Token(ArexRequest req)
    {
        var form = ParseForm(Encoding.UTF8.GetString(req.Body));
        if (form.GetValueOrDefault("grant_type") != "client_credentials")
            return OAuthError(400, "unsupported_grant_type", "Only client_credentials is supported.");
        var assertion = form.GetValueOrDefault("client_assertion");
        if (form.GetValueOrDefault("client_assertion_type") != ArexConst.AssertionType || string.IsNullOrWhiteSpace(assertion))
            return InvalidClient();
        var client = VerifyAssertion(assertion, TokenEndpoint);
        if (client == null) return InvalidClient();

        var scopes = new List<string>();
        var requested = form.GetValueOrDefault("scope");
        if (string.IsNullOrWhiteSpace(requested)) scopes.AddRange(new[] { "system/Binary.r", "system/List.rs" });
        else
            foreach (var s in requested.Trim().Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries))
            {
                if (!SupportedScopes.Contains(s)) return OAuthError(400, "invalid_scope", "Unsupported scope: " + s);
                scopes.Add(s);
            }

        // Exactly ONE authorization_details object of type arex-manifest with a manifest id.
        JsonObject? detail = null;
        try
        {
            if (JsonNode.Parse(form.GetValueOrDefault("authorization_details") ?? "null") is JsonArray { Count: 1 } arr
                && arr[0] is JsonObject d && JsonX.Str(d["type"]) == ArexConst.DetailsType
                && JsonX.Str(d["manifest"]) is { Length: > 0 })
                detail = d;
        }
        catch (JsonException) { }
        if (detail == null)
            return OAuthError(400, "invalid_request",
                "authorization_details must be a JSON array with one {\"type\":\"arex-manifest\",\"manifest\":\"<manifest id>\"} object.");
        var manifestId = JsonX.Str(detail["manifest"])!;

        // The same answer whether the manifest is missing, someone else's, expired or retracted.
        if (Entitled(client.ClientId, manifestId) == null)
            return OAuthError(400, "invalid_grant", "The requested manifest is not available to this client.");

        var token = Jose.B64(RandomNumberGenerator.GetBytes(32));
        var now = _clock();
        foreach (var kv in _tokens.Where(t => t.Value.ExpiresAt <= now).ToList()) _tokens.TryRemove(kv.Key, out _);
        _tokens[HashToken(token)] = new TokenInfo(client.ClientId, manifestId, now.AddSeconds(ArexConst.TokenLifetimeSeconds));
        var body = new JsonObject
        {
            ["access_token"] = token,
            ["token_type"] = "bearer",
            ["expires_in"] = ArexConst.TokenLifetimeSeconds,
            ["scope"] = string.Join(" ", scopes),
            ["authorization_details"] = new JsonArray { JsonX.Clone(detail) },
        };
        return Json(200, "application/json", body, new Dictionary<string, string> { ["Cache-Control"] = "no-store", ["Pragma"] = "no-cache" });
    }

    /// <summary>Every failure returns null; the caller answers one identical 401 invalid_client.</summary>
    private ArexClient? VerifyAssertion(string assertion, string expectedAudience)
    {
        try
        {
            var parts = assertion.Split('.');
            if (parts.Length != 3) return null;
            var header = JsonNode.Parse(Jose.UnB64(parts[0]) is { } hb ? Encoding.UTF8.GetString(hb) : "") as JsonObject;
            var claims = JsonNode.Parse(Jose.UnB64(parts[1]) is { } cb ? Encoding.UTF8.GetString(cb) : "") as JsonObject;
            var sig = Jose.UnB64(parts[2]);
            if (header == null || claims == null || sig == null) return null;
            var alg = JsonX.Str(header["alg"]);
            if (alg != "RS384" && alg != "ES384") return null;                  // never "none", never HS*
            var iss = JsonX.Str(claims["iss"]);
            if (iss == null || iss != JsonX.Str(claims["sub"])) return null;
            var client = _registry.Find(iss);
            if (client == null) return null;

            var input = Encoding.ASCII.GetBytes(parts[0] + "." + parts[1]);
            var kid = JsonX.Str(header["kid"]);
            bool ok = false;
            foreach (var k in JsonX.Arr(client.Jwks["keys"]) ?? new JsonArray())
            {
                if (k is not JsonObject jwk) continue;
                if (kid != null && JsonX.Str(jwk["kid"]) != kid) continue;
                if (Jose.VerifySignature(alg, input, sig, jwk)) { ok = true; break; }
            }
            if (!ok) return null;

            // aud: a string or an array, containing the token endpoint EXACTLY.
            var aud = claims["aud"];
            var audOk = aud is JsonValue av ? av.TryGetValue<string>(out var a) && a == expectedAudience
                      : aud is JsonArray aa && aa.Any(x => JsonX.Str(x) == expectedAudience);
            if (!audOk) return null;

            if (claims["exp"] is not JsonValue ev || !ev.TryGetValue<long>(out var expSec)) return null;
            var exp = DateTimeOffset.FromUnixTimeSeconds(expSec);
            var now = _clock();
            if (exp <= now - Skew || exp > now + MaxAssertionLifetime + Skew) return null;   // 30 s skew tolerated
            if (claims["nbf"] is JsonValue nv)
            {
                if (!nv.TryGetValue<long>(out var nbfSec)) return null;
                if (DateTimeOffset.FromUnixTimeSeconds(nbfSec) > now + Skew) return null;
            }
            var jti = JsonX.Str(claims["jti"]);
            if (string.IsNullOrWhiteSpace(jti)) return null;
            foreach (var kv in _seenJti.Where(s => s.Value < now).ToList()) _seenJti.TryRemove(kv.Key, out _);
            if (!_seenJti.TryAdd(client.ClientId + "|" + jti, exp + Skew)) return null; // single use
            return client;
        }
        catch (Exception e) when (e is JsonException or InvalidCastException or FormatException or ArgumentException
                                      or InvalidOperationException or NullReferenceException)
        {
            return null;
        }
    }

    private TokenInfo? Bearer(ArexRequest req)
    {
        var h = req.Header("Authorization");
        if (h == null || h.Length < 8 || !h.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase)) return null;
        var key = HashToken(h[7..].Trim());
        return _tokens.TryGetValue(key, out var t) && _clock() < t.ExpiresAt ? t : null;
    }

    private ManifestRecord? EntitledTo(TokenInfo t, string manifestId) =>
        t.ManifestId == manifestId ? Entitled(t.ClientId, manifestId) : null;   // a token opens only its own manifest

    private ArexResponse ManifestRead(ArexRequest req, string manifestId)
    {
        var t = Bearer(req);
        if (t == null) return Unauthorized();
        var m = EntitledTo(t, manifestId);
        return m == null ? NotFound() : Json(200, "application/fhir+json", m.Manifest);
    }

    private ArexResponse BinaryRead(ArexRequest req, string binaryId)
    {
        var t = Bearer(req);
        if (t == null) return Unauthorized();
        var m = EntitledTo(t, t.ManifestId);
        var obj = m?.Objects.FirstOrDefault(o => o.BinaryId == binaryId);
        if (obj == null) return NotFound();                                      // 404, never 403
        var actual = Convert.ToHexString(SHA256.HashData(obj.Bytes)).ToLowerInvariant();
        if (actual != obj.Sha256)                                                // verify the digest before serving
            return Outcome(500, "exception", "The stored content object failed its integrity check.");
        var accept = req.Header("Accept");
        if (accept != null && (accept.Contains("fhir+json") || accept.Contains("application/json")))
            return Json(200, "application/fhir+json", new JsonObject
            {
                ["resourceType"] = "Binary", ["id"] = binaryId, ["contentType"] = obj.ContentType,
                ["data"] = Convert.ToBase64String(obj.Bytes),
            });
        return Octets(obj.Bytes, obj.ContentType, req.Header("Range"));
    }

    private static ArexResponse Octets(byte[] data, string contentType, string? range)
    {
        var h = new Dictionary<string, string> { ["Accept-Ranges"] = "bytes" };
        if (range == null) return new ArexResponse(200, contentType, data, h);
        var m = Regex.Match(range.Trim(), @"^bytes=(\d*)-(\d*)$");
        long start, end;
        if (!m.Success || (m.Groups[1].Value == "" && m.Groups[2].Value == "")) return Unsatisfiable(data.Length);
        if (m.Groups[1].Value == "")   // suffix range: the last N bytes
        {
            if (!long.TryParse(m.Groups[2].Value, out var n)) return Unsatisfiable(data.Length);
            start = Math.Max(0, data.Length - n);
            end = data.Length - 1L;
        }
        else
        {
            if (!long.TryParse(m.Groups[1].Value, out start)) return Unsatisfiable(data.Length);
            end = m.Groups[2].Value == "" ? data.Length - 1L
                : long.TryParse(m.Groups[2].Value, out var e) ? Math.Min(e, data.Length - 1L) : -1;
        }
        if (start >= data.Length || start > end) return Unsatisfiable(data.Length);
        h["Content-Range"] = $"bytes {start}-{end}/{data.Length}";
        return new ArexResponse(206, contentType, data[(int)start..(int)(end + 1)], h);
    }

    private static ArexResponse Unsatisfiable(int length) =>
        new(416, "text/plain", Array.Empty<byte>(), new Dictionary<string, string> { ["Content-Range"] = $"bytes */{length}" });

    // ------------------------------------------------------------------ small helpers

    private static string HashToken(string token) => Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(token)));
    private static byte[] Utf8(string s) => Encoding.UTF8.GetBytes(s);

    private static ArexResponse Json(int status, string type, JsonNode body, IReadOnlyDictionary<string, string>? h = null) =>
        new(status, type, Utf8(body.ToJsonString()), h);

    private static ArexResponse Outcome(int status, string code, string text) =>
        Json(status, "application/fhir+json", new JsonObject
        {
            ["resourceType"] = "OperationOutcome",
            ["issue"] = new JsonArray { new JsonObject { ["severity"] = "error", ["code"] = code, ["details"] = new JsonObject { ["text"] = text } } },
        });

    private static ArexResponse NotFound() => Outcome(404, "not-found", "Not found.");

    private static ArexResponse Unauthorized() =>
        Json(401, "application/fhir+json", new JsonObject
        {
            ["resourceType"] = "OperationOutcome",
            ["issue"] = new JsonArray { new JsonObject { ["severity"] = "error", ["code"] = "login", ["details"] = new JsonObject { ["text"] = "A valid access token is required." } } },
        }, new Dictionary<string, string> { ["WWW-Authenticate"] = "Bearer error=\"invalid_token\"" });

    private static ArexResponse OAuthError(int status, string error, string description) =>
        Json(status, "application/json", new JsonObject { ["error"] = error, ["error_description"] = description },
            new Dictionary<string, string> { ["Cache-Control"] = "no-store" });

    /// <summary>One identical answer for every assertion failure.</summary>
    private static ArexResponse InvalidClient() => OAuthError(401, "invalid_client", "Client authentication failed.");

    private static Dictionary<string, string> ParseForm(string body)
    {
        var d = new Dictionary<string, string>();
        foreach (var pair in body.Split('&', StringSplitOptions.RemoveEmptyEntries))
        {
            var i = pair.IndexOf('=');
            var k = Uri.UnescapeDataString((i < 0 ? pair : pair[..i]).Replace('+', ' '));
            var v = i < 0 ? "" : Uri.UnescapeDataString(pair[(i + 1)..].Replace('+', ' '));
            d.TryAdd(k, v);
        }
        return d;
    }
}

/// <summary>Serves an <see cref="ArexServer"/> over HttpListener (no ASP.NET needed): used by tests and for a
/// standalone bridge. <paramref name="prefix"/> is e.g. "http://127.0.0.1:5099/arex/".</summary>
public sealed class ArexHttpListenerHost : IDisposable
{
    private readonly HttpListener _l = new();
    private readonly ArexServer _server;
    private readonly string _mount;
    private readonly Task _loop;

    public ArexHttpListenerHost(ArexServer server, string prefix)
    {
        _server = server;
        _mount = new Uri(prefix).AbsolutePath.TrimEnd('/');
        _l.Prefixes.Add(prefix);
        _l.Start();
        _loop = Task.Run(Loop);
    }

    private async Task Loop()
    {
        while (_l.IsListening)
        {
            HttpListenerContext ctx;
            try { ctx = await _l.GetContextAsync(); } catch { break; }
            try
            {
                using var ms = new MemoryStream();
                await ctx.Request.InputStream.CopyToAsync(ms);
                var headers = ctx.Request.Headers.AllKeys.Where(k => k != null)
                    .ToDictionary(k => k!, k => ctx.Request.Headers[k] ?? "");
                var raw = ctx.Request.Url!.AbsolutePath;
                var rel = raw.StartsWith(_mount) ? raw[_mount.Length..] : raw;
                var resp = _server.Handle(new ArexRequest(ctx.Request.HttpMethod, rel, headers, ms.ToArray()));
                ctx.Response.StatusCode = resp.Status;
                ctx.Response.ContentType = resp.ContentType;
                foreach (var h in resp.Headers ?? new Dictionary<string, string>()) ctx.Response.AddHeader(h.Key, h.Value);
                ctx.Response.ContentLength64 = resp.Body.Length;
                await ctx.Response.OutputStream.WriteAsync(resp.Body);
            }
            catch { try { ctx.Response.StatusCode = 500; } catch { } }
            finally { try { ctx.Response.Close(); } catch { } }
        }
    }

    public void Dispose() { try { _l.Stop(); _l.Close(); } catch { } }
}
