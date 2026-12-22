using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices.WindowsRuntime;
using System.Security.Cryptography;
using System.Threading.Channels;
using Custodian.Ancs;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.GenericAttributeProfile;

namespace Custodian.Probe;

/// <summary>An alert as shown on screen. The text stays in memory.</summary>
internal sealed class Alert(AncsEvent source, AlertReport report)
{
    public uint Uid => source.Uid;
    public AncsCategory Category => source.Category;
    public AncsEventFlags Flags { get; set; } = source.Flags;
    public AlertReport Report { get; } = report;
    public string Title { get; set; } = "";
    public string Message { get; set; } = "";
    public TaskCompletionSource Removed { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
}

/// <summary>One ANCS session: from subscribing until unsubscribing or disconnecting.</summary>
internal sealed class Session(int number)
{
    public SessionReport Report { get; } = new() { Number = number, StartedUtc = DateTime.UtcNow };
    public Stopwatch Clock { get; } = Stopwatch.StartNew();
    public ConcurrentDictionary<uint, Alert> Active { get; } = [];
    public double LastSourceEventMs { get; set; }
    public int PendingFetches;
    public bool Subscribed { get; set; }
    public bool ReplayDone { get; set; }

    /// <summary>UID to fingerprint for every active alert whose text has been read.</summary>
    public Dictionary<uint, string> Snapshot() => Active.Values.Where(a => a.Report.Fingerprint is not null)
        .ToDictionary(a => a.Uid, a => a.Report.Fingerprint!);
}

internal sealed class AncsClient(BluetoothLEDevice device, Report report, bool showText) : IAsyncDisposable
{
    private const double QuietMs = 3000;
    private readonly byte[] _fingerprintKey = RandomNumberGenerator.GetBytes(32);
    private readonly SemaphoreSlim _sessionLock = new(1, 1);
    private readonly SemaphoreSlim _controlPointLock = new(1, 1);
    private readonly Channel<(Session, Alert, bool Modified)> _fetches = Channel.CreateUnbounded<(Session, Alert, bool)>();
    private readonly CancellationTokenSource _stop = new();
    private GattSession? _gattSession;
    private GattDeviceService? _service;
    private GattCharacteristic? _source, _data, _control;
    private volatile Session? _session;
    private Session? _previous;
    private volatile PendingFetch? _pendingFetch;
    private int _sessionCount;

    private sealed record PendingFetch(AttributeResponseAssembler Assembler, TaskCompletionSource<bool> Done);

    public Session? Current => _session;

    public async Task<bool> StartAsync()
    {
        _gattSession = await GattSession.FromDeviceIdAsync(device.BluetoothDeviceId);
        _gattSession.MaintainConnection = true;
        report.Update(() => report.Pairing["maxPduSize"] = (int)_gattSession.MaxPduSize);
        device.ConnectionStatusChanged += OnConnectionChanged;
        device.GattServicesChanged += (_, _) => report.Note("GATT services changed");
        _ = Task.Run(FetchLoopAsync);
        _ = Task.Run(ReplayWatchLoopAsync);
        return await RestartSessionAsync("first start");
    }

    /// <summary>Ends the current session, if any, then starts a new one.</summary>
    public async Task<bool> RestartSessionAsync(string reason)
    {
        await _sessionLock.WaitAsync();
        try
        {
            await EndSessionAsync(reason);
            return await SubscribeAsync();
        }
        catch (Exception e)
        {
            Ui.Problem($"Could not start a notification session: {e.Message} (0x{e.HResult:X8})");
            report.Note($"Session start failed: {e.GetType().Name} 0x{e.HResult:X8}");
            await EndSessionAsync("start failed");
            return false;
        }
        finally { _sessionLock.Release(); }
    }

