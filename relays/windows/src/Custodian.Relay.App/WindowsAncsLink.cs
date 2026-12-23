using System.Runtime.InteropServices.WindowsRuntime;
using Custodian.Ancs;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.GenericAttributeProfile;

namespace Custodian.Relay.App;

/// <summary>ANCS over WinRT, for an iPhone that is paired in Windows Settings.</summary>
internal sealed class WindowsAncsLink : IAncsLink, IDisposable
{
    private const GattClientCharacteristicConfigurationDescriptorValue On = GattClientCharacteristicConfigurationDescriptorValue.Notify;
    private const GattClientCharacteristicConfigurationDescriptorValue Off = GattClientCharacteristicConfigurationDescriptorValue.None;

    private readonly BluetoothLEDevice _device;
    private readonly GattDeviceService _service;
    private readonly GattCharacteristic _source, _data, _control;
    private Action<byte[]>? _onSource, _onData;

    private WindowsAncsLink(BluetoothLEDevice device, GattDeviceService service,
        GattCharacteristic source, GattCharacteristic data, GattCharacteristic control)
    {
        (_device, _service, _source, _data, _control) = (device, service, source, data, control);
        _source.ValueChanged += OnSource;
        _data.ValueChanged += OnData;
    }

    public string PeerId => _device.BluetoothAddress.ToString("x12");
    public string Name => _device.Name;
    public int? Rssi => null; // Windows doesn't report it for connected devices.

    /// <summary>Returns null, with the reason, if the phone isn't offering ANCS.</summary>
    public static async Task<(WindowsAncsLink? Link, string Problem)> OpenAsync(BluetoothLEDevice device)
    {
        var services = await device.GetGattServicesForUuidAsync(AncsUuids.Service, BluetoothCacheMode.Uncached);
        if (services.Status != GattCommunicationStatus.Success) return (null, "Out of range");
        if (services.Services.Count == 0) return (null, "Turn on Share System Notifications on the iPhone");
        var service = services.Services[0];
        await service.OpenAsync(GattSharingMode.SharedReadAndWrite);
        var found = await service.GetCharacteristicsAsync(BluetoothCacheMode.Uncached);
        GattCharacteristic? Find(Guid id) => found.Characteristics.FirstOrDefault(c => c.Uuid == id);
        if (Find(AncsUuids.NotificationSource) is { } source && Find(AncsUuids.DataSource) is { } data &&
            Find(AncsUuids.ControlPoint) is { } control)
            return (new WindowsAncsLink(device, service, source, data, control), "");
        service.Dispose();
        return (null, "Another app, such as Phone Link, may be using its notifications");
    }

    public async Task<bool> SubscribeAsync(Action<byte[]> onNotificationSource, Action<byte[]> onDataSource, CancellationToken cancel)
    {
        // Windows can keep a subscription from an earlier run. Turning it off first makes
        // sure that turning it on starts a new session, with a replay.
        await SetAsync(_source, Off, cancel);
        (_onSource, _onData) = (onNotificationSource, onDataSource);
        return await SetAsync(_data, On, cancel) && await SetAsync(_source, On, cancel);
    }

    public async Task UnsubscribeAsync()
    {
        (_onSource, _onData) = (null, null);
        if (_device.ConnectionStatus == BluetoothConnectionStatus.Connected) await SetAsync(_source, Off, CancellationToken.None);
    }

    private static async Task<bool> SetAsync(GattCharacteristic c, GattClientCharacteristicConfigurationDescriptorValue value, CancellationToken cancel)
    {
        var result = await c.WriteClientCharacteristicConfigurationDescriptorWithResultAsync(value).AsTask(cancel);
        return result.Status == GattCommunicationStatus.Success;
    }

    public async Task<WriteOutcome> WriteControlPointAsync(byte[] command, CancellationToken cancel)
    {
        try
        {
            var result = await _control.WriteValueWithResultAsync(command.AsBuffer(), GattWriteOption.WriteWithResponse).AsTask(cancel);
            return new WriteOutcome(result.Status is GattCommunicationStatus.Success or GattCommunicationStatus.ProtocolError, result.ProtocolError);
        }
        catch (Exception e) when (e is not OperationCanceledException) { return WriteOutcome.Unreachable; }
    }

    public async Task<TimeSpan?> ReadUtcOffsetAsync(CancellationToken cancel)
    {
        try
        {
            var services = await _device.GetGattServicesForUuidAsync(CurrentTime.Service, BluetoothCacheMode.Uncached).AsTask(cancel);
            if (services.Services.Count == 0) return null;
            using var service = services.Services[0];
            var found = await service.GetCharacteristicsAsync(BluetoothCacheMode.Uncached).AsTask(cancel);
            async Task<byte[]?> Read(Guid id)
            {
                if (found.Characteristics.FirstOrDefault(c => c.Uuid == id) is not { } c) return null;
                var read = await c.ReadValueAsync(BluetoothCacheMode.Uncached).AsTask(cancel);
                return read.Status == GattCommunicationStatus.Success ? read.Value.ToArray() : null;
            }
            if (await Read(CurrentTime.LocalTimeInformation) is { } info && CurrentTime.TryParseOffset(info, out var offset)) return offset;
            if (await Read(CurrentTime.CurrentTimeCharacteristic) is { } time && CurrentTime.TryParseLocalTime(time, out var local))
                return CurrentTime.InferOffset(local, DateTime.UtcNow);
        }
        catch (Exception e) when (e is not OperationCanceledException) { }
        return null; // The hub then uses the phone's home time zone.
    }

    private void OnSource(GattCharacteristic sender, GattValueChangedEventArgs e) => _onSource?.Invoke(e.CharacteristicValue.ToArray());
    private void OnData(GattCharacteristic sender, GattValueChangedEventArgs e) => _onData?.Invoke(e.CharacteristicValue.ToArray());

    public void Dispose()
    {
        _source.ValueChanged -= OnSource;
        _data.ValueChanged -= OnData;
        _service.Dispose();
    }
}
