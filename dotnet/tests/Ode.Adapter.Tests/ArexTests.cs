using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using Ode.Adapter;
using Ode.Adapter.Plugins;
using Ode.Adapter.Plugins.Arex;
using Ode.Adapter.Ports;

// Tests for ARex (fetcher + publisher/server) and the ohia-test-server backend. Everything runs in process on
// 127.0.0.1; no real host, no real token. Called from Program.cs with its Check function.
static class ArexTests
{
    // ---------------------------------------------------------------- tiny in-process HTTP server

    public sealed record Reply(int Status, string ContentType, byte[] Body, Dictionary<string, string>? Headers = null);
    public sealed record Seen(string Method, string Path, string Query, Dictionary<string, string> Headers, byte[] Body);

    public sealed class MiniServer : IDisposable
    {
        private readonly HttpListener _l = new();
        public readonly List<Seen> Requests = new();
        public int Port { get; }
        public string Base => $"http://127.0.0.1:{Port}";
        private readonly Func<Seen, Reply> _handler;

        public MiniServer(Func<Seen, Reply> handler, int? port = null)
        {
            Port = port ?? FreePort();
            _handler = handler;
            _l.Prefixes.Add($"http://127.0.0.1:{Port}/");
            _l.Start();
            System.Threading.Tasks.Task.Run(Loop);
        }

        public static int FreePort()
        {
            var t = new TcpListener(IPAddress.Loopback, 0);
            t.Start();
            var p = ((IPEndPoint)t.LocalEndpoint).Port;
            t.Stop();
            return p;
        }

        private async System.Threading.Tasks.Task Loop()
        {
            while (_l.IsListening)
            {
                HttpListenerContext ctx;
                try { ctx = await _l.GetContextAsync(); } catch { break; }
                try
                {
                    using var ms = new MemoryStream();
                    await ctx.Request.InputStream.CopyToAsync(ms);
                    var hs = ctx.Request.Headers.AllKeys.Where(k => k != null).ToDictionary(k => k!, k => ctx.Request.Headers[k] ?? "");
                    var seen = new Seen(ctx.Request.HttpMethod, ctx.Request.Url!.AbsolutePath, ctx.Request.Url.Query, hs, ms.ToArray());
                    lock (Requests) Requests.Add(seen);
                    var r = _handler(seen);
                    ctx.Response.StatusCode = r.Status;
                    ctx.Response.ContentType = r.ContentType;
                    foreach (var h in r.Headers ?? new()) ctx.Response.AddHeader(h.Key, h.Value);
                    ctx.Response.ContentLength64 = r.Body.Length;
                    await ctx.Response.OutputStream.WriteAsync(r.Body);
                }
                catch { try { ctx.Response.StatusCode = 500; } catch { } }
                finally { try { ctx.Response.Close(); } catch { } }
            }
        }

        public int Count(Func<Seen, bool> f) { lock (Requests) return Requests.Count(f); }
        public void Dispose() { try { _l.Stop(); _l.Close(); } catch { } }
    }

    static Reply J(int status, JsonNode body, Dictionary<string, string>? h = null) =>
        new(status, "application/json", Encoding.UTF8.GetBytes(body.ToJsonString()), h);

    static byte[] Jpeg(int n) => new byte[] { 0xFF, 0xD8, 0xFF, 0xE0 }.Concat(Enumerable.Range(0, n).Select(i => (byte)(i * 7))).ToArray();
    static byte[] Pdf() => Encoding.ASCII.GetBytes("%PDF-1.4\n%fake\n");
    static string Sha(byte[] b) => Convert.ToHexString(SHA256.HashData(b)).ToLowerInvariant();

    static string PostToken(ArexServer s, string assertion, string manifest, out int status) =>
        PostToken(s, assertion, manifest, "arex-manifest", out status);

    static string PostToken(ArexServer s, string assertion, string manifest, string type, out int status) =>
        PostToken(s, assertion, manifest, type, "system/List.rs system/Binary.r", out status);

    static string PostToken(ArexServer s, string assertion, string manifest, string type, string scope, out int status)
    {
        var detail = new JsonArray { new JsonObject { ["type"] = type, ["manifest"] = manifest } }.ToJsonString();
        var form = "grant_type=client_credentials&client_assertion_type=" + Uri.EscapeDataString(ArexConst.AssertionType)
            + "&client_assertion=" + Uri.EscapeDataString(assertion) + "&scope=" + Uri.EscapeDataString(scope)
            + "&authorization_details=" + Uri.EscapeDataString(detail);
        var r = s.Handle(new ArexRequest("POST", "/auth/token", new Dictionary<string, string>(), Encoding.UTF8.GetBytes(form)));
        status = r.Status;
        return Encoding.UTF8.GetString(r.Body);
    }

    static JsonObject Claims(string iss, string aud, long expOffset, string? jti = null, string? sub = null) => new()
    {
        ["iss"] = iss, ["sub"] = sub ?? iss, ["aud"] = aud,
        ["exp"] = DateTimeOffset.UtcNow.ToUnixTimeSeconds() + expOffset, ["jti"] = jti ?? Guid.NewGuid().ToString("N"),
    };

    static ArexResponse Get(ArexServer s, string path, string? token = null, string? range = null, string? accept = null)
    {
        var h = new Dictionary<string, string>();
        if (token != null) h["Authorization"] = "Bearer " + token;
        if (range != null) h["Range"] = range;
        if (accept != null) h["Accept"] = accept;
        return s.Handle(new ArexRequest("GET", path, h, Array.Empty<byte>()));
    }

    // ---------------------------------------------------------------- the tests

    public static void Run(Action<string, bool> check)
    {
        SnifferAndGuard(check);
        PublisherAndServer(check);
        FetcherAgainstRealServer(check);
        FetcherAgainstFakeServer(check);
        Backend(check);
    }