    private async Task<bool> SubscribeAsync()
    {
        var services = await device.GetGattServicesForUuidAsync(AncsUuids.Service, BluetoothCacheMode.Uncached);
        report.Note($"ANCS discovery: {services.Status}, {services.Services.Count} found");
        if (services.Status != GattCommunicationStatus.Success || services.Services.Count == 0)
        {
            Ui.Problem(services.Status == GattCommunicationStatus.Success
                ? "The iPhone is connected but isn't offering notifications."
                : $"Windows can't reach the iPhone over Bluetooth LE ({services.Status}).");
            return false;
        }
        _service = services.Services[0];
        var open = await _service.OpenAsync(GattSharingMode.SharedReadAndWrite);
        report.Note($"ANCS open: {open}");

        var found = await _service.GetCharacteristicsAsync(BluetoothCacheMode.Uncached);
        report.Note($"Characteristics: {found.Status}, {found.Characteristics.Count} found");
        _source = found.Characteristics.FirstOrDefault(c => c.Uuid == AncsUuids.NotificationSource);
        _data = found.Characteristics.FirstOrDefault(c => c.Uuid == AncsUuids.DataSource);
        _control = found.Characteristics.FirstOrDefault(c => c.Uuid == AncsUuids.ControlPoint);
        if (_source is null || _data is null || _control is null)
        {
            Ui.Problem($"The notification service is incomplete or blocked ({found.Status}, open: {open}). Another app may be using it.");
            return false;
        }

        // Windows may still hold a subscription from an earlier run. Clearing it first
        // makes sure that subscribing starts a new session and a new replay.
        await WriteSubscriptionAsync(_source, GattClientCharacteristicConfigurationDescriptorValue.None, "source off");

        // Alerts can arrive as soon as we subscribe, so everything must be ready first.
        var session = new Session(++_sessionCount);
        _data.ValueChanged += OnDataSource;
        _source.ValueChanged += OnNotificationSource;
        report.Update(() => report.Sessions.Add(session.Report));
        _session = session;

        if (await WriteSubscriptionAsync(_data, GattClientCharacteristicConfigurationDescriptorValue.Notify, "data on") &&
            await WriteSubscriptionAsync(_source, GattClientCharacteristicConfigurationDescriptorValue.Notify, "source on"))
        {
            session.LastSourceEventMs = session.Clock.Elapsed.TotalMilliseconds;
            session.Subscribed = true;
            Ui.Good($"Session {session.Report.Number} started. Collecting the alerts already on the iPhone...");
            return true;
        }
        Ui.Problem("The iPhone refused the subscription. Check that Share System Notifications is on.");
        await EndSessionAsync("subscription refused");
        return false;
    }

    private async Task<bool> WriteSubscriptionAsync(
        GattCharacteristic characteristic, GattClientCharacteristicConfigurationDescriptorValue value, string what)
    {
        var result = await characteristic.WriteClientCharacteristicConfigurationDescriptorWithResultAsync(value);
        report.Note($"Subscribe {what}: {Describe(result)}");
        return result.Status == GattCommunicationStatus.Success;
    }

    private async Task EndSessionAsync(string reason)
    {
        if (_session is { } session)
        {
            _session = null;
            _previous = session.ReplayDone ? session : _previous;
            report.Update(() => session.Report.EndedBecause = reason);
            _pendingFetch?.Done.TrySetResult(false);
        }
        if (_source is { } source)
        {
            source.ValueChanged -= OnNotificationSource;
            if (device.ConnectionStatus == BluetoothConnectionStatus.Connected)
            {
                try { await WriteSubscriptionAsync(source, GattClientCharacteristicConfigurationDescriptorValue.None, "source off"); }
                catch (Exception e) { report.Note($"Unsubscribe failed: 0x{e.HResult:X8}"); }
            }
        }
        if (_data is not null) _data.ValueChanged -= OnDataSource;
        _source = _data = _control = null;
        _service?.Dispose();
        _service = null;
    }

    private void OnConnectionChanged(BluetoothLEDevice sender, object args)
    {
        var status = sender.ConnectionStatus;
        report.Note($"Connection: {status}");
        Ui.Info($"iPhone {status.ToString().ToLowerInvariant()}.");
        _ = Task.Run(async () =>
        {
            if (status == BluetoothConnectionStatus.Disconnected)
            {
                await _sessionLock.WaitAsync();
                try { await EndSessionAsync("disconnected"); }
                finally { _sessionLock.Release(); }
            }
            else if (_session is null && _sessionCount > 0)
            {
                // iOS can take a moment to publish ANCS after reconnecting.
                for (int attempt = 1; attempt <= 5 && _session is null && !_stop.IsCancellationRequested; attempt++)
                {
                    await Task.Delay(TimeSpan.FromSeconds(2 * attempt));
                    if (device.ConnectionStatus != BluetoothConnectionStatus.Connected) return;
                    if (_session is not null || await RestartSessionAsync("reconnected")) return;
                }
            }
        });
    }

