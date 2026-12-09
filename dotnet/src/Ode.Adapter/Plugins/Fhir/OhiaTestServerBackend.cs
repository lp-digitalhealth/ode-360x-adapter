using System.Net;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using Ode.Adapter.Ports;

namespace Ode.Adapter.Plugins;

/// <summary>A failed call to the test server, mapped to the bridge's error vocabulary. The message never contains
/// the bearer token (it is scrubbed from any echoed body).</summary>
public sealed class OdeBackendException : Exception
{
    public int Status { get; }
    /// <summary>"unauthorized" (401) | "bad-input" (413/415/422: never retry) | "backend-failure" (502 and other 5xx / transport).</summary>
    public string Kind { get; }
    public OdeBackendException(string kind, int status, string message) : base(message) { Kind = kind; Status = status; }
}

/// <summary>FhirBackend "ohia-test-server": drives the OHIA FHIR test server (spec/contract/ohia-test-server.md).
/// Differs from generic-r4 in authentication (shared bearer token on every call, never logged), where a referral
/// is delivered (<c>receive</c> | <c>hie</c> | <c>store</c>) and the receipt it returns. The PATCH/GET calls go to
/// <c>{base}/fhir</c>; the base is the server ROOT (no /fhir).</summary>
public sealed class OhiaTestServerBackend : IFhirBackend
{
    private static readonly HttpClient SharedHttp = new(new SocketsHttpHandler { AllowAutoRedirect = false });   // a redirect must never carry the token elsewhere
    private static readonly Regex ReceiptInLink = new(@"/ode/receipts/([^/>;\s]+)", RegexOptions.Compiled);

    public string Name => "ohia-test-server";

    private readonly string _base;
    private readonly string? _token;
    private readonly string _delivery;
    private readonly string _useCase;
    private readonly bool _dryRun;
    private readonly HttpClient _http;
    private readonly Dictionary<string, string> _receiptByReferral = new();

    /// <summary>The receipt id of the most recent <c>receive</c> delivery (null after hie/store/dry-run).</summary>
    public string? LastReceiptId { get; private set; }

    public OhiaTestServerBackend(FhirBackendOptions o)
    {
        var b = (o.BaseUrl ?? Config.Settings.OdeNativeBaseUrl).TrimEnd('/');
        if (b.EndsWith("/fhir", StringComparison.OrdinalIgnoreCase)) b = b[..^5];   // the root, not /fhir
        _base = b;
        _token = o.BearerToken ?? Config.Settings.OdeBearerToken;
        _delivery = (o.Delivery ?? Config.Settings.OdeDelivery).ToLowerInvariant();
        if (_delivery is not ("receive" or "hie" or "store"))
            throw new ArgumentException($"ode_delivery must be receive, hie or store (got '{_delivery}')");
        _useCase = (o.UseCase ?? Config.Settings.OdeUseCase).ToLowerInvariant();
        if (!Regex.IsMatch(_useCase, "^[a-z0-9]+$")) throw new ArgumentException("ode_use_case must be letters and digits");
        _dryRun = o.DryRun ?? Config.Settings.DryRun;
        _http = o.Http ?? SharedHttp;
    }

    public override string ToString() => $"ohia-test-server({_base}, delivery={_delivery})";   // no token

    // ------------------------------------------------------------------ FhirBackend

    public JsonObject SubmitReferralBundle(JsonObject bundle)
    {
        LastReceiptId = null;
        if (_dryRun) return Echo(bundle);
        var path = _delivery switch
        {
            "receive" => $"/ode/receive/{_useCase}",
            "hie" => "/hie/connie/fhir",
            _ => "/fhir",
        };
        var body = new StringContent(bundle.ToJsonString(), Encoding.UTF8, "application/fhir+json");
        using var resp = Call(HttpMethod.Post, path, body, out var text);
        if (_delivery == "receive")
        {
            var id = ReceiptId(resp);
            LastReceiptId = id;
            if (id != null && ReferralIdOf(bundle) is { } rid) _receiptByReferral[rid] = id;
        }
        return Parse(text);
    }

