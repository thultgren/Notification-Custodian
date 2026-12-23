using System.Collections.Concurrent;
using System.Net;
using System.Text.Json.Nodes;
using Custodian.Ancs;
using Custodian.Relay;
using Xunit;
using Alert = FakePhone.FakeAlert;

public sealed class PhoneSessionTests : IAsyncDisposable
{
    private static readonly SessionTiming Fast = new()
    {
        Quiet = TimeSpan.FromMilliseconds(60), SnapshotLimit = TimeSpan.FromSeconds(5),
        FetchTimeout = TimeSpan.FromMilliseconds(100), ResyncInterval = TimeSpan.FromMilliseconds(400),
        RetryAfterFailure = TimeSpan.FromMinutes(1), DismissSpacing = TimeSpan.Zero,
    };
    private readonly FakePhone _phone = new();
    private readonly ConcurrentQueue<JsonObject> _sent = [];
    private readonly CancellationTokenSource _stop = new();
    private Task _run = Task.CompletedTask;
    private PhoneSession _session = null!;

    private void Start(SessionTiming? timing = null)
    {
        _session = new PhoneSession(_phone, m => { _sent.Enqueue(m); return ValueTask.CompletedTask; }, timing ?? Fast, _ => { });
        _run = Task.Run(() => _session.RunAsync(_stop.Token));
    }

    public async ValueTask DisposeAsync()
    {
        _stop.Cancel();
        try { await _run; } catch (OperationCanceledException) { }
        Assert.True(_phone.MostConcurrentRequests <= 1);
    }

    private List<JsonObject> Of(string type, string? kind = null) =>
        [.. _sent.Where(m => (string?)m["type"] == type && (kind is null || (string?)m["event"] == kind))];

    private async Task<JsonObject> WaitFor(string type, int count = 1, string? kind = null)
    {
        for (int i = 0; i < 400; i++)
        {
            if (Of(type, kind) is { } found && found.Count >= count) return found[count - 1];
            if (_run.IsFaulted) await _run;
            await Task.Delay(10);
        }
        throw new TimeoutException($"No {type} {kind} #{count}");
    }

    [Fact]
    public async Task SendsASnapshotInOrder()
    {
        for (int i = 0; i < 20; i++) _phone.Add(new Alert("com.example", $"Alert {i}", new string('x', 300)));
        Start();
        var end = await WaitFor("snapshot.end");
        Assert.True((bool)end["complete"]!);
        Assert.Equal("snapshot.begin", (string?)_sent.First()["type"]);
        var alerts = Of("ancs.event", "added");
        Assert.Equal(Enumerable.Range(0, 20).Select(i => $"Alert {i}"), alerts.Select(a => (string?)a["title"]));
        Assert.All(alerts, a => Assert.Equal((string?)end["session_id"], (string?)a["session_id"]));
        Assert.Equal("App com.example", (string?)alerts[0]["app_name"]);
        Assert.Equal(["pre_existing", "negative_action"], alerts[0]["flags"]!.AsArray().Select(f => (string?)f));
    }

    [Fact]
    public async Task SendsLiveChanges()
    {
        Start();
        await WaitFor("snapshot.end");
        var before = new Alert("com.espn", "3rd quarter");
        var after = before with { Title = "Final" };
        _phone.Add(before);
        await WaitFor("ancs.event", 1, "added");
        _phone.Repeat(before); // iOS does this sometimes. It isn't news.
        _phone.Change(before, after);
        Assert.Equal("Final", (string?)(await WaitFor("ancs.event", 1, "modified"))["title"]);
        _phone.Remove(after);
        await WaitFor("ancs.event", 1, "removed");
        Assert.Single(Of("ancs.event", "added"));
    }

    [Fact]
    public async Task CutsLongTextBetweenCharacters()
    {
        _phone.Add(new Alert("com.example", new string('a', 126) + "🍜"));
        Start();
        Assert.Equal(new string('a', 126), (string?)(await WaitFor("ancs.event"))["title"]);
    }

    [Fact]
    public async Task DismissesOnlyWhatWasAskedFor()
    {
        _phone.Add(new Alert("com.example", "Go"));
        _phone.Add(new Alert("com.apple.mobilephone", "Mom", Label: "Decline", Category: 1));
        _phone.Add(new Alert("com.example", "Stay"));
        Start();
        await WaitFor("snapshot.end");
        var alerts = Of("ancs.event", "added");
        string session = (string)alerts[0]["session_id"]!;
        uint Uid(int i) => (uint)alerts[i]["uid"]!;

        _session.Dismiss("stale", "old-session", Uid(2), "Clear");
        _session.Dismiss("unknown", session, Uid(2) + 500, "Clear");
        _session.Dismiss("label", session, Uid(2), "Delete");
        _session.Dismiss("call", session, Uid(1), "Decline");
        _session.Dismiss("good", session, Uid(0), "Clear");
        await WaitFor("cmd.ack", 5);
        Assert.Equal(
            ["stale:stale_session", "unknown:uid_gone", "label:label_not_allowed", "call:label_not_allowed", "good:ok"],
            Of("cmd.ack").Select(a => $"{a["cmd_id"]}:{a["status"]}"));
        Assert.Equal(["1:Go"], _phone.Actions);
        await WaitFor("ancs.event", 1, "removed");
    }

