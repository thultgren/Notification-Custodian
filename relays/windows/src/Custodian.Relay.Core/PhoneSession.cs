using System.Diagnostics;
using System.Security.Cryptography;
using System.Text.Json.Nodes;
using System.Threading.Channels;
using Custodian.Ancs;

namespace Custodian.Relay;

public sealed record SessionTiming
{
    public TimeSpan Quiet { get; init; } = TimeSpan.FromSeconds(3);
    public TimeSpan SnapshotLimit { get; init; } = TimeSpan.FromSeconds(15);
    public TimeSpan FetchTimeout { get; init; } = TimeSpan.FromSeconds(5);
    public TimeSpan ResyncInterval { get; init; } = TimeSpan.FromSeconds(30);
    public TimeSpan RetryAfterFailure { get; init; } = TimeSpan.FromMinutes(5);
    public TimeSpan DismissSpacing { get; init; } = TimeSpan.FromMilliseconds(250);
}

/// <summary>
/// Runs ANCS for one connected phone. One loop owns all state and does one thing at a
/// time, so there is never more than one attribute request in flight. Bluetooth
/// callbacks only add to a queue.
/// </summary>
public sealed class PhoneSession(IAncsLink link, Func<JsonObject, ValueTask> send, SessionTiming timing, Action<string> log)
{
    private const int MaxFetchTries = 3;

    private abstract record Input;
    private sealed record SourceData(string Session, byte[] Data) : Input;
    private sealed record DismissCommand(string Id, string Session, uint Uid, string Label) : Input;
    private sealed record ResyncCommand(bool Immediate) : Input;

    private sealed class Known(AncsEvent source)
    {
        public AncsEvent Source { get; set; } = source;
        public string? NegativeLabel { get; set; }
        public bool Announced { get; set; }
        public bool Queued { get; set; }
        public int Tries { get; set; }
    }

    private sealed record Pending(Func<byte[], AssemblyState> Append, TaskCompletionSource<bool> Done);

    private readonly Channel<Input> _inputs = Channel.CreateUnbounded<Input>();
    private readonly Queue<DismissCommand> _dismissals = [];
    private readonly Queue<uint> _fetches = [];
    private readonly Dictionary<uint, Known> _alerts = [];
    private readonly Dictionary<string, string> _appNames = [];
    private volatile Pending? _pending;
    private string _session = "";
    private long _sessionStart, _lastArrival;
    private bool _inSnapshot, _fetchFailed;
    private long? _resyncAt;

    public string PeerId => link.PeerId;

    public void Dismiss(string id, string session, uint uid, string label) =>
        _inputs.Writer.TryWrite(new DismissCommand(id, session, uid, label));

    public void Resync(bool immediate) => _inputs.Writer.TryWrite(new ResyncCommand(immediate));

    /// <summary>Runs until cancelled. Throws if the phone refuses the subscription.</summary>
    public async Task RunAsync(CancellationToken cancel)
    {
        try
        {
            await StartSessionAsync(cancel);
            while (true)
            {
                cancel.ThrowIfCancellationRequested();
                while (_inputs.Reader.TryRead(out var input)) await HandleAsync(input);

                if (_resyncAt is { } at && Stopwatch.GetTimestamp() >= at) await StartSessionAsync(cancel);
                // Dismissals go first: the hub only waits 3 seconds for an answer.
                else if (_dismissals.TryDequeue(out var dismissal)) await DismissAsync(dismissal, cancel);
                else if (_fetches.TryDequeue(out var uid)) await FetchAsync(uid, cancel);
                else
                {
                    if (_inSnapshot && Stopwatch.GetElapsedTime(_lastArrival) >= timing.Quiet) await EndSnapshotAsync();
                    await WaitAsync(cancel);
                }
                if (_inSnapshot && Stopwatch.GetElapsedTime(_sessionStart) >= timing.SnapshotLimit)
                {
                    _fetchFailed = true;
                    await EndSnapshotAsync();
                }
            }
        }
        finally
        {
            try { await link.UnsubscribeAsync(); }
            catch (Exception e) { log($"Unsubscribe failed: {e.GetType().Name}"); }
        }
    }

