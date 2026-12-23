using System.Buffers.Binary;
using System.Text;

namespace Custodian.Ancs;

/// <summary>GetAppAttributes, used to turn an app ID into the name the user knows.</summary>
public sealed class AppNameAssembler(string appId)
{
    private readonly List<byte> _buffer = [];
    private readonly byte[] _prefix = [1, .. Encoding.UTF8.GetBytes(appId), 0];

    public AssemblyState State { get; private set; } = AssemblyState.NeedMore;
    public string Name { get; private set; } = "";

    public static byte[] Command(string appId) => [1, .. Encoding.UTF8.GetBytes(appId), 0, 0];

    public AssemblyState Append(ReadOnlySpan<byte> fragment)
    {
        if (State != AssemblyState.NeedMore) return State;
        _buffer.AddRange(fragment);
        return State = Parse(_buffer.ToArray());
    }

    private AssemblyState Parse(ReadOnlySpan<byte> data)
    {
        int common = Math.Min(data.Length, _prefix.Length);
        if (!data[..common].SequenceEqual(_prefix.AsSpan(0, common))) return AssemblyState.Invalid;
        var rest = data[common..];
        if (rest.Length >= 1 && rest[0] != 0) return AssemblyState.Invalid;
        if (data.Length < _prefix.Length + 3) return AssemblyState.NeedMore;
        int length = BinaryPrimitives.ReadUInt16LittleEndian(rest[1..]);
        if (rest.Length < 3 + length) return AssemblyState.NeedMore;
        if (rest.Length > 3 + length) return AssemblyState.Invalid;
        Name = Utf8Text.Decode(rest.Slice(3, length));
        return AssemblyState.Complete;
    }
}

public static class Utf8Text
{
    /// <summary>Decodes text that iOS may have cut in the middle of a character.</summary>
    public static string Decode(ReadOnlySpan<byte> bytes)
    {
        // Step back over at most three continuation bytes to the start of the last character.
        int start = bytes.Length - 1;
        while (start > 0 && start > bytes.Length - 4 && (bytes[start] & 0xC0) == 0x80) start--;
        if (start >= 0)
        {
            int size = bytes[start] switch { >= 0xF0 => 4, >= 0xE0 => 3, >= 0xC0 => 2, _ => 1 };
            if (start + size > bytes.Length) bytes = bytes[..start];
        }
        return Encoding.UTF8.GetString(bytes);
    }
}
