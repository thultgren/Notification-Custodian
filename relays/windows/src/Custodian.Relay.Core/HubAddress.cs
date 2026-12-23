using System.Net;
using System.Net.Http.Json;
using System.Net.Sockets;
using System.Text.Json.Nodes;

namespace Custodian.Relay;

/// <summary>The hub's address. Plain http is only allowed on private networks.</summary>
public static class HubAddress
{
    public static Uri Parse(string text)
    {
        text = text.Trim().TrimEnd('/');
        if (!text.Contains("://")) text = "http://" + text;
        if (!Uri.TryCreate(text, UriKind.Absolute, out var uri) || uri.Scheme is not ("http" or "https") || uri.UserInfo != "")
            throw new FormatException("Enter the hub's address, such as http://192.168.1.20:8080");
        return new Uri(uri.GetLeftPart(UriPartial.Path).TrimEnd('/') + "/");
    }

    public static Uri WebSocket(Uri hub) =>
        new UriBuilder(new Uri(hub, "ws/relay")) { Scheme = hub.Scheme == "https" ? "wss" : "ws" }.Uri;

    /// <summary>Stops the token and alerts from crossing the internet unencrypted.</summary>
    public static async Task RequireSafeAsync(Uri hub, CancellationToken cancel)
    {
        if (hub.Scheme == "https") return;
        var addresses = await Dns.GetHostAddressesAsync(hub.DnsSafeHost, cancel);
        if (addresses.Length == 0 || !addresses.All(IsPrivate))
            throw new InvalidOperationException("This hub is on the public internet, so its address must start with https://");
    }

    public static bool IsPrivate(IPAddress address)
    {
        if (address.IsIPv4MappedToIPv6) address = address.MapToIPv4();
        if (IPAddress.IsLoopback(address)) return true;
        if (address.AddressFamily == AddressFamily.InterNetworkV6) return address.IsIPv6UniqueLocal || address.IsIPv6LinkLocal;
        var b = address.GetAddressBytes();
        return b[0] == 10 || (b[0] == 172 && b[1] is >= 16 and < 32) || (b[0] == 192 && b[1] == 168) ||
               (b[0] == 169 && b[1] == 254) || (b[0] == 100 && b[1] is >= 64 and < 128); // The last one is used by Tailscale.
    }

    /// <summary>Swaps a one-time pairing code for this relay's own token.</summary>
    public static async Task<string> PairAsync(HttpClient http, Uri hub, string code, string name, string relayType, CancellationToken cancel)
    {
        await RequireSafeAsync(hub, cancel);
        var body = new JsonObject { ["code"] = code.Trim(), ["name"] = Messages.Cut(name, 64), ["relay_type"] = relayType };
        using var response = await http.PostAsJsonAsync(new Uri(hub, "api/pair"), body, cancel);
        JsonNode? answer = null;
        try { answer = await response.Content.ReadFromJsonAsync<JsonNode>(cancel); }
        catch (Exception e) when (e is System.Text.Json.JsonException or NotSupportedException) { }
        if (response.IsSuccessStatusCode && (string?)answer?["token"] is { Length: > 0 } token) return token;
        throw new InvalidOperationException(answer?["detail"]?.ToString() ?? $"That address didn't answer like a hub ({(int)response.StatusCode}).");
    }
}
