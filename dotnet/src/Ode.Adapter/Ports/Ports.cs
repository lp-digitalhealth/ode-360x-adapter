using System.Text.Json.Nodes;

namespace Ode.Adapter.Ports;

// The three ports the mapping core depends on. Concrete plugins implement them;
// the engine never references a concrete server or transport. See spec/contract/ports.md.

/// <summary>Drives an ODE Native FHIR R4 server. One implementation per server flavor.</summary>
public interface IFhirBackend
{
    string Name { get; }

    /// <summary>Persist a transaction Bundle; return a transaction-response Bundle.</summary>
    JsonObject SubmitReferralBundle(JsonObject bundle);

    /// <summary>Transition a Task, carrying the reply content (businessStatus, output,
    /// owner, statusReason, note, restriction.period). Optional args in the same order
    /// as generic_r4.update_task_status.</summary>
    JsonObject UpdateTaskStatus(string taskId, string status, string? reason = null,
                                string? businessStatus = null, JsonArray? outputs = null,
                                JsonNode? owner = null, JsonObject? statusReason = null,
                                string? note = null, string? periodEnd = null);

    /// <summary>Transition the ServiceRequest lifecycle (e.g. completed / revoked).</summary>
    JsonObject UpdateRequestStatus(string requestId, string status, string? reason = null);

    JsonObject GetTask(string taskId);

    /// <summary>Live read: the resources the bridge wrote for a referral (harness inbox).
    /// Dry-run returns empty (the engine uses its per-episode cache).</summary>
    List<JsonObject> FindByReferral(string referralId) => new();
}

/// <summary>Packaging port: wire bytes/object &lt;-&gt; envelope (XDM, XDR, JSON).</summary>
public interface IIheCodec
{
    string Name { get; }
    InboundEnvelope Unpack(object raw);
    object Pack(OutboundEnvelope envelope);
}

/// <summary>Sends a packaged outbound 360X message to the medical side.</summary>
public interface IIheOutboundTransport
{
    string Name { get; }
    object Send(object packaged);
}

// ---------------------------------------------------------------------------------------
// Attachment content ports (ARex). See spec/contract/ports.md and spec/mapping/attachments.md.
// ---------------------------------------------------------------------------------------

/// <summary>One content entry to pull: id, ARex content URL, declared type, declared size, SHA-256 (hex).</summary>
public sealed record ContentEntry(string Id, string Url, string? ContentType, long Size, string? Sha256);

/// <summary>A named finding (shared code vocabulary; the pull reports a gap, it does not throw).</summary>
public sealed record Finding(string Code, string Message);

/// <summary>Per-object result. <see cref="Bytes"/> is non-null ONLY when Status is "saved" (size and SHA-256 verified).
/// Status: saved | digest-mismatch | size-mismatch | refused | not-pulled | http-&lt;status&gt; (also too-large, error).</summary>
public sealed record PulledObject(string EntryId, string Status, string? ContentType, long Size, string? Sha256, byte[]? Bytes);

/// <summary>State is "complete" or "stopped" (StoppedBecause names the finding code that ended the pull).</summary>
public sealed record PullResult(string State, string? StoppedBecause,
                                IReadOnlyList<Finding> Findings, IReadOnlyList<PulledObject> Objects);

/// <summary>Pulls attachment content (ARex consumer). Never throws for a gap the draft leaves open: returns findings.</summary>
public interface IContentFetcher
{
    string Name { get; }
    PullResult Pull(string manifestId, string arexBase, IReadOnlyList<ContentEntry> entries,
                    JsonObject? embeddedManifest = null);
}

/// <summary>One object to publish: bytes, declared content type, display name.</summary>
public sealed record ContentObject(byte[] Bytes, string ContentType, string Name);

/// <summary>The manifest List and its content-entry DocumentReferences.</summary>
public sealed record PublishResult(JsonObject Manifest, IReadOnlyList<JsonObject> Entries);

/// <summary>Publishes attachment content (ARex content server).</summary>
public interface IContentPublisher
{
    string Name { get; }
    PublishResult Publish(string referralId, string requestingOrganization, string receiverClientId,
                          IReadOnlyList<ContentObject> objects);
    /// <summary>Retrieval fails at once.</summary>
    void Retract(string manifestId);
}