    private async Task WaitAsync(CancellationToken cancel)
    {
        TimeSpan? wait = null;
        void Consider(TimeSpan time) => wait = wait is { } w && w < time ? w : time;
        if (_inSnapshot)
        {
            Consider(timing.Quiet - Stopwatch.GetElapsedTime(_lastArrival));
            Consider(timing.SnapshotLimit - Stopwatch.GetElapsedTime(_sessionStart));
        }
        if (_resyncAt is { } at) Consider(Stopwatch.GetElapsedTime(Stopwatch.GetTimestamp(), at));

        var input = _inputs.Reader.WaitToReadAsync(cancel).AsTask();
        if (wait is not { } limit) await input;
        else if (limit > TimeSpan.Zero) await Task.WhenAny(input, Task.Delay(limit + TimeSpan.FromMilliseconds(5), cancel));
    }

    private async Task StartSessionAsync(CancellationToken cancel)
    {
        _resyncAt = null;
        _session = Convert.ToHexStringLower(RandomNumberGenerator.GetBytes(8));
        _alerts.Clear();
        _fetches.Clear();
        _appNames.Clear();
        _fetchFailed = false;
        _inSnapshot = true;
        _sessionStart = Stopwatch.GetTimestamp();
        await send(Messages.SnapshotBegin(link.PeerId, _session));

        string session = _session;
        bool subscribed = await link.SubscribeAsync(
            data => _inputs.Writer.TryWrite(new SourceData(session, data)), OnDataSource, cancel);
        if (!subscribed) throw new IOException("The phone refused the notification subscription");
        _lastArrival = Stopwatch.GetTimestamp();
        log("Session started");
    }

    private async Task EndSnapshotAsync()
    {
        _inSnapshot = false;
        await send(Messages.SnapshotEnd(link.PeerId, _session, !_fetchFailed));
        log($"Snapshot {(_fetchFailed ? "incomplete" : "complete")}: {_alerts.Count} alerts");
        if (_fetchFailed) RequestResync(timing.RetryAfterFailure);
    }

    private void RequestResync(TimeSpan minimumAge)
    {
        long at = _sessionStart + (long)(minimumAge.TotalSeconds * Stopwatch.Frequency);
        _resyncAt = _resyncAt is { } earlier ? Math.Min(earlier, at) : at;
    }

    private async Task HandleAsync(Input input)
    {
        switch (input)
        {
            case ResyncCommand resync:
                RequestResync(resync.Immediate ? TimeSpan.Zero : timing.ResyncInterval);
                break;
            case DismissCommand dismissal:
                _dismissals.Enqueue(dismissal);
                break;
            // Ignore events that were still queued from an older session.
            case SourceData source when source.Session == _session:
                if (AncsEvent.TryParse(source.Data, out var e)) await HandleSourceAsync(e);
                break;
        }
    }

    private async Task HandleSourceAsync(AncsEvent e)
    {
        if (e.Event == AncsEventId.Removed)
        {
            if (_alerts.Remove(e.Uid, out var gone) && gone.Announced)
                await send(Messages.Removed(link.PeerId, _session, e.Uid));
            return;
        }
        if (_alerts.TryGetValue(e.Uid, out var known))
        {
            // iOS may announce an alert again in the same session. Only a change needs a new fetch.
            if (e.Event == AncsEventId.Added && known.Announced) return;
            known.Source = e;
            known.Tries = 0;
        }
        else
        {
            _alerts[e.Uid] = known = new Known(e);
            if (e.Flags.HasFlag(AncsEventFlags.PreExisting)) _lastArrival = Stopwatch.GetTimestamp();
        }
        Queue(e.Uid, known);
    }

    private void Queue(uint uid, Known known)
    {
        if (known.Queued) return;
        known.Queued = true;
        _fetches.Enqueue(uid);
    }

