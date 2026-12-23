using System.Drawing.Drawing2D;

namespace Custodian.Relay.App;

internal static class Program
{
    public static Icon AppIcon { get; } = DrawIcon();

    [STAThread]
    private static int Main(string[] args)
    {
        bool headless = args.Contains("--headless");
        using var single = new Mutex(true, @"Local\NotificationCustodianRelay", out bool first);
        if (!first)
        {
            if (!headless) MessageBox.Show("The relay is already running. Look for its icon near the clock.", "Notification Custodian");
            return 1;
        }
        Log.Write($"Started {RelayHost.Version}{(headless ? " headless" : "")}");
        var config = RelayConfig.Load();
        var host = new RelayHost(config);
        return headless ? RunHeadless(config, host) : RunTray(config, host, args.Contains("--minimized"));
    }

    private static int RunHeadless(RelayConfig config, RelayHost host)
    {
        if (config.GetToken() is null || config.Phones.Count == 0)
        {
            Log.Write("Not set up. Run without --headless first, as the same Windows user.");
            return 2;
        }
        using var ended = new ManualResetEventSlim();
        AppDomain.CurrentDomain.ProcessExit += (_, _) => host.StopAsync().Wait(TimeSpan.FromSeconds(3));
        host.Changed += () =>
        {
            if (host.Hub is { Hub: HubState.Stopped, Detail.Length: > 0 } status) { Log.Write(status.Detail); ended.Set(); }
        };
        host.RestartAsync().Wait();
        ended.Wait();
        return 3;
    }

    private static int RunTray(RelayConfig config, RelayHost host, bool minimized)
    {
        ApplicationConfiguration.Initialize();
        using var form = new MainForm(config, host);
        void Open() { form.Show(); form.WindowState = FormWindowState.Normal; form.Activate(); }
        var menu = new ContextMenuStrip();
        menu.Items.Add("Open", null, (_, _) => Open());
        menu.Items.Add("Open log", null, (_, _) => System.Diagnostics.Process.Start("notepad.exe", Log.FilePath));
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Quit", null, (_, _) => { form.Quitting = true; Application.Exit(); });
        using var tray = new NotifyIcon { Icon = AppIcon, Text = "Notification Custodian relay", ContextMenuStrip = menu, Visible = true };
        tray.DoubleClick += (_, _) => Open();
        _ = form.Handle; // Lets status updates arrive while the window has never been shown.
        host.Changed += () => form.BeginInvoke(() =>
            tray.Text = host.Hub is { Hub: HubState.Connected } s ? $"Custodian relay: connected, {s.Phones.Count} iPhone(s)" : "Custodian relay: not connected");
        _ = host.RestartAsync();
        if (!minimized || config.ProtectedToken == "") form.Show();
        Application.Run();
        tray.Visible = false;
        host.StopAsync().Wait(TimeSpan.FromSeconds(3));
        return 0;
    }

    private static Icon DrawIcon()
    {
        using var image = new Bitmap(32, 32);
        using (var g = Graphics.FromImage(image))
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            using var back = new SolidBrush(Color.FromArgb(22, 106, 91));
            using var shape = new GraphicsPath();
            shape.AddArc(0, 0, 14, 14, 180, 90);
            shape.AddArc(17, 0, 14, 14, 270, 90);
            shape.AddArc(17, 17, 14, 14, 0, 90);
            shape.AddArc(0, 17, 14, 14, 90, 90);
            shape.CloseFigure();
            g.FillPath(back, shape);
            using var pen = new Pen(Color.White, 3) { StartCap = LineCap.Round, EndCap = LineCap.Round };
            g.DrawLine(pen, 8, 10, 23, 10);
            g.DrawLine(pen, 8, 16, 23, 16);
            g.DrawLine(pen, 8, 22, 16, 22);
        }
        return Icon.FromHandle(image.GetHicon());
    }
}
