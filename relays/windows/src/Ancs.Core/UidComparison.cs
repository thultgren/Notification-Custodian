namespace Custodian.Ancs;

/// <summary>How UIDs behaved for the alerts seen in two sessions.</summary>
/// <param name="SameUid">Alerts that kept their UID.</param>
/// <param name="ChangedUid">Alerts that came back with a different UID.</param>
/// <param name="ReusedUid">UIDs that now point to a different alert.</param>
/// <param name="OnlyInFirst">Alerts that did not come back.</param>
/// <param name="OnlyInSecond">Alerts that are new.</param>
public sealed record UidComparison(int SameUid, int ChangedUid, int ReusedUid, int OnlyInFirst, int OnlyInSecond)
{
    public static UidComparison Compare(
        IReadOnlyDictionary<uint, string> first, IReadOnlyDictionary<uint, string> second)
    {
        int same = 0, changed = 0, onlyFirst = 0, onlySecond = 0;
        var a = first.ToLookup(p => p.Value, p => p.Key);
        var b = second.ToLookup(p => p.Value, p => p.Key);
        foreach (var fingerprint in first.Values.Union(second.Values))
        {
            // Identical alerts share a fingerprint, so pair them by count.
            int countA = a[fingerprint].Count(), countB = b[fingerprint].Count();
            int kept = a[fingerprint].Intersect(b[fingerprint]).Count();
            int paired = Math.Min(countA, countB);
            same += kept;
            changed += paired - kept;
            onlyFirst += countA - paired;
            onlySecond += countB - paired;
        }
        int reused = first.Count(p => second.TryGetValue(p.Key, out var other) && other != p.Value);
        return new UidComparison(same, changed, reused, onlyFirst, onlySecond);
    }
}