    private void OnNotificationSource(GattCharacteristic sender, GattValueChangedEventArgs args)
    {
        if (_session is not { } session) return;
        if (!AncsEvent.TryParse(args.CharacteristicValue.ToArray(), out var e))
        {
            report.Note($"Unreadable event, {args.CharacteristicValue.Length} bytes");
            return;
        }
        double now = session.Clock.Elapsed.TotalMilliseconds;

        if (e.Event == AncsEventId.Removed)
        {
            if (session.Active.TryRemove(e.Uid, out var gone))
            {
                report.Update(() => gone.Report.RemovedMs = now);
                gone.Removed.TrySetResult();
                if (session.ReplayDone) Ui.Info($"Removed: {gone.Report.AppId}");
            }
            return;
        }

        if (session.Active.TryGetValue(e.Uid, out var alert))
        {
            if (e.Event == AncsEventId.Added)
            {
                // iOS has been reported to announce the same alert again mid-session.
                report.Update(() => alert.Report.RepeatedAdds++);
                return;
            }
            alert.Flags = e.Flags;
            report.Update(() => alert.Report.Modifications++);
            QueueFetch(session, alert, modified: true);
            return;
        }

        alert = new Alert(e, new AlertReport
        {
            Uid = e.Uid, ArrivedMs = Math.Round(now), Category = e.Category, Flags = e.Flags.ToString(),
            PreExisting = e.Flags.HasFlag(AncsEventFlags.PreExisting),
        });
        report.Update(() =>
        {
            var r = session.Report;
            r.Alerts.Add(alert.Report);
            r.FirstEventMs ??= now;
            if (session.ReplayDone) return;
            r.ReplayedAlerts++;
            if (!alert.Report.PreExisting) r.ReplayedWithoutPreExistingFlag++;
            if (r.LastReplayEventMs is { } last) r.LongestReplayGapMs = Math.Max(r.LongestReplayGapMs, now - last);
            r.LastReplayEventMs = now;
        });
        session.LastSourceEventMs = now;
        session.Active[e.Uid] = alert;
        QueueFetch(session, alert, modified: false);
    }

    private void QueueFetch(Session session, Alert alert, bool modified)
    {
        Interlocked.Increment(ref session.PendingFetches);
        _fetches.Writer.TryWrite((session, alert, modified));
    }

    private void OnDataSource(GattCharacteristic sender, GattValueChangedEventArgs args)
    {
        if (_pendingFetch is not { } pending) return;
        var state = pending.Assembler.Append(args.CharacteristicValue.ToArray());
        if (state != AssemblyState.NeedMore) pending.Done.TrySetResult(state == AssemblyState.Complete);
    }

    /// <summary>Fetches text one alert at a time. Overlapping requests would mix up the answers.</summary>
    private async Task FetchLoopAsync()
    {
        await foreach (var (session, alert, modified) in _fetches.Reader.ReadAllAsync())
        {
            try
            {
                if (session != _session || !session.Active.ContainsKey(alert.Uid)) continue;
                var values = await FetchAsync(session, alert);
                if (values is not null) Apply(session, alert, values, modified);
            }
            catch (Exception e) { CountFailure(session, $"exception 0x{e.HResult:X8}"); }
            finally { Interlocked.Decrement(ref session.PendingFetches); }
        }
    }