    static void SnifferAndGuard(Action<string, bool> check)
    {
        check("sniff: JPEG", ContentSniffer.Sniff(Jpeg(5), "image/png") == "image/jpeg");
        check("sniff: PNG", ContentSniffer.Sniff(new byte[] { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 1 }, null) == "image/png");
        check("sniff: PDF", ContentSniffer.Sniff(Pdf(), "image/jpeg") == "application/pdf");
        check("sniff: declared plain text accepted", ContentSniffer.Sniff(Encoding.UTF8.GetBytes("hello\n"), "text/plain; charset=utf-8") == "text/plain");
        check("sniff: HTML declared as text is not trusted by name alone (control bytes refused)", ContentSniffer.Sniff(new byte[] { 0x01, 0x02 }, "text/plain") == null);
        check("sniff: unknown bytes -> null", ContentSniffer.Sniff(Encoding.ASCII.GetBytes("<html>"), "image/jpeg") == null);
        foreach (var (ip, pub) in new[] { ("127.0.0.1", false), ("10.1.2.3", false), ("172.16.0.9", false), ("192.168.1.1", false),
                     ("169.254.1.1", false), ("100.64.0.1", false), ("::1", false), ("fc00::1", false), ("fe80::1", false),
                     ("::ffff:10.0.0.1", false), ("8.8.8.8", true), ("2606:4700::1111", true) })
            check($"address guard {ip} public={pub}", AddressGuard.IsPublic(IPAddress.Parse(ip)) == pub);
    }

    static (ArexServer server, Jose.SigningKey clientKey, ArexClientRegistry reg, Func<DateTimeOffset> clockGet, Action<TimeSpan> advance)
        NewServer(string baseUrl = "https://<bridge-host>")
    {
        var serverKey = Jose.SigningKey.GenerateRsa();
        var clientKey = Jose.SigningKey.GenerateRsa();
        var reg = new ArexClientRegistry();
        reg.Register("test-receiver", new[] { "Organization/org-a" }, clientKey.PublicJwks());
        var offset = TimeSpan.Zero;
        Func<DateTimeOffset> clock = () => DateTimeOffset.UtcNow + offset;
        var server = new ArexServer(baseUrl, serverKey, reg, 30, clock);
        return (server, clientKey, reg, clock, d => offset += d);
    }

