using Ode.Adapter.Ports;

namespace Ode.Adapter;

/// <summary>Options passed to a FHIR backend factory (mirrors the Python kwargs).</summary>
public sealed class FhirBackendOptions
{
    public string? BaseUrl { get; set; }
    public bool? DryRun { get; set; }
    public string LoadMode { get; set; } = "transaction";
    // ohia-test-server (see spec/contract/ohia-test-server.md). Token is never logged.
    public string? BearerToken { get; set; }
    public string? Delivery { get; set; }     // receive | hie | store
    public string? UseCase { get; set; }      // uc03 | uc04a | uc07
    /// <summary>Optional injected client (tests). Default: a private HttpClient with no redirects.</summary>
    public HttpClient? Http { get; set; }
}

/// <summary>Plugin registry — selects port implementations by name at runtime.
/// Mirrors registry.py. Built-ins register via BuiltinPlugins.RegisterAll().</summary>
public static class Registry
{
    private static readonly Dictionary<string, Func<FhirBackendOptions, IFhirBackend>> Fhir = new();
    private static readonly Dictionary<string, Func<IIheCodec>> Codecs = new();
    private static readonly Dictionary<string, Func<IIheOutboundTransport>> Transports = new();
    private static readonly Dictionary<string, Func<IContentFetcher>> Fetchers = new();
    private static readonly Dictionary<string, Func<IContentPublisher?>> Publishers = new();

    public static void RegisterFhir(string name, Func<FhirBackendOptions, IFhirBackend> f) => Fhir[name] = f;
    public static void RegisterCodec(string name, Func<IIheCodec> f) => Codecs[name] = f;
    public static void RegisterTransport(string name, Func<IIheOutboundTransport> f) => Transports[name] = f;

    public static void RegisterFetcher(string name, Func<IContentFetcher> f) => Fetchers[name] = f;
    /// <summary>A factory may return null (the "none" publisher: inline attachments only).</summary>
    public static void RegisterPublisher(string name, Func<IContentPublisher?> f) => Publishers[name] = f;

    public static IContentFetcher CreateFetcher(string name) =>
        Fetchers.TryGetValue(name, out var f) ? f()
            : throw new KeyNotFoundException(
                $"no 'fetcher' plugin named '{name}'. Available: {string.Join(", ", Available("fetcher"))}");

    public static IContentPublisher? CreatePublisher(string name) =>
        Publishers.TryGetValue(name, out var f) ? f()
            : throw new KeyNotFoundException(
                $"no 'publisher' plugin named '{name}'. Available: {string.Join(", ", Available("publisher"))}");

    public static IFhirBackend CreateFhir(string name, FhirBackendOptions? options = null) =>
        Fhir.TryGetValue(name, out var f)
            ? f(options ?? new FhirBackendOptions())
            : throw new KeyNotFoundException(
                $"no 'fhir' plugin named '{name}'. Available: {string.Join(", ", Available("fhir"))}");

    public static IIheCodec CreateCodec(string name) =>
        Codecs.TryGetValue(name, out var f) ? f()
            : throw new KeyNotFoundException(
                $"no 'codec' plugin named '{name}'. Available: {string.Join(", ", Available("codec"))}");

    public static IIheOutboundTransport CreateTransport(string name) =>
        Transports.TryGetValue(name, out var f) ? f()
            : throw new KeyNotFoundException(
                $"no 'transport' plugin named '{name}'. Available: {string.Join(", ", Available("transport"))}");

    public static IReadOnlyList<string> Available(string kind) => kind switch
    {
        "fhir" => Fhir.Keys.OrderBy(k => k).ToList(),
        "codec" => Codecs.Keys.OrderBy(k => k).ToList(),
        "transport" => Transports.Keys.OrderBy(k => k).ToList(),
        "fetcher" => Fetchers.Keys.OrderBy(k => k).ToList(),
        "publisher" => Publishers.Keys.OrderBy(k => k).ToList(),
        _ => throw new ArgumentException($"unknown plugin kind: {kind}"),
    };

    public static IReadOnlyDictionary<string, IReadOnlyList<string>> AllPlugins() =>
        new Dictionary<string, IReadOnlyList<string>>
        {
            ["fhir"] = Available("fhir"),
            ["codec"] = Available("codec"),
            ["transport"] = Available("transport"),
            ["fetcher"] = Available("fetcher"),
            ["publisher"] = Available("publisher"),
        };
}
