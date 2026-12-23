using System.Buffers.Binary;
using System.Text;
using Custodian.Ancs;
using Custodian.Relay;

/// <summary>Speaks ANCS at the byte level, like an iPhone, and splits answers to fit a small MTU.</summary>
public sealed class FakePhone(string peerId = "phone1", int mtu = 20) : IAncsLink
{
    public sealed record FakeAlert(string App, string Title, string Message = "", string Label = "Clear", byte Category = 0)
    {
        public string Date { get; init; } = DateTime.Now.ToString("yyyyMMdd'T'HHmmss");
    }

    private readonly Lock _gate = new();
    private readonly List<FakeAlert> _alerts = [];
    private readonly Dictionary<uint, FakeAlert> _uids = [];
    private Action<byte[]>? _source, _data;
    private uint _nextUid;

    public string PeerId => peerId;
    public string Name { get; init; } = "Fake iPhone";
    public int? Rssi => -50;
    public int Subscriptions { get; private set; }
    public int MostConcurrentRequests { get; private set; }
    public List<string> Actions { get; } = [];
    public Func<byte[], WriteOutcome?>? Intercept { get; set; }
    public TimeSpan? Offset { get; set; } = TimeZoneInfo.Local.GetUtcOffset(DateTime.UtcNow);
    private int _requests;

    public IReadOnlyList<FakeAlert> Alerts { get { lock (_gate) return [.. _alerts]; } }

    public void Add(FakeAlert alert)
    {
        lock (_gate) { _alerts.Add(alert); if (_source is not null) Announce(alert, preExisting: false); }
    }

    public void Change(FakeAlert before, FakeAlert after)
    {
        lock (_gate)
        {
            _alerts[_alerts.IndexOf(before)] = after;
            var uid = _uids.First(p => p.Value == before).Key;
            _uids[uid] = after;
            Send(1, after, uid, false);
        }
    }

    public void Repeat(FakeAlert alert) { lock (_gate) Send(0, alert, _uids.First(p => p.Value == alert).Key, true); }

    public void Remove(FakeAlert alert)
    {
        lock (_gate)
        {
            _alerts.Remove(alert);
            foreach (var (uid, _) in _uids.Where(p => ReferenceEquals(p.Value, alert)).ToList())
            {
                _uids.Remove(uid);
                Send(2, alert, uid, false);
            }
        }
    }

    private void Announce(FakeAlert alert, bool preExisting)
    {
        _uids[_nextUid] = alert;
        Send(0, alert, _nextUid++, preExisting);
    }

    private void Send(byte kind, FakeAlert alert, uint uid, bool preExisting)
    {
        var packet = new byte[8];
        packet[0] = kind;
        packet[1] = (byte)((preExisting ? 4 : 0) | (alert.Label == "" ? 0 : 16));
        packet[2] = alert.Category;
        packet[3] = 1;
        BinaryPrimitives.WriteUInt32LittleEndian(packet.AsSpan(4), uid);
        _source?.Invoke(packet);
    }

    public Task<bool> SubscribeAsync(Action<byte[]> onSource, Action<byte[]> onData, CancellationToken cancel)
    {
        lock (_gate)
        {
            Subscriptions++;
            (_source, _data) = (onSource, onData);
            _uids.Clear();
            // Start somewhere new each time: UIDs only mean something within a session.
            _nextUid = (uint)Random.Shared.NextInt64(uint.MaxValue - 1000);
            foreach (var alert in _alerts) Announce(alert, preExisting: true);
        }
        return Task.FromResult(true);
    }

    public Task UnsubscribeAsync() { lock (_gate) _source = _data = null; return Task.CompletedTask; }
    public Task<TimeSpan?> ReadUtcOffsetAsync(CancellationToken cancel) => Task.FromResult(Offset);

    public async Task<WriteOutcome> WriteControlPointAsync(byte[] command, CancellationToken cancel)
    {
        if (Intercept?.Invoke(command) is { } outcome) return outcome;
        if (command[0] == 1) return AnswerAppName(command);
        uint uid = BinaryPrimitives.ReadUInt32LittleEndian(command.AsSpan(1));
        FakeAlert? alert;
        lock (_gate) _uids.TryGetValue(uid, out alert);
        if (alert is null) return new WriteOutcome(true, AncsErrors.InvalidParameter);
        if (command[0] == 2)
        {
            lock (Actions) Actions.Add($"{command[5]}:{alert.Title}");
            Remove(alert);
            return WriteOutcome.Ok;
        }
        MostConcurrentRequests = Math.Max(MostConcurrentRequests, Interlocked.Increment(ref _requests));
        var answer = new List<byte>(command[..5]);
        for (int i = 5; i < command.Length;)
        {
            byte id = command[i++];
            int max = ushort.MaxValue;
            if (id is 1 or 2 or 3) { max = command[i] | command[i + 1] << 8; i += 2; }
            string value = id switch
            {
                0 => alert.App, 1 => alert.Title, 3 => alert.Message, 4 => alert.Message.Length.ToString(),
                5 => alert.Date, 7 => alert.Label, _ => "",
            };
            var bytes = Encoding.UTF8.GetBytes(value);
            if (bytes.Length > max) bytes = bytes[..max];
            answer.AddRange([id, (byte)bytes.Length, (byte)(bytes.Length >> 8), .. bytes]);
        }
        _ = Task.Run(async () =>
        {
            await Task.Yield();
            Interlocked.Decrement(ref _requests);
            Stream(answer);
        }, CancellationToken.None);
        await Task.Yield();
        return WriteOutcome.Ok;
    }

    private WriteOutcome AnswerAppName(byte[] command)
    {
        var name = Encoding.UTF8.GetBytes("App " + Encoding.UTF8.GetString(command[1..^2]));
        Stream([.. command[..^1], 0, (byte)name.Length, 0, .. name]);
        return WriteOutcome.Ok;
    }

    private void Stream(IEnumerable<byte> answer) { foreach (var part in answer.Chunk(mtu)) _data?.Invoke(part); }
}
