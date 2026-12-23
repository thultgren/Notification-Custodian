// The real relay core with a fake phone, controlled by hub/backend/tests/test_windows_relay.py.
// Usage: Relay.EndToEnd <hub address> <pairing code>. Commands arrive as lines on standard input.
using Custodian.Relay;

var hub = HubAddress.Parse(args[0]);
using var http = new HttpClient();
var token = await HubAddress.PairAsync(http, hub, args[1], "Fake PC", "windows", CancellationToken.None);

var phone = new FakePhone("aabbccddeeff") { Name = "Fake iPhone" };
var timing = new SessionTiming { Quiet = TimeSpan.FromMilliseconds(100) };
var relay = new RelayService(hub, token, "windows", "test", timing, m => Console.Error.WriteLine(m))
{
    FirstRetry = TimeSpan.FromMilliseconds(100),
};
relay.StatusChanged += s => Console.WriteLine($"status {s.Hub} {s.Detail}");
using var stop = new CancellationTokenSource();
var running = relay.RunAsync(stop.Token);
var gone = new CancellationTokenSource();
var serving = relay.ServePhoneAsync(phone, gone.Token);

while (await Console.In.ReadLineAsync() is { } line)
{
    var parts = line.Split('|');
    switch (parts[0])
    {
        case "add": phone.Add(new FakePhone.FakeAlert(parts[1], parts[2], parts[3], parts[4], byte.Parse(parts[5]))); break;
        case "leave":
            gone.Cancel();
            await serving;
            break;
        case "return":
            gone = new CancellationTokenSource();
            serving = relay.ServePhoneAsync(phone, gone.Token);
            break;
        case "clear": phone.Remove(phone.Alerts.First(a => a.Title == parts[1])); break;
        case "actions": Console.WriteLine("actions " + string.Join(",", phone.Actions)); break;
    }
}
stop.Cancel();
await running;
gone.Cancel();
await serving;
