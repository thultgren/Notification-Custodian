using System.Buffers.Binary;

namespace Custodian.Ancs;

/// <summary>Identifiers from Apple's public ANCS specification.</summary>
public static class AncsUuids
{
    public static readonly Guid Service = new("7905F431-B5CE-4E99-A40F-4B1E122D00D0");
    public static readonly Guid NotificationSource = new("9FBF120D-6301-42D9-8C58-25E699A21DBD");
    public static readonly Guid ControlPoint = new("69D1D8F3-45E1-49A8-9821-9BBDFDAAD9D9");
    public static readonly Guid DataSource = new("22EAC6E9-24D6-4BB5-BE44-B36ACE7C7BFB");

    /// <summary>The service UUID in the little-endian order used inside advertising data.</summary>
    public static byte[] ServiceForAdvertising()
    {
        var bytes = Service.ToByteArray(bigEndian: true);
        Array.Reverse(bytes);
        return bytes;
    }
}

public enum AncsEventId : byte { Added = 0, Modified = 1, Removed = 2 }

[Flags]
public enum AncsEventFlags : byte
{
    None = 0,
    Silent = 1 << 0,
    Important = 1 << 1,
    PreExisting = 1 << 2,
    PositiveAction = 1 << 3,
    NegativeAction = 1 << 4,
}

public enum AncsCategory : byte
{
    Other = 0, IncomingCall = 1, MissedCall = 2, Voicemail = 3, Social = 4, Schedule = 5,
    Email = 6, News = 7, HealthAndFitness = 8, BusinessAndFinance = 9, Location = 10, Entertainment = 11,
}

public enum AncsAttribute : byte
{
    AppIdentifier = 0, Title = 1, Subtitle = 2, Message = 3, MessageSize = 4, Date = 5,
    PositiveActionLabel = 6, NegativeActionLabel = 7,
}

public enum AncsAction : byte { Positive = 0, Negative = 1 }

public static class AncsErrors
{
    public const byte UnknownCommand = 0xA0;
    public const byte InvalidCommand = 0xA1;
    /// <summary>Usually means the notification UID no longer exists on the phone.</summary>
    public const byte InvalidParameter = 0xA2;
    public const byte ActionFailed = 0xA3;
}

/// <summary>One 8-byte Notification Source packet.</summary>
public readonly record struct AncsEvent(
    AncsEventId Event, AncsEventFlags Flags, AncsCategory Category, byte CategoryCount, uint Uid)
{
    public const int Size = 8;

    public static bool TryParse(ReadOnlySpan<byte> data, out AncsEvent result)
    {
        result = default;
        if (data.Length != Size || data[0] > (byte)AncsEventId.Removed) return false;
        result = new AncsEvent(
            (AncsEventId)data[0], (AncsEventFlags)data[1], (AncsCategory)data[2], data[3],
            BinaryPrimitives.ReadUInt32LittleEndian(data[4..]));
        return true;
    }
}

/// <summary>Builds Control Point commands.</summary>
public static class AncsCommands
{
    // Every relay must use the same caps. Different truncation would give the
    // same alert a different fingerprint on each relay.
    public const ushort MaxTitleBytes = 128;
    public const ushort MaxSubtitleBytes = 128;
    public const ushort MaxMessageBytes = 512;

    /// <summary>
    /// The attributes to request. Action labels are only requested when the matching
    /// flag is set, so that a missing label can't fail the whole request.
    /// </summary>
    public static AncsAttribute[] AttributesFor(AncsEventFlags flags)
    {
        List<AncsAttribute> ids =
        [
            AncsAttribute.AppIdentifier, AncsAttribute.Title, AncsAttribute.Subtitle,
            AncsAttribute.Message, AncsAttribute.MessageSize, AncsAttribute.Date,
        ];
        if (flags.HasFlag(AncsEventFlags.PositiveAction)) ids.Add(AncsAttribute.PositiveActionLabel);
        if (flags.HasFlag(AncsEventFlags.NegativeAction)) ids.Add(AncsAttribute.NegativeActionLabel);
        return [.. ids];
    }

    public static byte[] GetNotificationAttributes(uint uid, IEnumerable<AncsAttribute> attributes)
    {
        var command = new List<byte> { 0 };
        AddUid(command, uid);
        foreach (var id in attributes)
        {
            command.Add((byte)id);
            ushort? max = id switch
            {
                AncsAttribute.Title => MaxTitleBytes,
                AncsAttribute.Subtitle => MaxSubtitleBytes,
                AncsAttribute.Message => MaxMessageBytes,
                _ => null,
            };
            if (max is { } m)
            {
                command.Add((byte)m);
                command.Add((byte)(m >> 8));
            }
        }
        return [.. command];
    }

    public static byte[] PerformNotificationAction(uint uid, AncsAction action)
    {
        var command = new List<byte> { 2 };
        AddUid(command, uid);
        command.Add((byte)action);
        return [.. command];
    }

    private static void AddUid(List<byte> command, uint uid)
    {
        Span<byte> bytes = stackalloc byte[4];
        BinaryPrimitives.WriteUInt32LittleEndian(bytes, uid);
        command.AddRange(bytes);
    }
}
