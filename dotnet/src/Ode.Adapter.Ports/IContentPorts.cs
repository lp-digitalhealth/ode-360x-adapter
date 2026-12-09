using System.Text.Json.Nodes;

namespace Ode.Adapter.Ports;

// Mirror of the content ports in src/Ode.Adapter/Ports/Ports.cs (this standalone project is not in the solution).
// See spec/contract/ports.md.
public sealed record ContentEntry(string Id, string Url, string? ContentType, long Size, string? Sha256);
public sealed record Finding(string Code, string Message);
public sealed record PulledObject(string EntryId, string Status, string? ContentType, long Size, string? Sha256, byte[]? Bytes);
public sealed record PullResult(string State, string? StoppedBecause,
                                IReadOnlyList<Finding> Findings, IReadOnlyList<PulledObject> Objects);

public interface IContentFetcher
{
    string Name { get; }
    PullResult Pull(string manifestId, string arexBase, IReadOnlyList<ContentEntry> entries,
                    JsonObject? embeddedManifest = null);
}

public sealed record ContentObject(byte[] Bytes, string ContentType, string Name);
public sealed record PublishResult(JsonObject Manifest, IReadOnlyList<JsonObject> Entries);

public interface IContentPublisher
{
    string Name { get; }
    PublishResult Publish(string referralId, string requestingOrganization, string receiverClientId,
                          IReadOnlyList<ContentObject> objects);
    void Retract(string manifestId);
}