    private async Task<IReadOnlyDictionary<AncsAttribute, string>?> FetchAsync(Session session, Alert alert)
    {
        await _controlPointLock.WaitAsync();
        try
        {
            if (_control is not { } control || session != _session) return null;
            var ids = AncsCommands.AttributesFor(alert.Flags);
            var pending = new PendingFetch(new AttributeResponseAssembler(alert.Uid, ids),
                new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously));
            _pendingFetch = pending;
            var timer = Stopwatch.StartNew();
            var write = await control.WriteValueWithResultAsync(
                AncsCommands.GetNotificationAttributes(alert.Uid, ids).AsBuffer(), GattWriteOption.WriteWithResponse);
            if (write.Status != GattCommunicationStatus.Success)
            {
                CountFailure(session, Describe(write));
                return null;
            }
            if (await Task.WhenAny(pending.Done.Task, Task.Delay(5000)) != pending.Done.Task)
            {
                CountFailure(session, "timeout");
                return null;
            }
            if (!await pending.Done.Task)
            {
                CountFailure(session, session == _session ? "unexpected answer" : "session ended");
                return null;
            }
            report.Update(() =>
            {
                session.Report.AttributeFetches++;
                session.Report.SlowestFetchMs = Math.Max(session.Report.SlowestFetchMs, Math.Round(timer.Elapsed.TotalMilliseconds));
            });
            return pending.Assembler.Attributes;
        }
        finally
        {
            _pendingFetch = null;
            _controlPointLock.Release();
        }
    }

    private string FingerprintOf(IReadOnlyDictionary<AncsAttribute, string> v) => Fingerprint.Compute(_fingerprintKey,
        v[AncsAttribute.AppIdentifier], v[AncsAttribute.Date], v[AncsAttribute.Title],
        v[AncsAttribute.Subtitle], v[AncsAttribute.Message]);

    private void Apply(Session session, Alert alert, IReadOnlyDictionary<AncsAttribute, string> v, bool modified)
    {
        var fingerprint = FingerprintOf(v);
        alert.Title = v[AncsAttribute.Title];
        alert.Message = v[AncsAttribute.Message];
        report.Update(() =>
        {
            var r = alert.Report;
            if (modified && r.Fingerprint is not null && r.Fingerprint != fingerprint) r.ModificationsThatChangedText++;
            r.Fingerprint = fingerprint;
            r.AppId = v[AncsAttribute.AppIdentifier];
            r.DateRaw = v[AncsAttribute.Date];
            r.PositiveLabel = v.GetValueOrDefault(AncsAttribute.PositiveActionLabel);
            r.NegativeLabel = v.GetValueOrDefault(AncsAttribute.NegativeActionLabel);
            r.TitleLength = alert.Title.Length;
            r.MessageLength = alert.Message.Length;
        });
        if (session.ReplayDone)
            Ui.Info($"{(modified ? "Changed" : "New")}: {alert.Report.AppId}{(showText ? $" | {alert.Title}" : "")}  [action: {alert.Report.NegativeLabel ?? "none"}]");
    }

    /// <summary>Decides when the replay has finished: no new alerts for a while and no text left to fetch.</summary>
    private async Task ReplayWatchLoopAsync()
    {
        while (!_stop.IsCancellationRequested)
        {
            await Task.Delay(250);
            if (_session is not { Subscribed: true, ReplayDone: false } session) continue;
            double now = session.Clock.Elapsed.TotalMilliseconds;
            if (now - session.LastSourceEventMs < QuietMs || Volatile.Read(ref session.PendingFetches) > 0) continue;

            var snapshot = session.Snapshot();
            session.ReplayDone = true;
            report.Update(() => session.Report.AllTextFetchedMs = Math.Round(now));
            Ui.Good($"Found {snapshot.Count} alerts on the iPhone.");
            if (_previous is { } previous)
            {
                var result = UidComparison.Compare(previous.Snapshot(), snapshot);
                report.Update(() => report.UidComparisons.Add(new(previous.Report.Number, session.Report.Number, result)));
                Ui.Info($"Compared with session {previous.Report.Number}: {result.SameUid} alerts kept their ID, " +
                        $"{result.ChangedUid} got a new ID, {result.ReusedUid} IDs now mean a different alert.");
            }
            try { report.Save(); }
            catch (IOException e) { Ui.Problem($"Could not save the report: {e.Message}"); }
        }
    }

