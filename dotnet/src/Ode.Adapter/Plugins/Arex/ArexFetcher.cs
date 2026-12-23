using System.Net;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Ode.Adapter.Ports;

namespace Ode.Adapter.Plugins.Arex;

public sealed class ArexFetcherOptions
{
    /// <summary>The bridge's ARex client id (iss = sub of the assertion).</summary>
    public string ClientId { get; set; } = Config.Settings.ArexClientId;
    /// <summary>PEM private key (RSA >= 2048 signs RS384, EC P-384 signs ES384). Never logged.</summary>
    public string? PrivateKeyPem { get; set; } = Config.Settings.ArexPrivateKey;
    /// <summary>Or pass an already loaded key (tests).</summary>
    public Jose.SigningKey? Key { get; set; }
    /// <summary>TEST ONLY: allow http and non-public addresses. Production MUST NOT.</summary>
    public bool AllowInsecureTargets { get; set; } = Config.Settings.ArexAllowInsecureTargets;
    public int MaxObjects { get; set; } = 20;
    public long MaxObjectBytes { get; set; } = 10L * 1024 * 1024;
    public long MaxTotalBytes { get; set; } = 50L * 1024 * 1024;
    public string Scope { get; set; } = ArexConst.DefaultFetchScope;
    public string AuthorizationDetailsType { get; set; } = ArexConst.DetailsType;
    public int TimeoutSeconds { get; set; } = 30;
    public int AssertionLifetimeSeconds { get; set; } = 120;
    public Func<DateTimeOffset> Clock { get; set; } = () => DateTimeOffset.UtcNow;
}

/// <summary>ARex content consumer ("arex"). Follows spec/mapping/attachments.md "Pulling" and its safety
/// rules. Report-first: gaps become findings; only positive stop signals end the pull. Only digest- and
/// size-verified bytes are ever returned. The manifest signature is NOT verified (named as a finding).</summary>
public sealed class ArexFetcher : IContentFetcher
{
    public string Name => "arex";

    private readonly ArexFetcherOptions _o;
    private readonly HttpClient _http;
    private Jose.SigningKey? _key;

