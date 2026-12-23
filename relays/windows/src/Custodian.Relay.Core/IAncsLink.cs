namespace Custodian.Relay;

/// <summary>What a Control Point write did. ProtocolError is the ATT error code, if iOS sent one.</summary>
public readonly record struct WriteOutcome(bool Reached, byte? ProtocolError)
{
    public static readonly WriteOutcome Ok = new(true, null);
    public static readonly WriteOutcome Unreachable = new(false, null);
    public bool Succeeded => Reached && ProtocolError is null;
}

/// <summary>
/// The Bluetooth connection to one phone. This is the only part that needs Windows, so
/// everything else can be tested without Bluetooth.
/// </summary>
public interface IAncsLink
{
    /// <summary>Stays the same across reconnects.</summary>
    string PeerId { get; }
    string Name { get; }
    int? Rssi { get; }

    /// <summary>
    /// Clears any earlier subscription, then subscribes to Data Source and then Notification
    /// Source. The handlers may run on any thread, even before this returns.
    /// </summary>
    Task<bool> SubscribeAsync(Action<byte[]> onNotificationSource, Action<byte[]> onDataSource, CancellationToken cancel);
    Task UnsubscribeAsync();
    Task<WriteOutcome> WriteControlPointAsync(byte[] command, CancellationToken cancel);
    Task<TimeSpan?> ReadUtcOffsetAsync(CancellationToken cancel);
}