    static void PublisherAndServer(Action<string, bool> check)
    {
        var (srv, ck, reg, clock, advance) = NewServer();
        var jpeg = Jpeg(40);
        var pub = srv.Publish("REF-ARX-1", "Organization/org-a", "test-receiver",
            new[] { new ContentObject(jpeg, "image/jpeg", "photo.jpg"), new ContentObject(Pdf(), "application/pdf", "note.pdf") });
        var manifestId = JsonX.Str(pub.Manifest["id"])!;
        var facts = ManifestFacts.Of(pub.Manifest);
        check("publish: manifest status current + profile", facts.Status == "current"
            && JsonX.Str(JsonX.Arr(pub.Manifest["meta"]!["profile"])![0]) == ArexConst.ProfileManifest);
        check("publish: arex-expires about 30 days ahead", DateTimeOffset.Parse(facts.Expires!) > DateTimeOffset.UtcNow.AddDays(29));
        check("publish: requesting org + referral id", facts.RequestingOrganization == "Organization/org-a"
            && facts.BusinessIdentifier == "urn:ohia:referral-id|REF-ARX-1");
        check("publish: two content entries listed", pub.Entries.Count == 2 && facts.Entries.Count == 2);
        var att = pub.Entries[0]["content"]![0]!["attachment"]!;
        check("publish: entry url under bridge base + size + digest",
            JsonX.Str(att["url"])!.StartsWith("https://<bridge-host>/arex/Binary/") && (int)att["size"]! == jpeg.Length
            && JsonX.Str(att["extension"]![0]!["extension"]![1]!["valueString"]) == Sha(jpeg));
        check("publish: entry profile", JsonX.Str(pub.Entries[0]["meta"]!["profile"]![0]) == ArexConst.ProfileContentEntry);

        // HTTP face
        var d = JsonNode.Parse(Encoding.UTF8.GetString(Get(srv, "/.well-known/smart-configuration").Body))!;
        check("smart-configuration: token endpoint + algs + type",
            JsonX.Str(d["token_endpoint"]) == "https://<bridge-host>/arex/auth/token"
            && JsonX.Str(d["token_endpoint_auth_signing_alg_values_supported"]![0]) == "RS384"
            && JsonX.Str(d["authorization_details_types_supported"]![0]) == "arex-manifest"
            && JsonX.Str(d["token_endpoint_auth_methods_supported"]![0]) == "private_key_jwt");
        var jwksResp = Get(srv, "/jwks.json");
        var jwksText = Encoding.UTF8.GetString(jwksResp.Body);
        check("jwks.json: public only (no private members)", jwksResp.ContentType == "application/jwk-set+json"
            && !jwksText.Contains("\"d\"") && !jwksText.Contains("\"p\"") && !jwksText.Contains("\"q\""));

        var aud = srv.TokenEndpoint;
        var tokBody = PostToken(srv, ck.SignJwt(Claims("test-receiver", aud, 120)), manifestId, out var st);
        var tok = JsonNode.Parse(tokBody)!;
        check("token: 200, one manifest, 300 s", st == 200 && (int)tok["expires_in"]! == 300
            && JsonX.Str(tok["authorization_details"]![0]!["manifest"]) == manifestId);
        var access = JsonX.Str(tok["access_token"])!;
        check("List with token = manifest", JsonX.Str(JsonNode.Parse(Encoding.UTF8.GetString(Get(srv, "/List/" + manifestId, access).Body))!["id"]) == manifestId);
        check("List without token = 401", Get(srv, "/List/" + manifestId).Status == 401);
        check("List other manifest = 404 (never 403)", Get(srv, "/List/nope", access).Status == 404);
        var binId = JsonX.Str(pub.Entries[0]["id"])!;
        var bin = Get(srv, "/Binary/" + binId, access);
        check("Binary = raw bytes, declared type", bin.Status == 200 && bin.ContentType == "image/jpeg" && bin.Body.SequenceEqual(jpeg));
        var rg = Get(srv, "/Binary/" + binId, access, range: "bytes=0-3");
        check("Binary Range 206 + Content-Range", rg.Status == 206 && rg.Body.Length == 4 && rg.Headers!["Content-Range"] == $"bytes 0-3/{jpeg.Length}");
        check("Binary suffix range", Get(srv, "/Binary/" + binId, access, range: "bytes=-2").Body.SequenceEqual(jpeg.TakeLast(2)));
        check("Binary bad range 416", Get(srv, "/Binary/" + binId, access, range: "bytes=9999-").Status == 416);
        check("Binary Accept fhir+json = Binary resource", JsonX.Str(JsonNode.Parse(Encoding.UTF8.GetString(Get(srv, "/Binary/" + binId, access, accept: "application/fhir+json").Body))!["resourceType"]) == "Binary");
        check("Binary unknown id = 404", Get(srv, "/Binary/other", access).Status == 404);

        // a token opens only its own manifest and content
        var pub2 = srv.Publish("REF-ARX-2", "Organization/org-a", "test-receiver", new[] { new ContentObject(Jpeg(3), "image/jpeg", "b.jpg") });
        check("token for manifest 1 cannot read manifest 2 (404)", Get(srv, "/List/" + JsonX.Str(pub2.Manifest["id"]), access).Status == 404);
        check("token for manifest 1 cannot read manifest 2 binary (404)", Get(srv, "/Binary/" + JsonX.Str(pub2.Entries[0]["id"]), access).Status == 404);

        // assertion failures: every one is the SAME 401 invalid_client
        var bad = new List<(string, string)>();
        string Tok(string a) => PostToken(srv, a, manifestId, out _);
        int Stat(string a) { PostToken(srv, a, manifestId, out var s); return s; }
        var wrongAud = ck.SignJwt(Claims("test-receiver", "https://other.example/arex/auth/token", 120));
        bad.Add(("wrong audience", wrongAud));
        bad.Add(("iss != sub", ck.SignJwt(Claims("test-receiver", aud, 120, sub: "someone-else"))));
        bad.Add(("unknown client", ck.SignJwt(Claims("nobody", aud, 120))));
        bad.Add(("exp 6 minutes ahead", ck.SignJwt(Claims("test-receiver", aud, 360))));
        bad.Add(("expired", ck.SignJwt(Claims("test-receiver", aud, -300))));
        bad.Add(("no jti", ck.SignJwt(new JsonObject { ["iss"] = "test-receiver", ["sub"] = "test-receiver", ["aud"] = aud, ["exp"] = DateTimeOffset.UtcNow.ToUnixTimeSeconds() + 60 })));
        using var stranger = Jose.SigningKey.GenerateRsa(kid: ck.Kid);
        bad.Add(("signed with a different key", stranger.SignJwt(Claims("test-receiver", aud, 120))));
        using var weak = Jose.SigningKey.GenerateRsa(1024);
        var weakReg = new ArexClientRegistry();
        weakReg.Register("weak", new[] { "Organization/org-a" }, weak.PublicJwks());
        bad.Add(("garbage", "a.b.c"));
        bad.Add(("empty", "x"));
        var p = wrongAud.Split('.');
        bad.Add(("alg none", Jose.B64(Encoding.UTF8.GetBytes("{\"alg\":\"none\"}")) + "." + p[1] + "."));
        bad.Add(("alg HS256 header", Jose.B64(Encoding.UTF8.GetBytes("{\"alg\":\"HS256\",\"kid\":\"" + ck.Kid + "\"}")) + "." + Jose.B64(Encoding.UTF8.GetBytes(Claims("test-receiver", aud, 60).ToJsonString())) + "." + p[2]));
        var bodies = bad.Select(b => (b.Item1, Tok(b.Item2), Stat(b.Item2))).ToList();
        foreach (var (name, body, s) in bodies)
            check($"assertion refused ({name}): 401 invalid_client", s == 401 && body.Contains("invalid_client"));
        check("every assertion failure answers byte-identically", bodies.Select(b => b.Item2).Distinct().Count() == 1);

        PostToken(srv, ck.SignJwt(Claims("test-receiver", aud, 120)), manifestId, "arex-manifest", "system/List.r system/Binary.r", out var listR);
        check("scope system/List.r accepted", listR == 200);
        PostToken(srv, ck.SignJwt(Claims("test-receiver", aud, 120)), manifestId, "arex-manifest", "system/Provenance.r", out var provScope);
        check("unlisted scope refused (400)", provScope == 400);
        var nowS = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        PostToken(srv, ck.SignJwt(new JsonObject { ["iss"] = "test-receiver", ["sub"] = "test-receiver", ["aud"] = aud, ["exp"] = nowS - 10, ["jti"] = "skew-exp" }), manifestId, out var skewExp);
        check("exp 10 s in the past tolerated (30 s skew)", skewExp == 200);
        PostToken(srv, ck.SignJwt(new JsonObject { ["iss"] = "test-receiver", ["sub"] = "test-receiver", ["aud"] = aud, ["exp"] = nowS + 120, ["nbf"] = nowS + 20, ["jti"] = "skew-nbf" }), manifestId, out var skewNbf);
        check("nbf 20 s ahead tolerated", skewNbf == 200);
        PostToken(srv, ck.SignJwt(new JsonObject { ["iss"] = "test-receiver", ["sub"] = "test-receiver", ["aud"] = aud, ["exp"] = nowS + 120, ["nbf"] = nowS + 90, ["jti"] = "bad-nbf" }), manifestId, out var badNbf);
        check("nbf 90 s ahead refused (401)", badNbf == 401);

        var replay = ck.SignJwt(Claims("test-receiver", aud, 120, jti: "same-jti"));
        PostToken(srv, replay, manifestId, out var first);
        PostToken(srv, replay, manifestId, out var second);
        check("jti single use: first 200, replay 401", first == 200 && second == 401);

        using var weakSrvKey = Jose.SigningKey.GenerateRsa();
        var weakSrv = new ArexServer("https://<bridge-host>", weakSrvKey, weakReg, 30);
        var wp = weakSrv.Publish("R", "Organization/org-a", "weak", new[] { new ContentObject(Jpeg(1), "image/jpeg", "x") });
        PostToken(weakSrv, weak.SignJwt(Claims("weak", weakSrv.TokenEndpoint, 120)), JsonX.Str(wp.Manifest["id"])!, out var weakStatus);
        check("RSA key under 2048 bits refused", weakStatus == 401);

        using var ecKey = Jose.SigningKey.GenerateEc();
        reg.Register("ec-receiver", new[] { "Organization/org-a" }, ecKey.PublicJwks());
        var ecManifest = srv.Publish("REF-EC", "Organization/org-a", "ec-receiver", new[] { new ContentObject(Jpeg(2), "image/jpeg", "e.jpg") });
        PostToken(srv, ecKey.SignJwt(Claims("ec-receiver", aud, 120)), JsonX.Str(ecManifest.Manifest["id"])!, out var ecStatus);
        check("ES384 assertion accepted", ecStatus == 200);

        // authorization_details: exactly one arex-manifest
        PostToken(srv, ck.SignJwt(Claims("test-receiver", aud, 120)), manifestId, "other-type", out var wrongType);
        check("authorization_details wrong type = 400", wrongType == 400);
        PostToken(srv, ck.SignJwt(Claims("test-receiver", aud, 120)), "unknown-manifest", out var unknownM);
        check("unknown manifest = 400 invalid_grant", unknownM == 400);
        // a client that is not the manifest's receiver gets the same answer
        reg.Register("other-client", new[] { "Organization/org-a" }, ecKey.PublicJwks());
        PostToken(srv, ecKey.SignJwt(Claims("other-client", aud, 120)), manifestId, out var notMine);
        check("manifest published for another client = 400 invalid_grant", notMine == 400);

        // retract and expiry end retrieval whatever the token says
        srv.Retract(manifestId);
        check("retracted: List 404 with a valid token", Get(srv, "/List/" + manifestId, access).Status == 404);
        check("retracted: Binary 404 with a valid token", Get(srv, "/Binary/" + binId, access).Status == 404);
        var t2 = JsonNode.Parse(PostToken(srv, ck.SignJwt(Claims("test-receiver", aud, 120)), JsonX.Str(pub2.Manifest["id"])!, out _))!;
        var access2 = JsonX.Str(t2["access_token"])!;
        check("second manifest readable before the clock moves", Get(srv, "/List/" + JsonX.Str(pub2.Manifest["id"]), access2).Status == 200);
        advance(TimeSpan.FromSeconds(301));
        check("token dies after 300 s (401)", Get(srv, "/List/" + JsonX.Str(pub2.Manifest["id"]), access2).Status == 401);
        advance(TimeSpan.FromDays(31));
        var t3 = PostToken(srv, ck.SignJwt(new JsonObject { ["iss"] = "test-receiver", ["sub"] = "test-receiver", ["aud"] = aud,
            ["exp"] = (clock()).ToUnixTimeSeconds() + 120, ["jti"] = "late" }), JsonX.Str(pub2.Manifest["id"])!, out var lateStatus);
        check("expired manifest: no token (400)", lateStatus == 400);
    }