    public ArexFetcher(ArexFetcherOptions? options = null)
    {
        _o = options ?? new ArexFetcherOptions();
        _key = _o.Key;
        var insecure = _o.AllowInsecureTargets;
        var handler = new SocketsHttpHandler
        {
            AllowAutoRedirect = false,          // never follow redirects
            UseProxy = false,                   // connect directly so the address check below sees the real peer
            ConnectTimeout = TimeSpan.FromSeconds(_o.TimeoutSeconds),
            ConnectCallback = async (ctx, ct) =>
            {
                // Re-check at connect time so a name that resolves differently later cannot reach a private address.
                var host = ctx.DnsEndPoint.Host;
                var addrs = IPAddress.TryParse(host, out var lit) ? new[] { lit } : await Dns.GetHostAddressesAsync(host, ct);
                if (!insecure && (addrs.Length == 0 || addrs.Any(a => !AddressGuard.IsPublic(a))))
                    throw new HttpRequestException("address is not public");
                var s = new Socket(SocketType.Stream, ProtocolType.Tcp) { NoDelay = true };
                try
                {
                    await s.ConnectAsync(new IPEndPoint(addrs[0], ctx.DnsEndPoint.Port), ct);
                    return new NetworkStream(s, ownsSocket: true);
                }
                catch { s.Dispose(); throw; }
            },
        };
        _http = new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(_o.TimeoutSeconds) };
    }

    // ------------------------------------------------------------------ public API

    public PullResult Pull(string manifestId, string arexBase, IReadOnlyList<ContentEntry> entries,
                           JsonObject? embeddedManifest = null)
    {
        var run = new Run();
        try { DoPull(run, manifestId, arexBase, entries, embeddedManifest); }
        catch (Stop s) { run.Stopped = s.Code; }
        // Entries never reached (stopped early) are reported, not silently dropped.
        foreach (var e in entries)
            if (!run.Objects.Any(o => o.EntryId == e.Id))
                run.Objects.Add(new PulledObject(e.Id, "not-pulled", null, 0, null, null));
        // Never claim verification: this bridge does not check signatures yet.
        run.Note(ArexConst.SignatureNotVerified,
            "The manifest signature was not verified: this bridge does not check signatures yet. The ARex draft defines the signing form (FHIR Canonical JSON); no key source was found in it.");
        return new PullResult(run.Stopped == null ? "complete" : "stopped", run.Stopped, run.Findings, run.Objects);
    }

    // ------------------------------------------------------------------ steps

    private void DoPull(Run run, string manifestId, string arexBase, IReadOnlyList<ContentEntry> entries, JsonObject? embedded)
    {
        if (entries.Count == 0) return;
        var baseUrl = (string.IsNullOrWhiteSpace(arexBase) ? DeriveBase(run, entries[0].Url) : arexBase).TrimEnd('/');
        run.Base = baseUrl;
        var baseUri = CheckUrl(run, baseUrl, "the sender's ARex base");

        var tokenEndpoint = Discover(run, baseUri);
        var tokenUri = CheckUrl(run, tokenEndpoint, "the token endpoint");
        if (Origin(baseUri) != Origin(tokenUri))
            throw run.StopWith(ArexConst.UnsafeUrlRefused, "The token endpoint is not on the sender's origin; refused.");
        var token = RequestToken(run, tokenEndpoint, manifestId);

        ReadPublishedManifest(run, manifestId, embedded, token);
        PullObjects(run, baseUri, manifestId, tokenEndpoint, token, entries, embedded);
    }

    private string DeriveBase(Run run, string firstUrl)
    {
        var i = firstUrl.IndexOf("/Binary/", StringComparison.Ordinal);
        if (i < 0) throw run.StopWith(ArexConst.UnsafeUrlRefused, "The content URL does not look like an ARex Binary URL.");
        return firstUrl[..i];
    }

    private string Discover(Run run, Uri baseUri)
    {
        var origin = $"{baseUri.Scheme}://{baseUri.Authority}";
        var candidates = new[] { run.Base + "/.well-known/smart-configuration", origin + "/.well-known/smart-configuration" };
        foreach (var url in candidates)
        {
            var doc = GetJson(run, url, null);
            if (doc != null && JsonX.Str(doc["token_endpoint"]) is { Length: > 0 } te)
            {
                run.AdvertisedTypes = doc["authorization_details_types_supported"] as JsonArray;
                run.AdvertisedScopes = (JsonX.Arr(doc["scopes_supported"]) ?? new JsonArray()).Select(JsonX.Str).Where(x => x != null).Select(x => x!).ToHashSet();
                return te;
            }
        }
        throw run.StopWith(ArexConst.TokenEndpointNotDiscovered,
            "No SMART discovery document with a token_endpoint was found at the ARex base or its origin.");
    }

    private string RequestToken(Run run, string tokenEndpoint, string manifestId)
    {
        var type = _o.AuthorizationDetailsType;
        var adv = run.AdvertisedTypes;
        if (adv is { Count: > 0 })
        {
            var types = adv.Select(JsonX.Str).ToList();
            if (!types.Contains(type))
            {
                var theirs = types[0] ?? type;
                run.Note(ArexConst.AuthorizationDetailsTypeAdjusted,
                    $"The sender advertises authorization_details type '{theirs}', not '{type}'; used theirs.");
                type = theirs;
            }
        }
        var uri = CheckUrl(run, tokenEndpoint, "the token endpoint");
        Resp? r = null;
        for (int attempt = 1; attempt <= 2; attempt++)
        {
            // A transport error is retried once; every attempt signs a NEW assertion (a reused one is a replay).
            var detail = new JsonArray { new JsonObject { ["type"] = type, ["manifest"] = manifestId } };
            var form = "grant_type=client_credentials"
                + "&client_assertion_type=" + Uri.EscapeDataString(ArexConst.AssertionType)
                + "&client_assertion=" + Uri.EscapeDataString(Assertion(tokenEndpoint))
                + "&scope=" + Uri.EscapeDataString(ScopeFor(run))
                + "&authorization_details=" + Uri.EscapeDataString(detail.ToJsonString());
            r = Send(HttpMethod.Post, uri, null, new StringContent(form, Encoding.UTF8, "application/x-www-form-urlencoded"), 1_000_000);
            if (r.Error == null)
            {
                if (attempt == 2)
                    run.Note(ArexConst.TokenRequestRetried,
                        "The first token request was cut off by the network and was retried once with a fresh assertion.");
                break;
            }
        }
        if (r!.Error != null)
            throw run.StopWith(ArexConst.TokenRefused, "The token request failed: " + r.Error);
        if (r.Status != 200)
            throw run.StopWith(ArexConst.TokenRefused, $"The sender refused our token request (HTTP {r.Status}).");
        string? token = null;
        try { token = JsonX.Str((JsonNode.Parse(r.Text) as JsonObject)?["access_token"]); } catch (JsonException) { }
        if (string.IsNullOrWhiteSpace(token))
            throw run.StopWith(ArexConst.TokenRefused, "The token response had no usable access_token.");
        return token;
    }

    /// <summary>system/List.rs system/Binary.r, plus DocumentReference.r / Provenance.r only if the server lists them.</summary>
    private string ScopeFor(Run run)
    {
        var scopes = _o.Scope.Split(' ', StringSplitOptions.RemoveEmptyEntries).ToList();
        foreach (var extra in new[] { "system/DocumentReference.r", "system/Provenance.r" })
            if (run.AdvertisedScopes.Contains(extra) && !scopes.Contains(extra)) scopes.Add(extra);
        return string.Join(" ", scopes);
    }

    private string Assertion(string audience)
    {
        _key ??= _o.PrivateKeyPem is { Length: > 0 } pem
            ? Jose.SigningKey.FromPem(pem)
            : throw new InvalidOperationException("no ARex signing key configured (ODE_ADAPTER_AREX_PRIVATE_KEY)");
        var now = _o.Clock().ToUnixTimeSeconds();
        return _key.SignJwt(new JsonObject
        {
            ["iss"] = _o.ClientId,
            ["sub"] = _o.ClientId,
            ["aud"] = audience,                                   // the token_endpoint, exactly
            ["iat"] = now,
            ["exp"] = now + _o.AssertionLifetimeSeconds,          // <= 2 minutes ahead (ceiling is 5)
            ["jti"] = Guid.NewGuid().ToString("N"),
        });
    }

    private void ReadPublishedManifest(Run run, string manifestId, JsonObject? embedded, string token)
    {
        var url = run.Base + "/List/" + Uri.EscapeDataString(manifestId);
        var published = GetJson(run, url, token) as JsonObject;
        if (published == null)
        {
            run.Note(ArexConst.PublishedManifestUnavailable,
                "The published manifest could not be read; continued with the embedded copy.");
            return;
        }
        var facts = ManifestFacts.Of(published);
        if (facts.Status != "current")
        {
            run.Note(ArexConst.ManifestNotCurrent, $"The published manifest's status is '{facts.Status}', not 'current'.");
            throw run.StopWith(ArexConst.ManifestNotCurrent, "The published manifest is not current; nothing was pulled.");
        }
        if (embedded != null)
        {
            var emb = ManifestFacts.Of(embedded);
            if (emb.Expires is { } ex && DateTimeOffset.TryParse(ex, out var exd) && exd <= _o.Clock())
                run.Note(ArexConst.ManifestExpiredPerPayload, "The embedded manifest's arex-expires has passed.");
            if (!facts.SameAs(emb))
                run.Note(ArexConst.PublishedManifestDiffers,
                    "The published manifest differs from the embedded copy (entries, expiry or requesting organization); the published one is authoritative.");
        }
    }

    private void PullObjects(Run run, Uri baseUri, string manifestId, string tokenEndpoint, string token0,
                             IReadOnlyList<ContentEntry> entries, JsonObject? embedded)
    {
        var token = token0;
        long total = 0;
        int count = 0;
        var listed = embedded == null ? null : ManifestFacts.Of(embedded).Entries;
        foreach (var e in entries)
        {
            if (++count > _o.MaxObjects)
            {
                run.Note(ArexConst.ObjectLimit, $"More than {_o.MaxObjects} objects; the rest were skipped.");
                break;
            }
            if (listed != null && !IsListed(listed, e.Id))
            {
                run.Note(ArexConst.EntryNotInAManifest, $"{e.Id} is not listed by the manifest; not pulled.");
                run.Objects.Add(new PulledObject(e.Id, "not-pulled", null, 0, null, null));
                continue;
            }
            if (string.IsNullOrWhiteSpace(e.Url) || string.IsNullOrWhiteSpace(e.Sha256) || e.Size < 0)
            {
                run.Note(ArexConst.EntryIncomplete, $"{e.Id} lacks a url, a size or a SHA-256; not pulled.");
                run.Objects.Add(new PulledObject(e.Id, "not-pulled", null, 0, null, null));
                continue;
            }
            Uri? objUri = null;
            try
            {
                objUri = CheckUrlThrow(e.Url);
                if (!e.Url.StartsWith(run.Base + "/Binary/", StringComparison.Ordinal))
                    throw new UrlRefused(ArexConst.UnsafeUrlRefused, "the object URL is not under the sender's ARex base");
                if (Origin(objUri) != Origin(baseUri))
                    throw new UrlRefused(ArexConst.UnsafeUrlRefused, "the object URL is not on the sender's origin");
            }
            catch (UrlRefused u)
            {
                run.Note(u.Code, $"{e.Id}: {u.Message}");
                run.Objects.Add(new PulledObject(e.Id, "refused", null, 0, null, null));
                continue;
            }
            if (e.Size > _o.MaxObjectBytes || total + e.Size > _o.MaxTotalBytes)
            {
                run.Note(ArexConst.ObjectTooLarge, $"{e.Id} declares {e.Size} bytes, over the limit.");
                run.Objects.Add(new PulledObject(e.Id, "too-large", null, 0, null, null));
                continue;
            }
            var r = FetchObject(objUri, e, token);
            if (r.Status == 401)   // the short-lived token may have run out: one fresh token, once
            {
                token = RequestToken(run, tokenEndpoint, manifestId);
                r = FetchObject(objUri, e, token);
            }
            var obj = Judge(run, e, r);
            run.Objects.Add(obj);
            if (obj.Status == "saved") total += obj.Size;
        }
    }

    private static bool IsListed(IReadOnlyCollection<string> listed, string id) =>
        listed.Contains("DocumentReference/" + id) || listed.Contains(id) || listed.Any(l => l.EndsWith("/" + id, StringComparison.Ordinal));

    private Resp FetchObject(Uri uri, ContentEntry e, string token)
    {
        var limit = Math.Min(_o.MaxObjectBytes, e.Size + 1);   // one byte over the declared size proves a mismatch
        return Send(HttpMethod.Get, uri, (token, e.ContentType ?? "*/*"), null, limit);
    }

    private PulledObject Judge(Run run, ContentEntry e, Resp r)
    {
        if (r.Error != null)
        {
            run.Note(ArexConst.TransferError, $"{e.Id}: {r.Error}");
            return new PulledObject(e.Id, "error", null, 0, null, null);
        }
        if (r.Status != 200) return new PulledObject(e.Id, "http-" + r.Status, null, 0, null, null);
        var actual = Convert.ToHexString(SHA256.HashData(r.Bytes)).ToLowerInvariant();
        if (r.Bytes.Length != e.Size)
        {
            run.Note(ArexConst.SizeMismatch,
                $"{e.Id}: declared {e.Size} bytes, received {r.Bytes.Length}{(r.Truncated ? " or more" : "")}.");
            return new PulledObject(e.Id, "size-mismatch", null, r.Bytes.Length, actual, null);
        }
        if (!actual.Equals(e.Sha256!.Trim(), StringComparison.OrdinalIgnoreCase))
        {
            run.Note(ArexConst.DigestMismatch, $"{e.Id}: the SHA-256 does not match the entry. Not saved.");
            return new PulledObject(e.Id, "digest-mismatch", null, r.Bytes.Length, actual, null);   // bytes withheld
        }
        var real = ContentSniffer.Sniff(r.Bytes, e.ContentType);
        var declared = e.ContentType?.Split(';')[0].Trim().ToLowerInvariant();
        if (real == null)
            run.Note(ArexConst.AttachmentKindNotRecognised,
                $"{e.Id} declares '{e.ContentType}'; its bytes are not a JPEG, PNG, PDF or plain text.");
        else if (declared != null && declared != real)
            run.Note(ArexConst.ContentTypeMismatch,
                $"{e.Id} declares '{e.ContentType}' but its bytes are {real}. Handle it as {real}.");
        return new PulledObject(e.Id, "saved", real ?? "application/octet-stream", r.Bytes.Length, actual, r.Bytes);
    }

    // ------------------------------------------------------------------ safety + HTTP

    private sealed class UrlRefused : Exception
    {
        public string Code { get; }
        public UrlRefused(string code, string msg) : base(msg) { Code = code; }
    }

    private Uri CheckUrlThrow(string url)
    {
        if (!Uri.TryCreate(url, UriKind.Absolute, out var u))
            throw new UrlRefused(ArexConst.UnsafeUrlRefused, "not an absolute URL");
        if (u.Scheme != "https" && !(_o.AllowInsecureTargets && u.Scheme == "http"))
            throw new UrlRefused(ArexConst.UnsafeUrlRefused, "the URL is not https");
        if (!string.IsNullOrEmpty(u.UserInfo))
            throw new UrlRefused(ArexConst.UnsafeUrlRefused, "the URL carries credentials");
        if (_o.AllowInsecureTargets) return u;
        IPAddress[] addrs;
        if (IPAddress.TryParse(u.Host.Trim('[', ']'), out var lit)) addrs = new[] { lit };
        else
        {
            try { addrs = Dns.GetHostAddresses(u.Host); }
            catch (SocketException) { throw new UrlRefused(ArexConst.HostNotFound, "the host name does not resolve"); }
            if (addrs.Length == 0) throw new UrlRefused(ArexConst.HostNotFound, "the host name does not resolve");
        }
        if (addrs.Any(a => !AddressGuard.IsPublic(a)))
            throw new UrlRefused(ArexConst.UnsafeUrlRefused, "the host is not a public address");
        return u;
    }

    private Uri CheckUrl(Run run, string url, string what)
    {
        try { return CheckUrlThrow(url); }
        catch (UrlRefused u) { throw run.StopWith(u.Code, $"Refused {what}: {u.Message}."); }
    }

    private static string Origin(Uri u) =>
        $"{u.Scheme.ToLowerInvariant()}://{u.Host.ToLowerInvariant()}:{u.Port}";

    private JsonNode? GetJson(Run run, string url, string? token)
    {
        var uri = CheckUrl(run, url, "a URL to read");
        var r = Send(HttpMethod.Get, uri, token == null ? null : (token, "application/fhir+json, application/json"), null, 2_000_000);
        if (r.Error != null || r.Status != 200) return null;
        try { return JsonNode.Parse(r.Text); } catch (JsonException) { return null; }
    }

    private sealed class Resp
    {
        public int Status;
        public string? Error;
        public byte[] Bytes = Array.Empty<byte>();
        public string Text => Encoding.UTF8.GetString(Bytes);
        public bool Truncated;
    }

    /// <summary>One request, at most <paramref name="limit"/> body bytes read. Never follows redirects.</summary>
    private Resp Send(HttpMethod method, Uri uri, (string token, string accept)? auth, HttpContent? content, long limit)
    {
        var resp = new Resp();
        try
        {
            using var req = new HttpRequestMessage(method, uri) { Content = content };
            req.Headers.Accept.TryParseAdd(auth?.accept ?? "application/fhir+json, application/json");
            if (auth != null) req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", auth.Value.token);
            using var r = _http.Send(req, HttpCompletionOption.ResponseHeadersRead);
            resp.Status = (int)r.StatusCode;
            using var s = r.Content.ReadAsStream();
            using var ms = new MemoryStream();
            var buf = new byte[16 * 1024];
            int n;
            while ((n = s.Read(buf, 0, (int)Math.Min(buf.Length, limit - ms.Length + 1))) > 0)
            {
                ms.Write(buf, 0, n);
                if (ms.Length > limit) { resp.Truncated = true; break; }
            }
            resp.Bytes = ms.ToArray();
            if (resp.Truncated) resp.Bytes = resp.Bytes[..(int)Math.Min(resp.Bytes.Length, limit)];
        }
        catch (Exception e) when (e is HttpRequestException or TaskCanceledException or IOException or OperationCanceledException)
        {
            // Class name only: never echo headers (the bearer token) or the request.
            resp.Error = e.GetType().Name;
        }
        return resp;
    }

    // ------------------------------------------------------------------ per-pull state

    private sealed class Stop : Exception
    {
        public string Code { get; }
        public Stop(string code, string msg) : base(msg) { Code = code; }
    }

    private sealed class Run
    {
        public List<Finding> Findings { get; } = new();
        public List<PulledObject> Objects { get; } = new();
        public string? Stopped;
        public string Base = "";
        public JsonArray? AdvertisedTypes;
        public HashSet<string> AdvertisedScopes = new();

        public void Note(string code, string message)
        {
            if (!Findings.Any(f => f.Code == code && f.Message == message)) Findings.Add(new Finding(code, message));
        }

        public Stop StopWith(string code, string message)
        {
            if (!Findings.Any(f => f.Code == code)) Note(code, message);
            return new Stop(code, message);
        }
    }
}