    private async Task FetchAsync(uint uid, CancellationToken cancel)
    {
        if (!_alerts.TryGetValue(uid, out var known)) return;
        known.Queued = false;
        var source = known.Source;
        var ids = AncsCommands.AttributesFor(source.Flags);
        var assembler = new AttributeResponseAssembler(uid, ids);
        var (ok, gone) = await RequestAsync(
            AncsCommands.GetNotificationAttributes(uid, ids), data => assembler.Append(data), cancel);
        if (gone)
        {
            _alerts.Remove(uid);
            if (known.Announced) await send(Messages.Removed(link.PeerId, _session, uid));
            return;
        }
        if (!ok)
        {
            if (++known.Tries < MaxFetchTries) Queue(uid, known);
            else
            {
                log("Could not read an alert's text");
                _fetchFailed = true;
                if (!_inSnapshot) RequestResync(timing.RetryAfterFailure);
            }
            return;
        }
        var appId = assembler.Attributes[AncsAttribute.AppIdentifier];
        if (!_appNames.TryGetValue(appId, out var appName))
        {
            var name = new AppNameAssembler(appId);
            await RequestAsync(AppNameAssembler.Command(appId), data => name.Append(data), cancel);
            _appNames[appId] = appName = name.Name; // Empty if it failed. It is only for display.
        }
        known.NegativeLabel = assembler.Attributes.GetValueOrDefault(AncsAttribute.NegativeActionLabel);
        await send(Messages.Alert(link.PeerId, _session, source, known.Announced, appName, assembler.Attributes));
        known.Announced = true;
    }

    private async Task<(bool Ok, bool Gone)> RequestAsync(byte[] command, Func<byte[], AssemblyState> append, CancellationToken cancel)
    {
        var pending = new Pending(append, new(TaskCreationOptions.RunContinuationsAsynchronously));
        _pending = pending;
        try
        {
            var write = await link.WriteControlPointAsync(command, cancel);
            if (!write.Succeeded) return (false, write.ProtocolError == AncsErrors.InvalidParameter);
            return (await pending.Done.Task.WaitAsync(timing.FetchTimeout, cancel), false);
        }
        catch (TimeoutException) { return (false, false); }
        finally { _pending = null; }
    }

    private void OnDataSource(byte[] data)
    {
        if (_pending is not { } pending) return;
        lock (pending)
        {
            var state = pending.Append(data);
            if (state != AssemblyState.NeedMore) pending.Done.TrySetResult(state == AssemblyState.Complete);
        }
    }

    private async Task DismissAsync(DismissCommand command, CancellationToken cancel)
    {
        string? refusal = null;
        if (command.Session != _session) refusal = "stale_session";
        else if (!_alerts.TryGetValue(command.Uid, out var known)) refusal = "uid_gone";
        // Checked here as well as in the hub. Nothing may ever decline a call.
        else if (known.Source.Category == AncsCategory.IncomingCall ||
                 !known.Source.Flags.HasFlag(AncsEventFlags.NegativeAction) ||
                 known.NegativeLabel is null || Messages.Cut(known.NegativeLabel, 64) != command.Label)
            refusal = "label_not_allowed";
        if (refusal is not null)
        {
            await send(Messages.Ack(command.Id, refusal));
            return;
        }
        var write = await link.WriteControlPointAsync(
            AncsCommands.PerformNotificationAction(command.Uid, AncsAction.Negative), cancel);
        await send(write switch
        {
            { Succeeded: true } => Messages.Ack(command.Id, "ok"),
            { ProtocolError: AncsErrors.InvalidParameter } => Messages.Ack(command.Id, "uid_gone"),
            { Reached: false } => Messages.Ack(command.Id, "peer_disconnected"),
            _ => Messages.Ack(command.Id, "error", $"0x{write.ProtocolError:X2}"),
        });
        await Task.Delay(timing.DismissSpacing, cancel);
    }
}
