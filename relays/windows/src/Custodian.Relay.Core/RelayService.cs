using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Custodian.Relay;

public enum HubState { Connecting, Connected, Waiting, Stopped }

public sealed record RelayStatus(HubState Hub, string Detail, IReadOnlyList<string> Phones);

/// <summary>
/// Keeps the hub connection open and runs a PhoneSession for each connected phone.
/// Alerts are never stored: after any interruption, a new ANCS session replays them.
/// </summary>
public sealed class RelayService(
    Uri hub, string token, string relayType, string version, SessionTiming timing, Action<string> log)
{
    private sealed class Phone(IAncsLink link, CancellationToken gone)
    {
        public IAncsLink Link { get; } = link;
        public CancellationToken Gone { get; } = gone;
        public PhoneSession? Session { get; set; }
        public TaskCompletionSource Ended { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
    }

    private sealed class Connection(ClientWebSocket socket, CancellationTokenSource stop)
    {
        public ClientWebSocket Socket { get; } = socket;
        public CancellationTokenSource Stop { get; } = stop;
        public SemaphoreSlim SendLock { get; } = new(1, 1);
        public List<Task> Sessions { get; } = [];
    }

    private readonly Lock _gate = new();
    private readonly Dictionary<string, Phone> _phones = [];
    private Connection? _connection;
    private HubState _state = HubState.Connecting;
    private string _detail = "";

    public TimeSpan FirstRetry { get; init; } = TimeSpan.FromSeconds(1);
    public event Action<RelayStatus>? StatusChanged;

    public RelayStatus Status
    {
        get { lock (_gate) return new(_state, _detail, [.. _phones.Values.Select(p => p.Link.Name)]); }
    }

    private void SetState(HubState state, string detail = "")
    {
        lock (_gate) (_state, _detail) = (state, detail);
        StatusChanged?.Invoke(Status);
    }

    /// <summary>
    /// Serves a phone until `gone` is cancelled. Also ends if the phone stops working,
    /// so that the caller can set up the Bluetooth link again.
    /// </summary>
    public async Task ServePhoneAsync(IAncsLink link, CancellationToken gone)
    {
        var phone = new Phone(link, gone);
        lock (_gate)
        {
            if (!_phones.TryAdd(link.PeerId, phone)) return;
            if (_connection is { } connection) StartSession(connection, phone);
        }
        StatusChanged?.Invoke(Status);
        using (gone.Register(() => phone.Ended.TrySetResult())) await phone.Ended.Task;
        Connection? current;
        lock (_gate)
        {
            _phones.Remove(link.PeerId);
            current = _connection;
        }
        if (current is not null) await SendAsync(current, Messages.PeerDisconnected(link.PeerId));
        StatusChanged?.Invoke(Status);
    }

    /// <summary>Must be called with the gate held.</summary>
    private void StartSession(Connection connection, Phone phone)
    {
        var session = new PhoneSession(phone.Link, m => SendAsync(connection, m), timing, log);
        phone.Session = session;
        connection.Sessions.Add(Task.Run(async () =>
        {
            using var stop = CancellationTokenSource.CreateLinkedTokenSource(connection.Stop.Token, phone.Gone);
            try
            {
                var offset = await phone.Link.ReadUtcOffsetAsync(stop.Token);
                await SendAsync(connection, Messages.PeerConnected(phone.Link, offset));
                await session.RunAsync(stop.Token);
            }
            catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
            catch (Exception e)
            {
                log($"Phone session failed: {e.GetType().Name} 0x{e.HResult:X8}");
                phone.Ended.TrySetResult();
            }
        }));
    }

    /// <summary>Stays connected to the hub. Returns if the hub refuses this relay for good.</summary>
    public async Task RunAsync(CancellationToken cancel)
    {
        var delay = FirstRetry;
        while (!cancel.IsCancellationRequested)
        {
            SetState(HubState.Connecting);
            string problem;
            try
            {
                var (code, reached) = await ConnectOnceAsync(cancel);
                if (reached) delay = FirstRetry;
                if (FinalReason(code) is { } final)
                {
                    log($"The hub refused this relay ({code})");
                    SetState(HubState.Stopped, final);
                    return;
                }
                problem = "The hub closed the connection.";
            }
            catch (OperationCanceledException) when (cancel.IsCancellationRequested) { break; }
            catch (InvalidOperationException e)
            {
                SetState(HubState.Stopped, e.Message);
                return;
            }
            catch (Exception e)
            {
                log($"Hub connection failed: {e.GetType().Name}");
                problem = "Can't reach the hub.";
            }
            SetState(HubState.Waiting, $"{problem} Trying again soon.");
            try { await Task.Delay(delay * (0.75 + Random.Shared.NextDouble() / 2), cancel); }
            catch (OperationCanceledException) { break; }
            delay = TimeSpan.FromSeconds(Math.Min(60, delay.TotalSeconds * 2));
        }
        SetState(HubState.Stopped);
    }

    private static string? FinalReason(int? code) => code switch
    {
        4401 => "The hub no longer knows this relay. Pair it again.",
        4403 => "The hub needs an https:// address.",
        4409 => "Another relay is using this pairing. Pair this one again.",
        4426 => "The hub needs a different version of this app.",
        _ => null,
    };

    private async Task<(int? CloseCode, bool Reached)> ConnectOnceAsync(CancellationToken cancel)
    {
        await HubAddress.RequireSafeAsync(hub, cancel);
        using var socket = new ClientWebSocket();
        socket.Options.SetRequestHeader("Authorization", $"Bearer {token}");
        using (var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel))
        {
            limit.CancelAfter(TimeSpan.FromSeconds(15));
            await socket.ConnectAsync(HubAddress.WebSocket(hub), limit.Token);
        }
        using var stop = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        var connection = new Connection(socket, stop);
        bool reached = false;
        Task? pings = null;
        try
        {
            await SendAsync(connection, Messages.Hello(relayType, version, maxPeers: 8));
            while (await ReceiveAsync(socket, stop.Token) is { } message)
            {
                switch ((string?)message["type"])
                {
                    case "hub.welcome" when !reached:
                        reached = true;
                        int heartbeat = Math.Clamp((int?)message["heartbeat_seconds"] ?? 20, 5, 50);
                        pings = PingAsync(connection, TimeSpan.FromSeconds(heartbeat));
                        lock (_gate)
                        {
                            _connection = connection;
                            foreach (var phone in _phones.Values) StartSession(connection, phone);
                        }
                        SetState(HubState.Connected);
                        break;
                    case "ping": await SendAsync(connection, new JsonObject { ["type"] = "pong" }); break;
                    case "cmd.dismiss": await DismissAsync(connection, message); break;
                    case "cmd.resync": Find(message)?.Resync((bool?)message["immediate"] ?? false); break;
                }
            }
            return ((int?)socket.CloseStatus, reached);
        }
        finally
        {
            lock (_gate)
            {
                _connection = null;
                foreach (var phone in _phones.Values) phone.Session = null;
            }
            stop.Cancel();
            await Task.WhenAll(connection.Sessions);
            if (pings is not null) await pings;
        }
    }

    private PhoneSession? Find(JsonNode message)
    {
        var peer = (string?)message["peer_id"] ?? "";
        lock (_gate) return _phones.GetValueOrDefault(peer)?.Session;
    }

    private async Task DismissAsync(Connection connection, JsonNode message)
    {
        var id = (string?)message["cmd_id"] ?? "";
        if (Find(message) is { } session)
            session.Dismiss(id, (string?)message["session_id"] ?? "", (uint?)message["uid"] ?? 0, (string?)message["expected_label"] ?? "");
        else await SendAsync(connection, Messages.Ack(id, "peer_disconnected"));
    }

    private async Task PingAsync(Connection connection, TimeSpan every)
    {
        try
        {
            while (true)
            {
                await Task.Delay(every, connection.Stop.Token);
                await SendAsync(connection, new JsonObject { ["type"] = "ping" });
            }
        }
        catch (OperationCanceledException) { }
    }

    private static async Task<JsonNode?> ReceiveAsync(ClientWebSocket socket, CancellationToken cancel)
    {
        var buffer = new byte[8192];
        using var message = new MemoryStream();
        // The hub answers every ping, so a long silence means the connection is dead.
        using var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        limit.CancelAfter(TimeSpan.FromSeconds(60));
        while (true)
        {
            var part = await socket.ReceiveAsync(buffer, limit.Token);
            if (part.MessageType == WebSocketMessageType.Close)
            {
                try { await socket.CloseOutputAsync(WebSocketCloseStatus.NormalClosure, null, limit.Token); }
                catch (WebSocketException) { }
                return null;
            }
            message.Write(buffer, 0, part.Count);
            if (message.Length > 64 * 1024) throw new InvalidDataException("Message too long");
            if (!part.EndOfMessage) continue;
            return JsonNode.Parse(message.ToArray()) as JsonObject ?? throw new JsonException("Not an object");
        }
    }

    private static async ValueTask SendAsync(Connection connection, JsonObject message)
    {
        var bytes = Encoding.UTF8.GetBytes(message.ToJsonString());
        try
        {
            await connection.SendLock.WaitAsync(connection.Stop.Token);
            try
            {
                // Cancelling a send breaks the socket, so let one that has started finish.
                if (connection.Socket.State == WebSocketState.Open)
                    await connection.Socket.SendAsync(bytes, WebSocketMessageType.Text, true, CancellationToken.None);
            }
            finally { connection.SendLock.Release(); }
        }
        catch (Exception e) when (e is WebSocketException or OperationCanceledException or ObjectDisposedException)
        {
            // The receive loop notices the lost connection and starts again.
        }
    }
}