/// <summary>The few manifest facts a consumer acts on (status, expiry, requesting organization, entries).</summary>
public sealed record ManifestFacts(string? Status, string? Expires, string? RequestingOrganization,
                                   string? BusinessIdentifier, IReadOnlySet<string> Entries)
{
    public static ManifestFacts Of(JsonObject m)
    {
        string? expires = null, org = null, business = null;
        foreach (var ext in JsonX.Arr(m["extension"]) ?? new JsonArray())
        {
            var url = JsonX.Str(ext?["url"]) ?? "";
            if (url.EndsWith("arex-expires")) expires = JsonX.Str(ext?["valueInstant"]);
            else if (url.EndsWith("arex-transaction-context"))
                foreach (var part in JsonX.Arr(ext?["extension"]) ?? new JsonArray())
                {
                    var name = JsonX.Str(part?["url"]);
                    if (name == "requestingOrganization") org = NormalizeRef(JsonX.Str(part?["valueReference"]?["reference"]));
                    else if (name == "businessIdentifier" && business == null)
                        business = (JsonX.Str(part?["valueIdentifier"]?["system"]) ?? "") + "|" + (JsonX.Str(part?["valueIdentifier"]?["value"]) ?? "");
                }
        }
        var entries = new SortedSet<string>(StringComparer.Ordinal);
        foreach (var e in JsonX.Arr(m["entry"]) ?? new JsonArray())
            if (NormalizeRef(JsonX.Str(e?["item"]?["reference"])) is { } r) entries.Add(r);
        return new ManifestFacts(JsonX.Str(m["status"]), expires, org, business, entries);
    }

    public bool SameAs(ManifestFacts o) =>
        Expires == o.Expires && RequestingOrganization == o.RequestingOrganization && Entries.SetEquals(o.Entries);

    /// <summary>"Type/id" for a relative or absolute literal reference (drops host, query and /_history/n).</summary>
    public static string? NormalizeRef(string? reference)
    {
        if (reference == null) return null;
        var r = reference.Trim();
        var q = r.IndexOf('?');
        if (q >= 0) r = r[..q];
        if (r.StartsWith("urn:")) return r;
        var m = System.Text.RegularExpressions.Regex.Match(r, @"(?:^|/)([A-Z][A-Za-z]+)/([A-Za-z0-9\-.]{1,64})(?:/_history/[^/]+)?$");
        return m.Success ? m.Groups[1].Value + "/" + m.Groups[2].Value : r;
    }
}
