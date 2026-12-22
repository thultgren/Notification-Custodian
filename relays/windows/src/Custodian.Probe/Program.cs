using System.Diagnostics;
using Custodian.Ancs;
using Custodian.Probe;
using Windows.Devices.Bluetooth;
using Windows.Devices.Enumeration;

const string Help = """
    custodian-probe: checks whether this PC can read and dismiss iPhone notifications.

      --hide-text             Don't show alert titles on screen. They are never saved.
      --allow-label <label>   Also allow dismissing when the iPhone's action has this
                              label. Use it if your iPhone isn't in English.
      --help                  Show this help.
    """;

bool showText = true;
var allowedLabels = DismissPolicy.DefaultLabels.ToList();
for (int i = 0; i < args.Length; i++)
{
    switch (args[i])
    {
        case "--hide-text": showText = false; break;
        case "--allow-label" when i + 1 < args.Length: allowedLabels.Add(args[++i]); break;
        case "--help": Console.WriteLine(Help); return 0;
        default: Console.Error.WriteLine($"Unknown option: {args[i]}\n\n{Help}"); return 2;
    }
}

Console.OutputEncoding = System.Text.Encoding.UTF8;
var report = new Report();
Ui.Heading("Notification Custodian: Windows probe");
Ui.Info("Nothing is dismissed unless you choose an alert and confirm it.");
try
{
    if (!await CheckComputerAsync()) return 1;
    if (await ChooseDeviceAsync() is not { } device) return 1;
    await using var client = new AncsClient(device, report, showText);
    if (!await client.StartAsync()) ShowNotificationHelp();
    await client.ReadClockAsync();
    await MenuAsync(client);
    return 0;
}
catch (Exception e)
{
    Ui.Problem($"The probe stopped: {e.Message} (0x{e.HResult:X8})");
    report.Note($"Fatal {e.GetType().Name} 0x{e.HResult:X8}");
    return 1;
}
finally
{
    report.Save();
    Ui.Heading("Report saved");
    Ui.Info(report.Path);
    Ui.Info("It has app names, times and action labels, but no alert text or device names.");
    if (!Console.IsInputRedirected) Ui.Ask("Press Enter to close.");
}

async Task<bool> CheckComputerAsync()
{
    var adapter = await BluetoothAdapter.GetDefaultAsync();
    bool phoneLink = Process.GetProcesses().Any(p => p.ProcessName is "PhoneExperienceHost" or "YourPhone");
    report.Update(() =>
    {
        report.Computer["windows"] = Environment.OSVersion.Version.ToString();
        report.Computer["bluetooth"] = adapter is not null;
        report.Computer["lowEnergy"] = adapter?.IsLowEnergySupported;
        report.Computer["centralRole"] = adapter?.IsCentralRoleSupported;
        report.Computer["peripheralRole"] = adapter?.IsPeripheralRoleSupported;
        report.Computer["phoneLinkRunning"] = phoneLink;
        report.Computer["allowedLabels"] = allowedLabels.ToArray();
    });
    if (phoneLink)
        Ui.Problem("Phone Link is running and may compete for your notifications. If this fails, end it in Task Manager and try again.");
    if (adapter is { IsLowEnergySupported: true }) return true;
    Ui.Problem("No Bluetooth Low Energy adapter was found. Check that Bluetooth is on.");
    return false;
}

async Task<BluetoothLEDevice?> ChooseDeviceAsync()
{
    while (true)
    {
        var low = await DeviceInformation.FindAllAsync(BluetoothLEDevice.GetDeviceSelectorFromPairingState(true));
        var classic = await DeviceInformation.FindAllAsync(BluetoothDevice.GetDeviceSelectorFromPairingState(true));
        report.Update(() =>
        {
            report.Pairing["pairedLowEnergyDevices"] = low.Count;
            report.Pairing["pairedClassicDevices"] = classic.Count;
        });
        // An iPhone can be listed as classic only, but still answer on Low Energy.
        var choices = low.Select(d => (Info: d, LowEnergy: true))
            .Concat(classic.Where(c => low.All(l => l.Name != c.Name)).Select(d => (Info: d, LowEnergy: false))).ToList();

        Ui.Heading("Paired Bluetooth devices");
        for (int i = 0; i < choices.Count; i++) Ui.Info($"  {i + 1}. {choices[i].Info.Name}");
        if (choices.Count == 0) Ui.Info("  None.");
        Ui.Info("""

            If your iPhone isn't listed:
              1. On the iPhone, open Settings > Bluetooth and leave it open.
              2. On this PC, open Settings > Bluetooth & devices > Add device > Bluetooth.
              3. Pick the iPhone and confirm the code on both.
            """);
        var answer = Ui.Ask("Number of your iPhone, Enter to refresh, or q to quit:");
        if (answer is "q" or "Q") return null;
        if (!int.TryParse(answer, out int number) || number < 1 || number > choices.Count) continue;

        var (info, isLowEnergy) = choices[number - 1];
        BluetoothLEDevice? device;
        if (isLowEnergy) device = await BluetoothLEDevice.FromIdAsync(info.Id);
        else
        {
            using var paired = await BluetoothDevice.FromIdAsync(info.Id);
            device = paired is null ? null : await BluetoothLEDevice.FromBluetoothAddressAsync(paired.BluetoothAddress);
        }
        report.Update(() => report.Pairing["chosenDeviceListedAs"] = isLowEnergy ? "low energy" : "classic only");
        if (device is not null) return device;
        Ui.Problem("Windows could not open that device over Low Energy.");
        report.Note("Chosen device could not be opened over Low Energy");
    }
}

