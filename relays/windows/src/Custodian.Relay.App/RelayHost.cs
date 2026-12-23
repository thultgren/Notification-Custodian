using System.Reflection;

namespace Custodian.Relay.App;

/// <summary>Runs the relay for the saved settings. Restart it after they change.</summary>
internal sealed class RelayHost(RelayConfig config)
{
    private readonly SemaphoreSlim _lock = new(1, 1);
    private CancellationTokenSource? _stop;
    private Task _running = Task.CompletedTask;
    private readonly Dictionary<ulong, string> _phoneStates = [];

    public static string Version { get; } = Assembly.GetExecutingAssembly().GetName().Version!.ToString(3);
    public RelayStatus? Hub { get; private set; }
    public event Action? Changed;

    public string PhoneState(ulong address) { lock (_phoneStates) return _phoneStates.GetValueOrDefault(address, "Connecting"); }

    public async Task RestartAsync()
    {
        await _lock.WaitAsync();
        try
        {
            _stop?.Cancel();
            await _running;
            _stop?.Dispose();
            _stop = null;
            Hub = null;
            lock (_phoneStates) _phoneStates.Clear();
            if (config.GetToken() is { } token && config.Hub != "")
            {
                _stop = new CancellationTokenSource();
                _running = RunAsync(HubAddress.Parse(config.Hub), token, [.. config.Phones], _stop.Token);
            }
        }
        finally { _lock.Release(); }
        Changed?.Invoke();
    }

    public async Task StopAsync()
    {
        _stop?.Cancel();
        await _running;
    }

    private Task RunAsync(Uri hub, string token, List<PairedDevice> phones, CancellationToken cancel)
    {
        var relay = new RelayService(hub, token, "windows", Version, new SessionTiming(), Log.Write);
        relay.StatusChanged += status => { Hub = status; Changed?.Invoke(); };
        var work = phones.Select(phone => new PhoneWatcher(phone, relay, Log.Write, state =>
        {
            lock (_phoneStates) _phoneStates[phone.Address] = state;
            Changed?.Invoke();
        }).RunAsync(cancel));
        return Task.Run(() => Task.WhenAll([relay.RunAsync(cancel), .. work]), CancellationToken.None);
    }
}