    public JsonObject UpdateTaskStatus(string taskId, string status, string? reason = null,
        string? businessStatus = null, JsonArray? outputs = null, JsonNode? owner = null,
        JsonObject? statusReason = null, string? note = null, string? periodEnd = null)
    {
        var statusReasonVal = statusReason ?? (reason != null ? new JsonObject { ["text"] = reason } : null);
        JsonNode? ownerVal = owner == null ? null : JsonX.Str(owner) is { } s ? new JsonObject { ["reference"] = s } : owner;
        var patch = new JsonArray { Op("replace", "/status", status) };
        if (statusReasonVal != null) patch.Add(Op("add", "/statusReason", JsonX.Clone(statusReasonVal)));
        if (businessStatus != null) patch.Add(Op("add", "/businessStatus", Cow.BusinessStatusConcept(businessStatus)));
        if (ownerVal != null) patch.Add(Op("add", "/owner", ownerVal.DeepClone()));
        if (note != null) patch.Add(Op("add", "/note", new JsonArray { new JsonObject { ["text"] = note } }));
        if (periodEnd != null) patch.Add(Op("add", "/restriction", new JsonObject { ["period"] = new JsonObject { ["end"] = periodEnd } }));
        if (outputs != null) patch.Add(Op("add", "/output", outputs.DeepClone()));
        if (_dryRun)
        {
            var t = new JsonObject { ["resourceType"] = "Task", ["id"] = taskId, ["status"] = status };
            if (statusReasonVal != null) t["statusReason"] = JsonX.Clone(statusReasonVal);
            if (businessStatus != null) t["businessStatus"] = Cow.BusinessStatusConcept(businessStatus);
            if (ownerVal != null) t["owner"] = ownerVal.DeepClone();
            if (note != null) t["note"] = new JsonArray { new JsonObject { ["text"] = note } };
            if (periodEnd != null) t["restriction"] = new JsonObject { ["period"] = new JsonObject { ["end"] = periodEnd } };
            if (outputs != null) t["output"] = (JsonArray)outputs.DeepClone();
            return t;
        }
        return Patch($"/fhir/Task/{Uri.EscapeDataString(taskId)}", patch, "Task", taskId, status);
    }

    public JsonObject UpdateRequestStatus(string requestId, string status, string? reason = null)
    {
        if (_dryRun)
        {
            var sr = new JsonObject { ["resourceType"] = "ServiceRequest", ["id"] = requestId, ["status"] = status };
            if (reason != null) sr["_status_reason"] = reason;
            return sr;
        }
        return Patch($"/fhir/ServiceRequest/{Uri.EscapeDataString(requestId)}",
            new JsonArray { Op("replace", "/status", status) }, "ServiceRequest", requestId, status);
    }

    public JsonObject GetTask(string taskId)
    {
        if (_dryRun) return new JsonObject { ["resourceType"] = "Task", ["id"] = taskId, ["status"] = "requested" };
        using var _ = Call(HttpMethod.Get, $"/fhir/Task/{Uri.EscapeDataString(taskId)}", null, out var text);
        return Parse(text);
    }

    /// <summary>Optional port method: GET each resource a Task.output references.</summary>
    public List<JsonObject> FetchResults(string taskId)
    {
        var results = new List<JsonObject>();
        if (_dryRun) return results;
        foreach (var o in JsonX.Arr(GetTask(taskId)["output"]) ?? new JsonArray())
        {
            var r = JsonX.Str(o?["valueReference"]?["reference"]);
            if (r == null || !Regex.IsMatch(r, @"^[A-Za-z]+/[A-Za-z0-9\-.]{1,64}$")) continue;   // relative references only
            using var _ = Call(HttpMethod.Get, "/fhir/" + r, null, out var text);
            results.Add(Parse(text));
        }
        return results;
    }

    /// <summary>The Task and ServiceRequest the bridge wrote (search by identifier: the server defines no
    /// referral-id search parameter), plus the ARex callback receipt when this backend delivered one for the
    /// referral (returned with resourceType "OhiaReceipt"; see <see cref="ReceiptLossNotes"/>).</summary>
    public List<JsonObject> FindByReferral(string referralId)
    {
        var found = new List<JsonObject>();
        if (_dryRun) return found;
        var ident = Uri.EscapeDataString($"{Config.SysReferralId}|{referralId}");
        foreach (var rtype in new[] { "Task", "ServiceRequest" })
        {
            using var resp = Call(HttpMethod.Get, $"/fhir/{rtype}?identifier={ident}", null, out var text, throwOnError: false);
            if (resp.StatusCode != HttpStatusCode.OK) continue;
            foreach (var e in JsonX.Arr((JsonNode.Parse(text) as JsonObject)?["entry"]) ?? new JsonArray())
                if (JsonX.Obj((e as JsonObject)?["resource"]) is { } res) found.Add(res);
        }
        if (_receiptByReferral.TryGetValue(referralId, out var rid))
        {
            var receipt = GetReceipt(rid);
            receipt["resourceType"] = "OhiaReceipt";
            found.Add(receipt);
        }
        return found;
    }

    // ------------------------------------------------------------------ receipts

    /// <summary>The receipt id this backend recorded for a referral, if any.</summary>
    public string? ReceiptIdFor(string referralId) => _receiptByReferral.GetValueOrDefault(referralId);

    /// <summary>GET {base}/ode/receipts/{id}. <paramref name="wait"/> (?wait=true) is for tests only.</summary>
    public JsonObject GetReceipt(string receiptId, bool wait = false)
    {
        using var _ = Call(HttpMethod.Get, $"/ode/receipts/{Uri.EscapeDataString(receiptId)}{(wait ? "?wait=true" : "")}", null, out var text);
        return Parse(text);
    }

    /// <summary>Non-empty receipt findings (and a failed or interrupted callback) as loss notes.</summary>
    public static List<string> ReceiptLossNotes(JsonObject receipt)
    {
        var notes = new List<string>();
        foreach (var f in JsonX.Arr(receipt["findings"]) ?? new JsonArray())
            notes.Add($"ARex callback finding {JsonX.Str(f?["code"])}: {JsonX.Str(f?["message"])}".TrimEnd(' ', ':'));
        var state = JsonX.Str(receipt["state"]);
        if (state is "failed" or "interrupted") notes.Add($"ARex callback {state}: attachments may not have been retrieved");
        return notes;
    }