    static void FetcherAgainstRealServer(Action<string, bool> check)
    {
        using var clientKey = Jose.SigningKey.GenerateRsa();
        using var serverKey = Jose.SigningKey.GenerateRsa();
        var port = MiniServer.FreePort();
        var reg = new ArexClientRegistry();
        reg.Register("bridge-client", new[] { "Organization/org-a" }, clientKey.PublicJwks());
        var server = new ArexServer($"http://127.0.0.1:{port}", serverKey, reg);
        using var host = new ArexHttpListenerHost(server, $"http://127.0.0.1:{port}/arex/");

        var jpeg = Jpeg(100);
        var pdf = Pdf();
        var pub = server.Publish("REF-RT", "Organization/org-a", "bridge-client",
            new[] { new ContentObject(jpeg, "image/jpeg", "p.jpg"), new ContentObject(pdf, "application/pdf", "n.pdf") });
        var manifestId = JsonX.Str(pub.Manifest["id"])!;
        var entries = pub.Entries.Select(Entry).ToList();

        var fetcher = new ArexFetcher(new ArexFetcherOptions { ClientId = "bridge-client", Key = clientKey, AllowInsecureTargets = true });
        var r = fetcher.Pull(manifestId, $"http://127.0.0.1:{port}/arex", entries, pub.Manifest);
        check("round trip: complete", r.State == "complete" && r.StoppedBecause == null);
        check("round trip: both saved with verified bytes", r.Objects.Count == 2 && r.Objects.All(o => o.Status == "saved")
            && r.Objects[0].Bytes!.SequenceEqual(jpeg) && r.Objects[1].Bytes!.SequenceEqual(pdf));
        check("round trip: types classified from bytes", r.Objects[0].ContentType == "image/jpeg" && r.Objects[1].ContentType == "application/pdf");
        check("round trip: SIGNATURE_NOT_VERIFIED named, never claimed verified", r.Findings.Any(f => f.Code == "SIGNATURE_NOT_VERIFIED"));
        check("round trip: no spurious findings", r.Findings.All(f => f.Code == "SIGNATURE_NOT_VERIFIED"));

        // wrong audience at the server end: the client registered under a different key is refused
        using var otherKey = Jose.SigningKey.GenerateRsa();
        var bad = new ArexFetcher(new ArexFetcherOptions { ClientId = "bridge-client", Key = otherKey, AllowInsecureTargets = true });
        var rb = bad.Pull(manifestId, $"http://127.0.0.1:{port}/arex", entries, pub.Manifest);
        check("bad assertion: stopped TOKEN_REFUSED, nothing saved", rb.State == "stopped" && rb.StoppedBecause == "TOKEN_REFUSED"
            && rb.Objects.All(o => o.Bytes == null && o.Status == "not-pulled"));
        var unknown = new ArexFetcher(new ArexFetcherOptions { ClientId = "stranger", Key = clientKey, AllowInsecureTargets = true });
        check("unregistered client id: TOKEN_REFUSED", unknown.Pull(manifestId, $"http://127.0.0.1:{port}/arex", entries).StoppedBecause == "TOKEN_REFUSED");

        // entry not listed by the manifest is not pulled
        var stray = new ContentEntry("stray-entry", entries[0].Url, "image/jpeg", jpeg.Length, Sha(jpeg));
        var rs = fetcher.Pull(manifestId, $"http://127.0.0.1:{port}/arex", entries.Append(stray).ToList(), pub.Manifest);
        check("entry no manifest lists: ENTRY_NOT_IN_A_MANIFEST, not pulled", rs.Findings.Any(f => f.Code == "ENTRY_NOT_IN_A_MANIFEST")
            && rs.Objects.First(o => o.EntryId == "stray-entry").Status == "not-pulled");

        // an embedded manifest that differs from the published one
        var embedded = JsonX.Clone(pub.Manifest);
        ((JsonArray)embedded["entry"]!).RemoveAt(1);
        var rd = fetcher.Pull(manifestId, $"http://127.0.0.1:{port}/arex", entries, embedded);
        check("embedded copy differs: PUBLISHED_MANIFEST_DIFFERS", rd.Findings.Any(f => f.Code == "PUBLISHED_MANIFEST_DIFFERS"));

        // retract -> the next pull is stopped
        server.Retract(manifestId);
        var rr = fetcher.Pull(manifestId, $"http://127.0.0.1:{port}/arex", entries, pub.Manifest);
        check("retracted manifest: pull stopped, no bytes", rr.State == "stopped" && rr.Objects.All(o => o.Bytes == null));
    }

    static ContentEntry Entry(JsonObject docRef)
    {
        var a = (JsonObject)docRef["content"]![0]!["attachment"]!;
        string? digest = null;
        foreach (var e in (JsonArray)a["extension"]!)
            if (JsonX.Str(e!["url"])!.EndsWith("arex-digest"))
                digest = JsonX.Str(e["extension"]![1]!["valueString"]);
        return new ContentEntry(JsonX.Str(docRef["id"])!, JsonX.Str(a["url"])!, JsonX.Str(a["contentType"]), long.Parse(a["size"]!.ToJsonString()), digest);
    }

