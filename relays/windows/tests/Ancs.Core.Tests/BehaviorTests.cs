using Custodian.Ancs;
using Xunit;

public class BehaviorTests
{
    private const AncsEventFlags Negative = AncsEventFlags.NegativeAction;

    [Fact]
    public void NeverAllowsActingOnACall() =>
        Assert.Equal(DismissDecision.IncomingCall,
            DismissPolicy.Evaluate(AncsCategory.IncomingCall, Negative, "Decline", ["Decline", "Clear"]));

    [Theory]
    [InlineData(Negative, "Clear", DismissDecision.Allowed)]
    [InlineData(Negative, "clear ", DismissDecision.Allowed)]
    [InlineData(Negative, "Delete", DismissDecision.LabelNotAllowed)]
    [InlineData(Negative, null, DismissDecision.LabelNotAllowed)]
    [InlineData(AncsEventFlags.None, "Clear", DismissDecision.NoNegativeAction)]
    public void ChecksFlagAndLabel(AncsEventFlags flags, string? label, DismissDecision expected) =>
        Assert.Equal(expected, DismissPolicy.Evaluate(AncsCategory.Social, flags, label, DismissPolicy.DefaultLabels));

    [Fact]
    public void ParsesPhoneClock()
    {
        Assert.True(CurrentTime.TryParseLocalTime([0xEA, 0x07, 12, 22, 16, 5, 9, 2, 0, 0], out var local));
        Assert.Equal(new DateTime(2026, 12, 22, 16, 5, 9), local);
        Assert.Equal(TimeSpan.FromHours(-5), CurrentTime.InferOffset(local, new DateTime(2026, 12, 22, 21, 5, 41)));
        Assert.False(CurrentTime.TryParseLocalTime([0, 0, 0, 0, 0, 0, 0], out _));
    }

    [Fact]
    public void ParsesOffsetAndRejectsUnknowns()
    {
        Assert.True(CurrentTime.TryParseOffset([unchecked((byte)-20), 4], out var newYorkSummer));
        Assert.Equal(TimeSpan.FromHours(-4), newYorkSummer);
        Assert.True(CurrentTime.TryParseOffset([23, 0], out var nepal));
        Assert.Equal(new TimeSpan(5, 45, 0), nepal);
        Assert.False(CurrentTime.TryParseOffset([0x80, 0], out _));
        Assert.False(CurrentTime.TryParseOffset([0, 255], out _));
    }

    [Fact]
    public void FingerprintDependsOnKeyAndFieldBoundaries()
    {
        byte[] key = [1], other = [2];
        Assert.Equal(Fingerprint.Compute(key, "a", null), Fingerprint.Compute(key, "a", ""));
        Assert.NotEqual(Fingerprint.Compute(key, "ab", "c"), Fingerprint.Compute(key, "a", "bc"));
        Assert.NotEqual(Fingerprint.Compute(key, "123456"), Fingerprint.Compute(other, "123456"));
    }

    [Fact]
    public void ComparesUidsAcrossSessions()
    {
        var first = new Dictionary<uint, string> { [1] = "kept", [2] = "moved", [3] = "gone", [4] = "twin", [5] = "twin" };
        var second = new Dictionary<uint, string> { [1] = "kept", [9] = "moved", [3] = "new", [4] = "twin", [6] = "twin" };
        Assert.Equal(new UidComparison(SameUid: 2, ChangedUid: 2, ReusedUid: 1, OnlyInFirst: 1, OnlyInSecond: 1),
            UidComparison.Compare(first, second));
    }
}
