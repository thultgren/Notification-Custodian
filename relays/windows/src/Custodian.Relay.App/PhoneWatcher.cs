using System.Diagnostics;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.GenericAttributeProfile;
using Windows.Devices.Enumeration;

namespace Custodian.Relay.App;

internal sealed record PairedDevice(string Id, string Name, ulong Address);

/// <summary>Keeps one chosen iPhone connected, and hands it to the relay whenever ANCS is there.</summary>
internal sealed class PhoneWatcher(PairedDevice phone, RelayService relay, Action<string> log, Action<string> report)
{
    public static async Task<List<PairedDevice>> FindPairedAsync()
    {
        var result = new Dictionary<ulong, PairedDevice>();
        foreach (var info in await DeviceInformation.FindAllAsync(BluetoothLEDevice.GetDeviceSelectorFromPairingState(true)))
        {
            using var device = await BluetoothLEDevice.FromIdAsync(info.Id);
            if (device is not null) result[device.BluetoothAddress] = new(info.Id, info.Name, device.BluetoothAddress);
        }
        // An iPhone can be listed as classic Bluetooth only, but still answer on Low Energy.
        foreach (var info in await DeviceInformation.FindAllAsync(BluetoothDevice.GetDeviceSelectorFromPairingState(true)))
        {
            using var device = await BluetoothDevice.FromIdAsync(info.Id);
            if (device is not null) result.TryAdd(device.BluetoothAddress, new("", info.Name, device.BluetoothAddress));
        }
        return [.. result.Values.OrderBy(d => d.Name)];
    }

    public static bool PhoneLinkIsRunning() =>
        Process.GetProcesses().Any(p => p.ProcessName is "PhoneExperienceHost" or "YourPhone");

    public async Task RunAsync(CancellationToken cancel)
    {
        var delay = TimeSpan.FromSeconds(2);
        while (!cancel.IsCancellationRequested)
        {
            bool served = false;
            try { served = await ServeOnceAsync(cancel); }
            catch (OperationCanceledException) when (cancel.IsCancellationRequested) { break; }
            catch (Exception e)
            {
                log($"Bluetooth error: {e.GetType().Name} 0x{e.HResult:X8}");
                report("Bluetooth error. Trying again.");
            }
            delay = served ? TimeSpan.FromSeconds(2) : TimeSpan.FromSeconds(Math.Min(30, delay.TotalSeconds * 2));
            try { await Task.Delay(delay, cancel); }
            catch (OperationCanceledException) { break; }
        }
    }

    private async Task<bool> ServeOnceAsync(CancellationToken cancel)
    {
        using var device = phone.Id != ""
            ? await BluetoothLEDevice.FromIdAsync(phone.Id).AsTask(cancel)
            : await BluetoothLEDevice.FromBluetoothAddressAsync(phone.Address).AsTask(cancel);
        if (device is null)
        {
            report("Not found. Is it still paired in Windows Settings?");
            return false;
        }
        using var session = await GattSession.FromDeviceIdAsync(device.BluetoothDeviceId).AsTask(cancel);
        session.MaintainConnection = true;

        using var gone = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        void OnConnection(BluetoothLEDevice sender, object _)
        {
            if (sender.ConnectionStatus == BluetoothConnectionStatus.Disconnected) TryCancel(gone);
        }
        var (link, problem) = await WindowsAncsLink.OpenAsync(device);
        if (link is null)
        {
            report(problem);
            // Give Windows time to connect while MaintainConnection is on.
            await Task.Delay(TimeSpan.FromSeconds(10), cancel);
            return false;
        }
        using (link)
        {
            device.ConnectionStatusChanged += OnConnection;
            try
            {
                if (device.ConnectionStatus == BluetoothConnectionStatus.Disconnected) return false;
                log("Phone connected");
                report("Connected");
                var timer = Stopwatch.StartNew();
                await relay.ServePhoneAsync(link, gone.Token);
                log("Phone disconnected");
                report("Out of range");
                return timer.Elapsed > TimeSpan.FromSeconds(30);
            }
            finally { device.ConnectionStatusChanged -= OnConnection; }
        }
    }

    private static void TryCancel(CancellationTokenSource source)
    {
        try { source.Cancel(); }
        catch (ObjectDisposedException) { }
    }
}