void ShowNotificationHelp() => Ui.Info("""

    To share notifications with this PC:
      1. On the iPhone, open Settings > Bluetooth.
      2. Tap the (i) next to this PC and turn on Share System Notifications.
      3. Then choose 1 below to try again.
    If there is no such switch, remove the pairing on both sides and pair again.
    """);

async Task MenuAsync(AncsClient client)
{
    while (true)
    {
        Ui.Heading("What next?");
        Ui.Info("""
              1. Restart the notification session (tests whether alert IDs change)
              2. Dismiss one alert
              3. Test advertising (about 40 seconds)
              4. Show results so far
              q. Save the report and quit
            Also try turning the iPhone's Bluetooth off for 20 seconds, then on again.
            """);
        switch (Ui.Ask(">").ToLowerInvariant())
        {
            case "1":
                if (!await client.RestartSessionAsync("restarted by user")) ShowNotificationHelp();
                break;
            case "2": await DismissAsync(client); break;
            case "3": await Advertiser.TestAsync(report); break;
            case "4": ShowResults(); break;
            case "q": return;
        }
        report.Save();
    }
}

async Task DismissAsync(AncsClient client)
{
    var alerts = client.Current?.Active.Values
        .Where(a => a.Report.Fingerprint is not null && DismissPolicy.Evaluate(
            a.Category, a.Flags, a.Report.NegativeLabel, allowedLabels) == DismissDecision.Allowed)
        .OrderByDescending(a => a.Report.DateRaw, StringComparer.Ordinal).Take(15).ToList() ?? [];
    if (alerts.Count == 0)
    {
        Ui.Problem("No alert can be dismissed safely right now. Choose 4 to see which action labels your iPhone uses.");
        return;
    }
    for (int i = 0; i < alerts.Count; i++)
        Ui.Info($"  {i + 1}. {alerts[i].Report.AppId}{(showText ? $" | {alerts[i].Title}" : "")}");
    if (!int.TryParse(Ui.Ask("Which one? (Enter to cancel)"), out int number) || number < 1 || number > alerts.Count) return;
    var alert = alerts[number - 1];
    if (!Ui.Confirm($"Dismiss this {alert.Report.AppId} alert from your iPhone?")) return;

    var outcome = await client.DismissAsync(alert, allowedLabels);
    Ui.Info($"Result: {outcome.Result}{(outcome.RemovedAfterMs is { } ms ? $" after {ms} ms" : "")}");
    if (outcome.Result.StartsWith("not sent")) return;
    var seen = Ui.Confirm("Is it gone from the iPhone?") ? "yes" : "no";
    report.Update(() => outcome.DisappearedFromPhone = seen);
}

void ShowResults() => report.Update(() =>
{
    Ui.Heading("Results so far");
    foreach (var s in report.Sessions)
        Ui.Info($"  Session {s.Number}: {s.ReplayedAlerts} alerts replayed, last after {s.LastReplayEventMs ?? 0:F0} ms, " +
                $"longest gap {s.LongestReplayGapMs:F0} ms, {s.FetchFailures.Values.Sum()} text failures");
    foreach (var c in report.UidComparisons)
        Ui.Info($"  Sessions {c.FirstSession} and {c.SecondSession}: {c.Result.SameUid} IDs kept, {c.Result.ChangedUid} changed, {c.Result.ReusedUid} reused");
    foreach (var label in report.Sessions.SelectMany(s => s.Alerts).GroupBy(a => a.NegativeLabel ?? "(none)").OrderByDescending(g => g.Count()))
        Ui.Info($"  Action label \"{label.Key}\": {label.Count()} alerts");
    foreach (var (key, value) in report.PhoneClock) Ui.Info($"  Phone clock, {key}: {value}");
});