    /// <summary>A hand-written ARex server whose behavior each test bends.</summary>
    sealed class FakeArex : IDisposable
    {
        public readonly MiniServer Srv;
        public string ManifestStatus = "current";
        public string? AdvertisedType = "arex-manifest";
        public bool Discovery = true;
        public string[] Scopes = { "system/List.rs", "system/Binary.r" };
        public Func<string, byte[]>? Body;            // binary id -> bytes served
        public Func<string, Reply?>? ObjectOverride;  // binary id -> full reply override
        public int TokensIssued;
        public bool First401 = false;
        private bool _did401;
        public readonly List<string> Assertions = new();
        public readonly List<string> ObjectAuth = new();
        public string Base => Srv.Base + "/arex";
        public readonly Dictionary<string, byte[]> Objects = new();

        public FakeArex()
        {
            Srv = new MiniServer(Handle);
        }

        Reply Handle(Seen r)
        {
            if (r.Path == "/arex/.well-known/smart-configuration")
            {
                if (!Discovery) return J(404, new JsonObject());
                var d = new JsonObject { ["token_endpoint"] = Base + "/auth/token" };
                d["scopes_supported"] = new JsonArray(Scopes.Select(x => (JsonNode)x).ToArray());
                if (AdvertisedType != null) d["authorization_details_types_supported"] = new JsonArray { AdvertisedType };
                return J(200, d);
            }
            if (r.Path == "/arex/auth/token")
            {
                var form = Encoding.UTF8.GetString(r.Body).Split('&').Select(p => p.Split('=', 2)).ToDictionary(p => p[0], p => Uri.UnescapeDataString(p[1]));
                Assertions.Add(form["client_assertion"]);
                TokensIssued++;
                return J(200, new JsonObject { ["access_token"] = "tok-" + TokensIssued, ["token_type"] = "bearer", ["expires_in"] = 300 });
            }
            if (r.Path.StartsWith("/arex/List/"))
            {
                if (!r.Headers.TryGetValue("Authorization", out var a) || !a.StartsWith("Bearer tok-")) return J(401, new JsonObject());
                var ids = Objects.Keys;
                return J(200, new JsonObject { ["resourceType"] = "List", ["status"] = ManifestStatus });
            }
            if (r.Path.StartsWith("/arex/Binary/"))
            {
                var id = r.Path["/arex/Binary/".Length..];
                r.Headers.TryGetValue("Authorization", out var a);
                lock (ObjectAuth) ObjectAuth.Add(a ?? "");
                if (First401 && !_did401) { _did401 = true; return J(401, new JsonObject()); }
                if (ObjectOverride?.Invoke(id) is { } o) return o;
                var bytes = Body != null ? Body(id) : Objects[id];
                return new Reply(200, "application/octet-stream", bytes);
            }
            return J(404, new JsonObject());
        }

        public ContentEntry Add(string id, byte[] bytes, string? declared = "image/jpeg")
        {
            Objects[id] = bytes;
            return new ContentEntry(id, $"{Base}/Binary/{id}", declared, bytes.Length, Sha(bytes));
        }

        public void Dispose() => Srv.Dispose();
    }

    static ArexFetcher Fetcher(Jose.SigningKey key, bool insecure = true, Action<ArexFetcherOptions>? tweak = null)
    {
        var o = new ArexFetcherOptions { ClientId = "bridge-client", Key = key, AllowInsecureTargets = insecure };
        tweak?.Invoke(o);
        return new ArexFetcher(o);
    }

    static void FetcherAgainstFakeServer(Action<string, bool> check)
    {
        using var key = Jose.SigningKey.GenerateRsa();

        // happy path + assertion shape + one token per manifest + bearer on object calls
        using (var f = new FakeArex())
        {
            var e1 = f.Add("a", Jpeg(10)); var e2 = f.Add("b", Jpeg(20));
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { e1, e2 });
            check("fake: complete, two saved", r.State == "complete" && r.Objects.All(o => o.Status == "saved"));
            check("fake: ONE token for the manifest", f.TokensIssued == 1);
            check("fake: bearer token on both object calls", f.ObjectAuth.All(a => a == "Bearer tok-1") && f.ObjectAuth.Count == 2);
            var jwt = f.Assertions[0].Split('.');
            var hdr = JsonNode.Parse(Encoding.UTF8.GetString(Jose.UnB64(jwt[0])!))!;
            var cl = JsonNode.Parse(Encoding.UTF8.GetString(Jose.UnB64(jwt[1])!))!;
            var now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
            check("assertion: RS384 + kid", JsonX.Str(hdr["alg"]) == "RS384" && JsonX.Str(hdr["kid"]) == key.Kid);
            check("assertion: iss = sub = client, aud = token endpoint exactly",
                JsonX.Str(cl["iss"]) == "bridge-client" && JsonX.Str(cl["sub"]) == "bridge-client" && JsonX.Str(cl["aud"]) == f.Base + "/auth/token");
            check("assertion: exp within 2 minutes, jti present", (long)cl["exp"]! - now <= 121 && (long)cl["exp"]! - now > 0 && JsonX.Str(cl["jti"])!.Length > 8);
            check("assertion: signature verifies against the public JWK", Jose.VerifySignature("RS384", Encoding.ASCII.GetBytes(jwt[0] + "." + jwt[1]), Jose.UnB64(jwt[2])!, key.PublicJwk()));
            var form = Encoding.UTF8.GetString(f.Srv.Requests.First(q => q.Path.EndsWith("/auth/token")).Body);
            check("token request: form fields per spec", form.Contains("grant_type=client_credentials")
                && form.Contains("client_assertion_type=urn%3Aietf%3Aparams%3Aoauth%3Aclient-assertion-type%3Ajwt-bearer")
                && form.Contains("authorization_details=") && Uri.UnescapeDataString(form).Contains("\"type\":\"arex-manifest\",\"manifest\":\"man-1\""));
        }

