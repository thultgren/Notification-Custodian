using System.Buffers.Binary;
using System.Text;

namespace Custodian.Ancs;

public enum AssemblyState { NeedMore, Complete, Invalid }

/// <summary>
/// Joins the Data Source fragments that answer one GetNotificationAttributes command.
/// iOS splits long answers at the negotiated MTU, at any byte, and sends no end marker.
/// The answer is complete once every requested attribute has arrived in full.
/// </summary>
public sealed class AttributeResponseAssembler(uint uid, IReadOnlyList<AncsAttribute> requested)
{
    private const int HeaderSize = 5;
    private readonly List<byte> _buffer = [];

    public AssemblyState State { get; private set; } = AssemblyState.NeedMore;
    public IReadOnlyDictionary<AncsAttribute, string> Attributes { get; private set; } =
        new Dictionary<AncsAttribute, string>();

    public AssemblyState Append(ReadOnlySpan<byte> fragment)
    {
        if (State != AssemblyState.NeedMore) return State;
        _buffer.AddRange(fragment);
        return State = Parse(_buffer.ToArray());
    }

    private AssemblyState Parse(ReadOnlySpan<byte> data)
    {
        if (data.Length >= 1 && data[0] != 0) return AssemblyState.Invalid;
        if (data.Length < HeaderSize) return AssemblyState.NeedMore;
        if (BinaryPrimitives.ReadUInt32LittleEndian(data[1..]) != uid) return AssemblyState.Invalid;

        var rest = data[HeaderSize..];
        var values = new Dictionary<AncsAttribute, string>();
        while (values.Count < requested.Count)
        {
            if (rest.Length >= 1)
            {
                var candidate = (AncsAttribute)rest[0];
                if (!requested.Contains(candidate) || values.ContainsKey(candidate)) return AssemblyState.Invalid;
            }
            if (rest.Length < 3) return AssemblyState.NeedMore;
            var id = (AncsAttribute)rest[0];
            int length = BinaryPrimitives.ReadUInt16LittleEndian(rest[1..]);
            if (rest.Length < 3 + length) return AssemblyState.NeedMore;
            values[id] = Encoding.UTF8.GetString(rest.Slice(3, length));
            rest = rest[(3 + length)..];
        }
        if (rest.Length > 0) return AssemblyState.Invalid;
        Attributes = values;
        return AssemblyState.Complete;
    }
}