    public async Task<DismissReport> DismissAsync(Alert alert, IReadOnlyList<string> allowedLabels)
    {
        var outcome = new DismissReport { AppId = alert.Report.AppId, Label = alert.Report.NegativeLabel };
        report.Update(() => report.Dismissals.Add(outcome));
        void Finish(string result, double? removedMs = null) =>
            report.Update(() => { outcome.Result = result; outcome.RemovedAfterMs = removedMs; });

        if (_session is not { } session || !session.Active.TryGetValue(alert.Uid, out var current) || current != alert)
        {
            Finish("not sent: alert no longer active");
            return outcome;
        }
        // Read it again right before acting, to be sure this ID still means the same alert.
        var values = await FetchAsync(session, alert);
        if (values is null || FingerprintOf(values) != alert.Report.Fingerprint)
        {
            Finish("not sent: alert could not be re-checked");
            return outcome;
        }
        var decision = DismissPolicy.Evaluate(alert.Category, alert.Flags,
            values.GetValueOrDefault(AncsAttribute.NegativeActionLabel), allowedLabels);
        if (decision != DismissDecision.Allowed)
        {
            Finish($"not sent: {decision}");
            return outcome;
        }

        await _controlPointLock.WaitAsync();
        try
        {
            if (_control is not { } control || session != _session)
            {
                Finish("not sent: session ended");
                return outcome;
            }
            var timer = Stopwatch.StartNew();
            var write = await control.WriteValueWithResultAsync(
                AncsCommands.PerformNotificationAction(alert.Uid, AncsAction.Negative).AsBuffer(), GattWriteOption.WriteWithResponse);
            if (write.Status != GattCommunicationStatus.Success)
            {
                Finish($"refused: {Describe(write)}");
                return outcome;
            }
            bool removed = await Task.WhenAny(alert.Removed.Task, Task.Delay(10_000)) == alert.Removed.Task;
            Finish(removed ? "confirmed by iPhone" : "accepted, but no removal event in 10 s",
                removed ? Math.Round(timer.Elapsed.TotalMilliseconds) : null);
            return outcome;
        }
        finally { _controlPointLock.Release(); }
    }

    public async Task ReadClockAsync()
    {
        try
        {
            var services = await device.GetGattServicesForUuidAsync(CurrentTime.Service, BluetoothCacheMode.Uncached);
            report.Update(() => report.PhoneClock["service"] = $"{services.Status}, {services.Services.Count} found");
            if (services.Services.Count == 0) return;
            using var service = services.Services[0];
            var found = await service.GetCharacteristicsAsync(BluetoothCacheMode.Uncached);
            foreach (var characteristic in found.Characteristics)
            {
                bool isTime = characteristic.Uuid == CurrentTime.CurrentTimeCharacteristic;
                if (!isTime && characteristic.Uuid != CurrentTime.LocalTimeInformation) continue;
                var read = await characteristic.ReadValueAsync(BluetoothCacheMode.Uncached);
                if (read.Status != GattCommunicationStatus.Success)
                {
                    report.Update(() => report.PhoneClock[isTime ? "currentTime" : "localTimeInfo"] =
                        $"{read.Status}{(read.ProtocolError is { } p ? $" 0x{p:X2}" : "")}");
                    continue;
                }
                var bytes = read.Value.ToArray();
                report.Update(() =>
                {
                    if (isTime)
                        report.PhoneClock["offsetFromClock"] = CurrentTime.TryParseLocalTime(bytes, out var local)
                            ? CurrentTime.InferOffset(local, DateTime.UtcNow).ToString() : "unreadable";
                    else
                        report.PhoneClock["offsetReported"] = CurrentTime.TryParseOffset(bytes, out var offset)
                            ? offset.ToString() : $"unknown ({Convert.ToHexString(bytes)})";
                });
            }
        }
        catch (Exception e) { report.Update(() => report.PhoneClock["error"] = $"0x{e.HResult:X8}"); }
    }

    private void CountFailure(Session session, string what) => report.Update(() =>
        session.Report.FetchFailures[what] = session.Report.FetchFailures.GetValueOrDefault(what) + 1);

    private static string Describe(GattWriteResult result) =>
        $"{result.Status}{(result.ProtocolError is { } p ? $" 0x{p:X2}" : "")}";

    public async ValueTask DisposeAsync()
    {
        _stop.Cancel();
        _fetches.Writer.TryComplete();
        device.ConnectionStatusChanged -= OnConnectionChanged;
        await _sessionLock.WaitAsync();
        try { await EndSessionAsync("probe closed"); }
        finally { _sessionLock.Release(); }
        _gattSession?.Dispose();
        device.Dispose();
    }
}
