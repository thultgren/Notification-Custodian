using System.Text;
using Custodian.Ancs;
using Xunit;

public class ProtocolTests
{
    [Fact]
    public void ParsesNotificationSourcePacket()
    {
        Assert.True(AncsEvent.TryParse([0, 0x14, 4, 3, 0x78, 0x56, 0x34, 0x12], out var e));
        Assert.Equal(AncsEventId.Added, e.Event);
        Assert.Equal(AncsEventFlags.PreExisting | AncsEventFlags.NegativeAction, e.Flags);
        Assert.Equal(AncsCategory.Social, e.Category);
        Assert.Equal(3, e.CategoryCount);
        Assert.Equal(0x12345678u, e.Uid);
    }

    [Theory]
    [InlineData(new byte[] { })]
    [InlineData(new byte[] { 0, 0, 0, 0, 0, 0, 0 })]
    [InlineData(new byte[] { 0, 0, 0, 0, 0, 0, 0, 0, 0 })]
    [InlineData(new byte[] { 3, 0, 0, 0, 0, 0, 0, 0 })] // Reserved event ID.
    public void RejectsBadPackets(byte[] data) => Assert.False(AncsEvent.TryParse(data, out _));

    [Fact]
    public void AdvertisingUuidIsLittleEndian() =>
        Assert.Equal("D0002D121E4B0FA4994ECEB531F40579", Convert.ToHexString(AncsUuids.ServiceForAdvertising()));

    [Fact]
    public void BuildsAttributeRequest()
    {
        var command = AncsCommands.GetNotificationAttributes(
            0x01020304, AncsCommands.AttributesFor(AncsEventFlags.NegativeAction));
        Assert.Equal("00" + "04030201" + "00" + "018000" + "028000" + "030002" + "04" + "05" + "07",
            Convert.ToHexString(command));
    }

    [Fact]
    public void RequestsLabelsOnlyWhenFlagged()
    {
        Assert.DoesNotContain(AncsAttribute.NegativeActionLabel, AncsCommands.AttributesFor(AncsEventFlags.None));
        Assert.DoesNotContain(AncsAttribute.PositiveActionLabel, AncsCommands.AttributesFor(AncsEventFlags.NegativeAction));
    }

    [Fact]
    public void BuildsNegativeAction() =>
        Assert.Equal("020403020101", Convert.ToHexString(AncsCommands.PerformNotificationAction(0x01020304, AncsAction.Negative)));

    private static readonly AncsAttribute[] Ids = [AncsAttribute.AppIdentifier, AncsAttribute.Title, AncsAttribute.Message];

    private static byte[] Response(uint uid, params (AncsAttribute Id, string Text)[] values)
    {
        var data = new List<byte> { 0 };
        data.AddRange(BitConverter.GetBytes(uid));
        foreach (var (id, text) in values)
        {
            var bytes = Encoding.UTF8.GetBytes(text);
            data.Add((byte)id);
            data.AddRange(BitConverter.GetBytes((ushort)bytes.Length));
            data.AddRange(bytes);
        }
        return [.. data];
    }

    [Fact]
    public void ReassemblesAtEveryFragmentSize()
    {
        var full = Response(7, (AncsAttribute.AppIdentifier, "com.example"), (AncsAttribute.Title, ""),
            (AncsAttribute.Message, "Dinner 🍜 at 7"));
        for (int size = 1; size <= full.Length; size++)
        {
            var assembler = new AttributeResponseAssembler(7, Ids);
            var chunks = full.Chunk(size).ToArray();
            for (int i = 0; i < chunks.Length; i++)
                Assert.Equal(i == chunks.Length - 1 ? AssemblyState.Complete : AssemblyState.NeedMore, assembler.Append(chunks[i]));
            Assert.Equal("Dinner 🍜 at 7", assembler.Attributes[AncsAttribute.Message]);
            Assert.Equal("", assembler.Attributes[AncsAttribute.Title]);
        }
    }

    [Fact]
    public void RejectsAnswerForAnotherNotification() =>
        Assert.Equal(AssemblyState.Invalid, new AttributeResponseAssembler(7, Ids).Append(Response(8, (AncsAttribute.Title, "x"))));

    [Fact]
    public void RejectsUnrequestedOrRepeatedAttributes()
    {
        Assert.Equal(AssemblyState.Invalid, new AttributeResponseAssembler(7, Ids).Append(Response(7, (AncsAttribute.Date, "x"))));
        Assert.Equal(AssemblyState.Invalid, new AttributeResponseAssembler(7, Ids)
            .Append(Response(7, (AncsAttribute.Title, "x"), (AncsAttribute.Title, "y"))));
    }
}
