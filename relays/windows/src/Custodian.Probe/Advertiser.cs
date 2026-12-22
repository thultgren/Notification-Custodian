using System.Runtime.InteropServices.WindowsRuntime;
using Custodian.Ancs;
using Windows.Devices.Bluetooth.Advertisement;

namespace Custodian.Probe;

/// <summary>
/// Checks whether this PC may advertise that it wants ANCS (AD type 0x15). Microsoft
/// documents the type as reserved, so failing is the expected result.
/// </summary>
internal static class Advertiser
{
    public static async Task TestAsync(Report report)
    {
        var publisher = new BluetoothLEAdvertisementPublisher();
        var statuses = new List<string>();
        var settled = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        publisher.StatusChanged += (_, e) =>
        {
            lock (statuses) statuses.Add($"{e.Status}/{e.Error}");
            if (e.Status is BluetoothLEAdvertisementPublisherStatus.Started or BluetoothLEAdvertisementPublisherStatus.Aborted)
                settled.TrySetResult();
        };
        string result;
        try
        {
            publisher.Advertisement.DataSections.Add(
                new BluetoothLEAdvertisementDataSection(0x15, AncsUuids.ServiceForAdvertising().AsBuffer()));
            publisher.Start();
            await Task.WhenAny(settled.Task, Task.Delay(5000));
            result = publisher.Status.ToString();
            if (publisher.Status == BluetoothLEAdvertisementPublisherStatus.Started)
            {
                Ui.Good("Windows accepted the advertisement. It will stay on for 30 seconds.");
                Ui.Info("On the iPhone, open Settings > Bluetooth and look for this PC.");
                await Task.Delay(TimeSpan.FromSeconds(30));
                bool seen = Ui.Confirm("Did this PC appear or reconnect in that list?");
                report.Update(() => report.Advertising["seenOnPhone"] = seen);
            }
            else Ui.Info($"Windows did not start the advertisement ({result}). That is the expected result.");
            publisher.Stop();
        }
        catch (Exception e)
        {
            result = $"{e.GetType().Name} 0x{e.HResult:X8}";
            Ui.Info("Windows blocked the advertisement. That is the expected result.");
        }
        report.Update(() =>
        {
            report.Advertising["result"] = result;
            lock (statuses) report.Advertising["statusChanges"] = statuses.ToArray();
        });
    }
}
