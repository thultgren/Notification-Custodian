using System.Text.Json;
using System.Text.Json.Serialization;
using Custodian.Ancs;

namespace Custodian.Probe;

/// <summary>
/// The file the user shares. It must never hold notification text, device names or
/// Bluetooth addresses. Fingerprints use a random key that is not saved.
/// </summary>
internal sealed class Report
{
    public int FormatVersion { get; } = 1;
    public DateTime StartedUtc { get; } = DateTime.UtcNow;
    public Dictionary<string, object?> Computer { get; } = [];
    public Dictionary<string, object?> Pairing { get; } = [];
    public Dictionary<string, object?> PhoneClock { get; } = [];
    public List<SessionReport> Sessions { get; } = [];
    public List<ComparisonReport> UidComparisons { get; } = [];
    public List<DismissReport> Dismissals { get; } = [];
    public Dictionary<string, object?> Advertising { get; } = [];
    public List<string> Log { get; } = [];

    [JsonIgnore] public string Path { get; } =
        System.IO.Path.Combine(Environment.CurrentDirectory, $"probe-report-{DateTime.Now:yyyyMMdd-HHmmss}.json");

    private static readonly JsonSerializerOptions Options = new()
    {
        WriteIndented = true,
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        Converters = { new JsonStringEnumConverter() },
    };
    private readonly Lock _gate = new();

    /// <summary>Changes the report. All writers go through here, because Bluetooth events arrive on other threads.</summary>
    public void Update(Action change) { lock (_gate) change(); }

    public void Note(string message) => Update(() => Log.Add($"{DateTime.UtcNow:HH:mm:ss.fff} {message}"));

    public void Save()
    {
        lock (_gate) File.WriteAllText(Path, JsonSerializer.Serialize(this, Options));
    }
}

internal sealed class SessionReport
{
    public required int Number { get; init; }
    public required DateTime StartedUtc { get; init; }
    public string? EndedBecause { get; set; }
    public int ReplayedAlerts { get; set; }
    public int ReplayedWithoutPreExistingFlag { get; set; }
    public double? FirstEventMs { get; set; }
    public double? LastReplayEventMs { get; set; }
    public double LongestReplayGapMs { get; set; }
    public double? AllTextFetchedMs { get; set; }
    public int AttributeFetches { get; set; }
    public double SlowestFetchMs { get; set; }
    public Dictionary<string, int> FetchFailures { get; } = [];
    public List<AlertReport> Alerts { get; } = [];
}

internal sealed class AlertReport
{
    public required uint Uid { get; init; }
    public required double ArrivedMs { get; init; }
    public required bool PreExisting { get; init; }
    public required AncsCategory Category { get; init; }
    public required string Flags { get; init; }
    public string? AppId { get; set; }
    public string? DateRaw { get; set; }
    public string? PositiveLabel { get; set; }
    public string? NegativeLabel { get; set; }
    public string? Fingerprint { get; set; }
    public int TitleLength { get; set; }
    public int MessageLength { get; set; }
    public int RepeatedAdds { get; set; }
    public int Modifications { get; set; }
    public int ModificationsThatChangedText { get; set; }
    public double? RemovedMs { get; set; }
}

internal sealed record ComparisonReport(int FirstSession, int SecondSession, UidComparison Result);

internal sealed class DismissReport
{
    public required string? AppId { get; init; }
    public required string? Label { get; init; }
    public string Result { get; set; } = "";
    public double? RemovedAfterMs { get; set; }
    public string? DisappearedFromPhone { get; set; }
}