        using (var f = new FakeArex())
        {
            Fetcher(key).Pull("man-1", f.Base, new[] { f.Add("a", Jpeg(10)) });
            var sc = Uri.UnescapeDataString(Encoding.UTF8.GetString(f.Srv.Requests.First(q => q.Path.EndsWith("/auth/token")).Body));
            check("fetcher scope: List.rs + Binary.r only when server lists just those", sc.Contains("scope=system/List.rs system/Binary.r&") && !sc.Contains("Provenance"));
        }
        using (var f = new FakeArex { Scopes = new[] { "system/List.rs", "system/Binary.r", "system/DocumentReference.r", "system/Provenance.r" } })
        {
            Fetcher(key).Pull("man-1", f.Base, new[] { f.Add("a", Jpeg(10)) });
            var sc = Uri.UnescapeDataString(Encoding.UTF8.GetString(f.Srv.Requests.First(q => q.Path.EndsWith("/auth/token")).Body));
            check("fetcher scope: adds DocumentReference.r/Provenance.r when listed", sc.Contains("system/DocumentReference.r") && sc.Contains("system/Provenance.r"));
        }

        using (var f = new FakeArex { ManifestStatus = "retired" })
        {
            var e = f.Add("a", Jpeg(10));
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { e });
            check("not-current manifest: stopped MANIFEST_NOT_CURRENT", r.State == "stopped" && r.StoppedBecause == "MANIFEST_NOT_CURRENT");
            check("not-current manifest: no object fetched, no bytes", f.Srv.Count(q => q.Path.Contains("/Binary/")) == 0 && r.Objects.All(o => o.Bytes == null));
        }

        using (var f = new FakeArex())
        {
            var e = f.Add("a", Jpeg(10));
            f.Body = _ => Jpeg(10).Select(b => (byte)(b ^ 1)).ToArray();    // same length, different bytes
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { e });
            check("digest mismatch: not returned", r.Objects[0].Status == "digest-mismatch" && r.Objects[0].Bytes == null
                && r.Findings.Any(x => x.Code == "DIGEST_MISMATCH"));
        }
        using (var f = new FakeArex())
        {
            var e = f.Add("a", Jpeg(10));
            f.Body = _ => Jpeg(30);
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { e });
            check("size mismatch: not returned", r.Objects[0].Status == "size-mismatch" && r.Objects[0].Bytes == null
                && r.Findings.Any(x => x.Code == "SIZE_MISMATCH"));
        }

        using (var target = new MiniServer(_ => new Reply(200, "image/jpeg", Jpeg(10))))
        using (var f = new FakeArex())
        {
            var e = f.Add("a", Jpeg(10));
            f.ObjectOverride = _ => new Reply(302, "text/plain", Array.Empty<byte>(), new() { ["Location"] = target.Base + "/stolen" });
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { e });
            check("redirect not followed: http-302, no bytes, target never contacted", r.Objects[0].Status == "http-302"
                && r.Objects[0].Bytes == null && target.Count(_ => true) == 0);
        }

        using (var f = new FakeArex())
        {
            var e = f.Add("a", Jpeg(10));
            var httpsUrl = f.Base.Replace("http://", "https://");
            var e2 = e with { Url = e.Url.Replace("http://", "https://") };
            var r = Fetcher(key, insecure: false).Pull("man-1", httpsUrl, new[] { e2 });
            check("private/loopback address refused: UNSAFE_URL_REFUSED, nothing sent", r.State == "stopped"
                && r.StoppedBecause == "UNSAFE_URL_REFUSED" && f.Srv.Requests.Count == 0);
            var r2 = Fetcher(key, insecure: false).Pull("man-1", f.Base, new[] { e });
            check("http refused unless test flag set: UNSAFE_URL_REFUSED, nothing sent", r2.StoppedBecause == "UNSAFE_URL_REFUSED" && f.Srv.Requests.Count == 0);
            var r3 = Fetcher(key, insecure: false).Pull("man-1", "https://10.0.0.5/arex", new[] { new ContentEntry("a", "https://10.0.0.5/arex/Binary/a", "image/jpeg", 1, "00") });
            check("RFC1918 literal refused", r3.StoppedBecause == "UNSAFE_URL_REFUSED");
            var r4 = Fetcher(key, insecure: false).Pull("man-1", "https://no-such-host.invalid/arex", new[] { new ContentEntry("a", "https://no-such-host.invalid/arex/Binary/a", "image/jpeg", 1, "00") });
            check("unresolvable host: HOST_NOT_FOUND", r4.StoppedBecause == "HOST_NOT_FOUND");
        }

        using (var f = new FakeArex())
        {
            var e = f.Add("a", Jpeg(10));
            var other = e with { Id = "x", Url = "http://127.0.0.1:1/arex/Binary/x" };   // different origin
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { e, other });
            check("object off the ARex origin refused, same-origin one still pulled",
                r.Objects.First(o => o.EntryId == "x").Status == "refused" && r.Objects.First(o => o.EntryId == "a").Status == "saved");
        }

        using (var f = new FakeArex { Discovery = false })
        {
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { f.Add("a", Jpeg(10)) });
            check("no discovery document: TOKEN_ENDPOINT_NOT_DISCOVERED", r.StoppedBecause == "TOKEN_ENDPOINT_NOT_DISCOVERED");
        }
        using (var f = new FakeArex { AdvertisedType = "their-type" })
        {
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { f.Add("a", Jpeg(10)) });
            check("advertised type used + AUTHORIZATION_DETAILS_TYPE_ADJUSTED", r.Findings.Any(x => x.Code == "AUTHORIZATION_DETAILS_TYPE_ADJUSTED")
                && Uri.UnescapeDataString(Encoding.UTF8.GetString(f.Srv.Requests.First(q => q.Path.EndsWith("/auth/token")).Body)).Contains("\"type\":\"their-type\""));
        }
        using (var f = new FakeArex { First401 = true })
        {
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { f.Add("a", Jpeg(10)) });
            check("401 on an object: one new token, retried once, saved", f.TokensIssued == 2 && r.Objects[0].Status == "saved"
                && f.ObjectAuth.SequenceEqual(new[] { "Bearer tok-1", "Bearer tok-2" }));
        }
        using (var f = new FakeArex())
        {
            var entries = Enumerable.Range(0, 22).Select(i => f.Add("o" + i, Jpeg(3))).ToList();
            var r = Fetcher(key).Pull("man-1", f.Base, entries);
            check("21st object not pulled: OBJECT_LIMIT, 20 saved", r.Findings.Any(x => x.Code == "OBJECT_LIMIT") && r.Objects.Count(o => o.Status == "saved") == 20);
        }
        using (var f = new FakeArex())
        {
            var big = new ContentEntry("big", $"{f.Base}/Binary/big", "image/jpeg", 10L * 1024 * 1024 + 1, Sha(new byte[1]));
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { big });
            check("declared > 10 MB: OBJECT_TOO_LARGE, not requested", r.Findings.Any(x => x.Code == "OBJECT_TOO_LARGE")
                && f.Srv.Count(q => q.Path.Contains("/Binary/")) == 0);
            var small = f.Add("s", Jpeg(100));
            var r2 = Fetcher(key, tweak: o => o.MaxTotalBytes = 150).Pull("man-1", f.Base, new[] { small, f.Add("t", Jpeg(100)) });
            check("per-pull total limit enforced", r2.Objects[0].Status == "saved" && r2.Objects[1].Status == "too-large");
        }
        using (var f = new FakeArex())
        {
            var png = f.Add("a", Jpeg(10), "image/png");
            var txt = f.Add("b", new byte[] { 0x01, 0x02, 0x03, 0x04, 0x05, 0x06 }, "image/jpeg");
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { png, txt });
            check("declared png but bytes jpeg: CONTENT_TYPE_MISMATCH, classified by bytes", r.Findings.Any(x => x.Code == "CONTENT_TYPE_MISMATCH") && r.Objects[0].ContentType == "image/jpeg");
            check("unrecognised bytes: ATTACHMENT_KIND_NOT_RECOGNISED", r.Findings.Any(x => x.Code == "ATTACHMENT_KIND_NOT_RECOGNISED"));
        }
        using (var f = new FakeArex())
        {
            var e = f.Add("a", Jpeg(10)) with { Sha256 = null };
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { e });
            check("entry without digest: ENTRY_INCOMPLETE, not pulled", r.Findings.Any(x => x.Code == "ENTRY_INCOMPLETE") && r.Objects[0].Status == "not-pulled");
        }
        using (var f = new FakeArex())
        {
            f.Srv.Requests.Clear();
            var r = Fetcher(key).Pull("man-1", f.Base, new[] { f.Add("a", Jpeg(10)) });
            check("no finding message contains a token or assertion", r.Findings.All(x => !x.Message.Contains("tok-") && !x.Message.Contains("eyJ")));
        }
    }

    // ---------------------------------------------------------------- ohia-test-server backend

    const string Tok = "<your-token>";

    static void Backend(Action<string, bool> check)
    {
        BuiltinPlugins.RegisterAll();
        check("registry: ohia-test-server, arex, arex-server, none registered",
            Registry.Available("fhir").Contains("ohia-test-server") && Registry.Available("fetcher").Contains("arex")
            && Registry.Available("publisher").Contains("arex-server") && Registry.Available("publisher").Contains("none"));

        var bundle = new JsonObject
        {
            ["resourceType"] = "Bundle", ["type"] = "transaction",
            ["entry"] = new JsonArray
            {
                new JsonObject { ["resource"] = new JsonObject { ["resourceType"] = "Task", ["identifier"] = new JsonArray { new JsonObject { ["system"] = "urn:ohia:referral-id", ["value"] = "REF-OHIA-1" } } },
                                 ["request"] = new JsonObject { ["method"] = "POST", ["url"] = "Task" } },
            },
        };
        Reply Fake(Seen r)
        {
            if (r.Path.StartsWith("/ode/receive/")) return J(200, new JsonObject { ["resourceType"] = "Bundle", ["type"] = "transaction-response" }, new() { ["X-Receipt-Id"] = "rcpt-1" });
            if (r.Path == "/hie/connie/fhir") return J(200, new JsonObject { ["resourceType"] = "Bundle", ["type"] = "transaction-response" }, new() { ["X-Route-Id"] = "route-1" });
            if (r.Path == "/fhir" && r.Method == "POST") return J(200, new JsonObject { ["resourceType"] = "Bundle", ["type"] = "transaction-response" });
            if (r.Method == "PATCH") return J(200, new JsonObject { ["resourceType"] = "Task", ["id"] = "t1", ["status"] = "accepted" });
            if (r.Path == "/fhir/Task/t1") return J(200, new JsonObject { ["resourceType"] = "Task", ["id"] = "t1", ["status"] = "requested",
                ["output"] = new JsonArray { new JsonObject { ["valueReference"] = new JsonObject { ["reference"] = "DocumentReference/d1" } } } });
            if (r.Path == "/fhir/DocumentReference/d1") return J(200, new JsonObject { ["resourceType"] = "DocumentReference", ["id"] = "d1" });
            if (r.Path == "/fhir/Task") return J(200, new JsonObject { ["resourceType"] = "Bundle", ["entry"] = new JsonArray { new JsonObject { ["resource"] = new JsonObject { ["resourceType"] = "Task", ["id"] = "t1" } } } });
            if (r.Path == "/fhir/ServiceRequest") return J(200, new JsonObject { ["resourceType"] = "Bundle", ["entry"] = new JsonArray() });
            if (r.Path == "/ode/receipts/rcpt-1") return J(200, new JsonObject { ["id"] = "rcpt-1", ["state"] = "complete",
                ["findings"] = new JsonArray { new JsonObject { ["code"] = "DIGEST_MISMATCH", ["message"] = "photo-1 did not verify" } } });
            return J(404, new JsonObject { ["issue"] = "nope" });
        }

        using (var srv = new MiniServer(Fake))
        {
            FhirBackendOptions O(string delivery, string uc = "uc04a") =>
                new() { BaseUrl = srv.Base + "/", DryRun = false, BearerToken = Tok, Delivery = delivery, UseCase = uc };

            var recv = (OhiaTestServerBackend)Registry.CreateFhir("ohia-test-server", O("receive"));
            var resp = recv.SubmitReferralBundle(bundle);
            check("receive: POST /ode/receive/{use_case}", srv.Requests[0].Method == "POST" && srv.Requests[0].Path == "/ode/receive/uc04a");
            check("receive: Content-Type application/fhir+json", srv.Requests[0].Headers["Content-Type"].StartsWith("application/fhir+json"));
            check("receive: Authorization is 'Bearer <token>' (capital B)", srv.Requests[0].Headers["Authorization"] == "Bearer " + Tok);
            check("receive: receipt id captured from X-Receipt-Id", recv.LastReceiptId == "rcpt-1" && recv.ReceiptIdFor("REF-OHIA-1") == "rcpt-1");
            check("receive: transaction-response returned", JsonX.Str(resp["type"]) == "transaction-response");

            // Link header alone is enough
            using (var linkOnly = new MiniServer(_ => J(200, new JsonObject { ["resourceType"] = "Bundle" }, new() { ["Link"] = "<https://<server-host>/ode/receipts/rcpt-9>; rel=\"receipt\"" })))
            {
                var b2 = new OhiaTestServerBackend(new FhirBackendOptions { BaseUrl = linkOnly.Base, DryRun = false, BearerToken = Tok });
                b2.SubmitReferralBundle(bundle);
                check("receive: receipt id parsed from Link rel=receipt", b2.LastReceiptId == "rcpt-9");
            }

            var hie = new OhiaTestServerBackend(O("hie"));
            hie.SubmitReferralBundle(bundle);
            check("hie: POST /hie/connie/fhir, no receipt", srv.Requests.Last().Path == "/hie/connie/fhir" && hie.LastReceiptId == null);
            var store = new OhiaTestServerBackend(O("store"));
            store.SubmitReferralBundle(bundle);
            check("store: POST /fhir", srv.Requests.Last().Path == "/fhir" && srv.Requests.Last().Method == "POST");

            var t = recv.UpdateTaskStatus("t1", "accepted", businessStatus: "accepted");
            var patchReq = srv.Requests.Last();
            check("update_task_status: PATCH /fhir/Task/{id} json-patch", patchReq.Method == "PATCH" && patchReq.Path == "/fhir/Task/t1"
                && patchReq.Headers["Content-Type"].StartsWith("application/json-patch+json"));
            var ops = (JsonArray)JsonNode.Parse(Encoding.UTF8.GetString(patchReq.Body))!;
            check("update_task_status: replace /status + add /businessStatus", JsonX.Str(ops[0]!["path"]) == "/status" && JsonX.Str(ops[1]!["path"]) == "/businessStatus");
            recv.UpdateRequestStatus("sr1", "completed");
            check("update_request_status: PATCH /fhir/ServiceRequest/{id}", srv.Requests.Last().Path == "/fhir/ServiceRequest/sr1");
            check("get_task: GET /fhir/Task/{id}", JsonX.Str(recv.GetTask("t1")["id"]) == "t1" && srv.Requests.Last().Path == "/fhir/Task/t1");
            check("fetch_results follows Task.output", recv.FetchResults("t1").Count == 1 && srv.Requests.Last().Path == "/fhir/DocumentReference/d1");

            var found = recv.FindByReferral("REF-OHIA-1");
            var q = srv.Requests.Where(x => x.Path == "/fhir/Task" || x.Path == "/fhir/ServiceRequest").ToList();
            check("find_by_referral: identifier search on Task and ServiceRequest", q.Count >= 2
                && Uri.UnescapeDataString(q[0].Query).Contains("identifier=urn:ohia:referral-id|REF-OHIA-1"));
            check("find_by_referral: FHIR resources only", found.Count == 1 && found.All(r => JsonX.Str(r["resourceType"]) == "Task"));
            var notes = OhiaTestServerBackend.ReceiptLossNotes(recv.ReadReceipt(recv.ReceiptIdFor("REF-OHIA-1")!));
            check("ReadReceipt: GET /ode/receipts/{id}", srv.Requests.Any(x => x.Path == "/ode/receipts/rcpt-1"));
            check("receipt findings surface as loss notes", notes.Count == 1 && notes[0].Contains("DIGEST_MISMATCH"));

            check("token sent on EVERY call", srv.Requests.All(r => r.Headers["Authorization"] == "Bearer " + Tok));
            check("backend ToString does not reveal the token", !recv.ToString()!.Contains(Tok));
        }

        // error mapping, and the token never appears in an exception
        foreach (var (code, kind) in new[] { (401, "unauthorized"), (422, "bad-input"), (415, "bad-input"), (502, "backend-failure") })
        {
            using var srv = new MiniServer(r => J(code, new JsonObject { ["diagnostics"] = "echo " + Tok + " end" }));
            var be = new OhiaTestServerBackend(new FhirBackendOptions { BaseUrl = srv.Base, DryRun = false, BearerToken = Tok });
            OdeBackendException? ex = null;
            try { be.SubmitReferralBundle(bundle); } catch (OdeBackendException e) { ex = e; }
            check($"HTTP {code} -> {kind}; token scrubbed from the message", ex != null && ex.Kind == kind && ex.Status == code && !ex.Message.Contains(Tok));
            check($"HTTP {code}: not retried", srv.Requests.Count == 1);
        }
        try
        {
            using var s = new MiniServer(_ => J(200, new JsonObject()));
            var be = new OhiaTestServerBackend(new FhirBackendOptions { BaseUrl = s.Base, DryRun = false });
            Environment.SetEnvironmentVariable("ODE_ADAPTER_ODE_BEARER_TOKEN", null);
            try { be.GetTask("x"); check("missing token fails before any HTTP", false); }
            catch (InvalidOperationException e) { check("missing token fails before any HTTP", s.Requests.Count == 0 && !e.Message.Contains(Tok)); }
        }
        catch (Exception) { check("missing token test ran", false); }
        {
            var dead = MiniServer.FreePort();
            var be = new OhiaTestServerBackend(new FhirBackendOptions { BaseUrl = $"http://127.0.0.1:{dead}", DryRun = false, BearerToken = Tok });
            try { be.GetTask("x"); check("unreachable server -> backend-failure", false); }
            catch (OdeBackendException e) { check("unreachable server -> backend-failure; token absent", e.Kind == "backend-failure" && !e.Message.Contains(Tok)); }
        }

        // dry-run: no HTTP at all
        using (var srv = new MiniServer(Fake))
        {
            var dry = new OhiaTestServerBackend(new FhirBackendOptions { BaseUrl = srv.Base, DryRun = true });
            var echo = dry.SubmitReferralBundle(bundle);
            dry.UpdateTaskStatus("t1", "accepted"); dry.UpdateRequestStatus("s1", "completed"); dry.GetTask("t1"); dry.FindByReferral("R");
            check("dry-run: no HTTP, no token needed, bundle echoed", srv.Requests.Count == 0 && JsonX.Str(echo["type"]) == "transaction-response");
        }
        Throws(check, "bad ode_delivery rejected", () => new OhiaTestServerBackend(new FhirBackendOptions { Delivery = "carrier-pigeon" }));
        var root = new OhiaTestServerBackend(new FhirBackendOptions { BaseUrl = "https://<server-host>/fhir", DryRun = true });
        check("base given with /fhir is reduced to the server root", root.ToString()!.Contains("https://<server-host>,"));
    }

    static void Throws(Action<string, bool> check, string name, Action a)
    {
        try { a(); check(name, false); } catch { check(name, true); }
    }
}
