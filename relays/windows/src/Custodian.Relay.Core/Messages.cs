using System.Text.Json.Nodes;
using Custodian.Ancs;

namespace Custodian.Relay;

/// <summary>Builds relay messages. See protocol/PROTOCOL_V1.md.</summary>
public static class Messages
{
    public const int ProtocolVersion = 1;

    public static JsonObject Hello(string relayType, string version, int maxPeers) => new()
    {
        ["type"] = "relay.hello", ["protocol_version"] = ProtocolVersion, ["relay_type"] = relayType,
        ["firmware_version"] = version, ["max_peers"] = maxPeers,
    };

    public static JsonObject PeerConnected(IAncsLink link, TimeSpan? offset) => new()
    {
        ["type"] = "peer.connected", ["peer_id"] = link.PeerId, ["name"] = Cut(link.Name, 128),
        ["rssi"] = link.Rssi, ["utc_offset_minutes"] = offset is { } o ? (int)o.TotalMinutes : null,
    };

    public static JsonObject PeerDisconnected(string peerId) => new() { ["type"] = "peer.disconnected", ["peer_id"] = peerId };

    public static JsonObject SnapshotBegin(string peerId, string sessionId) => new()
    {
        ["type"] = "snapshot.begin", ["peer_id"] = peerId, ["session_id"] = sessionId,
    };

    public static JsonObject SnapshotEnd(string peerId, string sessionId, bool complete) => new()
    {
        ["type"] = "snapshot.end", ["peer_id"] = peerId, ["session_id"] = sessionId, ["complete"] = complete,
    };

    public static JsonObject Removed(string peerId, string sessionId, uint uid) => new()
    {
        ["type"] = "ancs.event", ["peer_id"] = peerId, ["session_id"] = sessionId, ["uid"] = uid, ["event"] = "removed",
    };

    public static JsonObject Alert(string peerId, string sessionId, AncsEvent source, bool modified, string appName,
        IReadOnlyDictionary<AncsAttribute, string> values)
    {
        string Text(AncsAttribute id, int max) => Cut(values.GetValueOrDefault(id, ""), max);
        string? Label(AncsAttribute id) => values.TryGetValue(id, out var label) ? Cut(label, 64) : null;
        return new JsonObject
        {
            ["type"] = "ancs.event", ["peer_id"] = peerId, ["session_id"] = sessionId, ["uid"] = source.Uid,
            ["event"] = modified ? "modified" : "added", ["flags"] = Flags(source.Flags),
            ["category"] = (int)source.Category, ["app_id"] = Text(AncsAttribute.AppIdentifier, 255),
            ["app_name"] = Cut(appName, 128), ["title"] = Text(AncsAttribute.Title, 128),
            ["subtitle"] = Text(AncsAttribute.Subtitle, 128), ["message"] = Text(AncsAttribute.Message, 512),
            ["date"] = Text(AncsAttribute.Date, 32), ["positive_label"] = Label(AncsAttribute.PositiveActionLabel),
            ["negative_label"] = Label(AncsAttribute.NegativeActionLabel),
        };
    }

    public static JsonObject Ack(string commandId, string status, string detail = "") => new()
    {
        ["type"] = "cmd.ack", ["cmd_id"] = commandId, ["status"] = status, ["detail"] = Cut(detail, 200),
    };

    private static JsonArray Flags(AncsEventFlags flags)
    {
        var result = new JsonArray();
        if (flags.HasFlag(AncsEventFlags.Silent)) result.Add("silent");
        if (flags.HasFlag(AncsEventFlags.Important)) result.Add("important");
        if (flags.HasFlag(AncsEventFlags.PreExisting)) result.Add("pre_existing");
        if (flags.HasFlag(AncsEventFlags.PositiveAction)) result.Add("positive_action");
        if (flags.HasFlag(AncsEventFlags.NegativeAction)) result.Add("negative_action");
        return result;
    }

    /// <summary>Shortens text without splitting a surrogate pair, which would not be valid JSON.</summary>
    internal static string Cut(string text, int max)
    {
        if (text.Length <= max) return text;
        return text[..(char.IsHighSurrogate(text[max - 1]) ? max - 1 : max)];
    }
}