    // ------------------------------------------------------------------ HTTP

    private JsonObject Patch(string path, JsonArray patch, string type, string id, string status)
    {
        var body = new StringContent(patch.ToJsonString(), Encoding.UTF8, "application/json-patch+json");
        using var _ = Call(new HttpMethod("PATCH"), path, body, out var text);
        return string.IsNullOrWhiteSpace(text)
            ? new JsonObject { ["resourceType"] = type, ["id"] = id, ["status"] = status }
            : Parse(text);
    }

    /// <summary>One call: bearer token on every /fhir, /ode and /hie request. Errors never include the token.</summary>
    private HttpResponseMessage Call(HttpMethod method, string path, HttpContent? content, out string text, bool throwOnError = true)
    {
        if (string.IsNullOrEmpty(_token))
            throw new InvalidOperationException("ohia-test-server needs a bearer token (ODE_ADAPTER_ODE_BEARER_TOKEN)");
        using var req = new HttpRequestMessage(method, _base + path) { Content = content };
        req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", _token);   // capital B: lowercase is rejected
        req.Headers.Accept.ParseAdd("application/fhir+json, application/json");
        if (method.Method == "PATCH") req.Headers.TryAddWithoutValidation("Prefer", "return=representation");
        HttpResponseMessage resp;
        try
        {
            resp = _http.Send(req, HttpCompletionOption.ResponseContentRead);
        }
        catch (Exception e) when (e is HttpRequestException or TaskCanceledException or IOException)
        {
            throw new OdeBackendException("backend-failure", 0, $"ohia-test-server {method.Method} {path}: {e.GetType().Name}");
        }
        text = resp.Content.ReadAsStringAsync().GetAwaiter().GetResult();
        var code = (int)resp.StatusCode;
        if (throwOnError && code >= 300)
        {
            var kind = code == 401 ? "unauthorized" : code is 413 or 415 or 422 ? "bad-input" : "backend-failure";
            var excerpt = Scrub(text);
            resp.Dispose();
            throw new OdeBackendException(kind, code,
                $"ohia-test-server {method.Method} {path} -> HTTP {code} ({kind}){(excerpt.Length > 0 ? ": " + excerpt : "")}");
        }
        return resp;
    }

    private string Scrub(string s)
    {
        if (!string.IsNullOrEmpty(_token)) s = s.Replace(_token, "***");
        return s.Length > 300 ? s[..300] + "..." : s;
    }

    private static string? ReceiptId(HttpResponseMessage resp)
    {
        if (resp.Headers.TryGetValues("X-Receipt-Id", out var v) && v.FirstOrDefault() is { Length: > 0 } id) return id;
        if (resp.Headers.TryGetValues("Link", out var links))
            foreach (var l in links)
            {
                if (!l.Contains("rel=\"receipt\"") && !l.Contains("rel=receipt")) continue;
                var m = ReceiptInLink.Match(l);
                if (m.Success) return m.Groups[1].Value;
            }
        return null;
    }

    private static string? ReferralIdOf(JsonObject bundle)
    {
        foreach (var e in JsonX.Arr(bundle["entry"]) ?? new JsonArray())
        {
            var res = JsonX.Obj((e as JsonObject)?["resource"]);
            if (res == null || JsonX.Str(res["resourceType"]) is not ("Task" or "ServiceRequest")) continue;
            foreach (var id in JsonX.Arr(res["identifier"]) ?? new JsonArray())
                if (JsonX.Str(id?["system"]) == Config.SysReferralId && JsonX.Str(id?["value"]) is { } v) return v;
        }
        return null;
    }

    private static JsonObject Op(string op, string path, JsonNode? value) =>
        new() { ["op"] = op, ["path"] = path, ["value"] = value };

    private static JsonObject Parse(string text)
    {
        try { return JsonNode.Parse(text) as JsonObject ?? new JsonObject(); }
        catch (JsonException) { throw new OdeBackendException("backend-failure", 200, "ohia-test-server returned a body that is not JSON"); }
    }

    private static JsonObject Echo(JsonObject bundle)
    {
        var entries = new JsonArray();
        var arr = JsonX.Arr(bundle["entry"]) ?? new JsonArray();
        for (int i = 0; i < arr.Count; i++)
        {
            if (JsonX.Obj((arr[i] as JsonObject)?["resource"]) is not { } orig) continue;
            var res = JsonX.Clone(orig);
            var rtype = JsonX.Str(res["resourceType"])!;
            res["id"] = $"{rtype.ToLowerInvariant()}-{i + 1}";
            entries.Add(new JsonObject
            {
                ["response"] = new JsonObject { ["status"] = "201 Created", ["location"] = $"{rtype}/{JsonX.Str(res["id"])}" },
                ["resource"] = res,
            });
        }
        return new JsonObject { ["resourceType"] = "Bundle", ["type"] = "transaction-response", ["entry"] = entries };
    }
}