    [Theory]
    [InlineData(true, AncsErrors.InvalidParameter, "uid_gone")]
    [InlineData(true, AncsErrors.ActionFailed, "error")]
    [InlineData(false, null, "peer_disconnected")]
    public async Task ReportsFailedDismissals(bool reached, byte? error, string status)
    {
        _phone.Add(new Alert("com.example", "Go"));
        _phone.Intercept = c => c[0] == 2 ? new WriteOutcome(reached, error) : null;
        Start();
        await WaitFor("snapshot.end");
        var alert = Of("ancs.event")[0];
        _session.Dismiss("c", (string)alert["session_id"]!, (uint)alert["uid"]!, "Clear");
        Assert.Equal(status, (string?)(await WaitFor("cmd.ack"))["status"]);
    }

    [Fact]
    public async Task UnreadableAlertMakesTheSnapshotIncomplete()
    {
        _phone.Add(new Alert("com.example", "Lost"));
        _phone.Add(new Alert("com.example", "Fine"));
        int requests = 0;
        uint? lost = null;
        _phone.Intercept = c =>
        {
            if (c[0] != 0) return null;
            uint uid = BitConverter.ToUInt32(c, 1);
            lost ??= uid;
            if (uid != lost) return null;
            requests++;
            return WriteOutcome.Ok; // Accepted, but never answered.
        };
        Start();
        Assert.False((bool)(await WaitFor("snapshot.end"))["complete"]!);
        Assert.Equal(3, requests);
        Assert.Equal(["Fine"], Of("ancs.event").Select(a => (string?)a["title"]));
    }

    [Fact]
    public async Task VanishedAlertDoesNotSpoilTheSnapshot()
    {
        _phone.Add(new Alert("com.example", "Gone"));
        _phone.Intercept = c => c[0] == 0 ? new WriteOutcome(true, AncsErrors.InvalidParameter) : null;
        Start();
        Assert.True((bool)(await WaitFor("snapshot.end"))["complete"]!);
        Assert.Empty(Of("ancs.event"));
    }

    [Fact]
    public async Task ResyncIsLimitedUnlessImmediate()
    {
        Start();
        await WaitFor("snapshot.end");
        for (int i = 0; i < 5; i++) _session.Resync(immediate: false);
        await Task.Delay(100);
        Assert.Equal(1, _phone.Subscriptions);
        await WaitFor("snapshot.end", 2);
        _session.Resync(immediate: true);
        await WaitFor("snapshot.end", 3);
        Assert.Equal(3, _phone.Subscriptions);
        Assert.Equal(3, Of("snapshot.begin").Select(m => (string?)m["session_id"]).Distinct().Count());
    }

    [Fact]
    public async Task SnapshotHasATimeLimit()
    {
        for (int i = 0; i < 50; i++) _phone.Add(new Alert("com.example", $"{i}"));
        _phone.Intercept = c => { if (c[0] == 0) Thread.Sleep(20); return null; };
        Start(Fast with { SnapshotLimit = TimeSpan.FromMilliseconds(150) });
        Assert.False((bool)(await WaitFor("snapshot.end"))["complete"]!);
        await WaitFor("ancs.event", 50); // The rest still arrive.
    }

    [Theory]
    [InlineData("192.168.1.5:8080", "ws://192.168.1.5:8080/ws/relay")]
    [InlineData(" https://hub.example.com/ ", "wss://hub.example.com/ws/relay")]
    [InlineData("https://example.com/hub", "wss://example.com/hub/ws/relay")]
    public void BuildsTheSocketAddress(string text, string expected) =>
        Assert.Equal(expected, HubAddress.WebSocket(HubAddress.Parse(text)).ToString());

    [Fact]
    public async Task RefusesPlainHttpOnThePublicInternet()
    {
        await Assert.ThrowsAsync<InvalidOperationException>(() =>
            HubAddress.RequireSafeAsync(HubAddress.Parse("http://8.8.8.8"), TestContext.Current.CancellationToken));
        await HubAddress.RequireSafeAsync(HubAddress.Parse("http://100.101.1.2"), TestContext.Current.CancellationToken);
        Assert.False(HubAddress.IsPrivate(IPAddress.Parse("172.32.0.1")));
        foreach (var bad in new[] { "", "ftp://x", "http://" })
            Assert.Throws<FormatException>(() => HubAddress.Parse(bad));
    }

    [Fact]
    public void AppNamesReassemble()
    {
        byte[] answer = [1, .. "com.x"u8, 0, 0, 4, 0, .. "Name"u8];
        foreach (int size in Enumerable.Range(1, answer.Length))
        {
            var assembler = new AppNameAssembler("com.x");
            foreach (var part in answer.Chunk(size)) assembler.Append(part);
            Assert.Equal((AssemblyState.Complete, "Name"), (assembler.State, assembler.Name));
        }
        Assert.Equal(AssemblyState.Invalid, new AppNameAssembler("com.y").Append(answer));
    }
}
