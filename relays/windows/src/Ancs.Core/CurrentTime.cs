using System.Buffers.Binary;

namespace Custodian.Ancs;

/// <summary>Reads the Bluetooth Current Time Service, which gives the phone's local clock.</summary>
public static class CurrentTime
{
    public static readonly Guid Service = new("00001805-0000-1000-8000-00805F9B34FB");
    public static readonly Guid CurrentTimeCharacteristic = new("00002A2B-0000-1000-8000-00805F9B34FB");
    public static readonly Guid LocalTimeInformation = new("00002A0F-0000-1000-8000-00805F9B34FB");

    public static bool TryParseLocalTime(ReadOnlySpan<byte> data, out DateTime local)
    {
        local = default;
        if (data.Length < 7) return false;
        int year = BinaryPrimitives.ReadUInt16LittleEndian(data);
        try
        {
            local = new DateTime(year, data[2], data[3], data[4], data[5], data[6], DateTimeKind.Unspecified);
            return true;
        }
        catch (ArgumentOutOfRangeException)
        {
            return false; // Zero means "unknown" for the date fields.
        }
    }

    /// <summary>The UTC offset, including DST. False if either field is unknown or out of range.</summary>
    public static bool TryParseOffset(ReadOnlySpan<byte> data, out TimeSpan offset)
    {
        offset = default;
        if (data.Length < 2) return false;
        var zone = (sbyte)data[0];
        if (zone is < -48 or > 56) return false; // -128 means unknown.
        int? dstQuarters = data[1] switch { 0 => 0, 2 => 2, 4 => 4, 8 => 8, _ => null }; // 255 means unknown.
        if (dstQuarters is null) return false;
        offset = TimeSpan.FromMinutes((zone + dstQuarters.Value) * 15);
        return true;
    }

    /// <summary>Works out the UTC offset from the clock alone, to the nearest 15 minutes.</summary>
    public static TimeSpan InferOffset(DateTime phoneLocal, DateTime utcNow) =>
        TimeSpan.FromMinutes(Math.Round((phoneLocal - utcNow).TotalMinutes / 15, MidpointRounding.AwayFromZero) * 15);
}
