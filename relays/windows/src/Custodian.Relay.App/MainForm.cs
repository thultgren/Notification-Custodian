using System.ComponentModel;

namespace Custodian.Relay.App;

internal sealed class MainForm : Form
{
    private readonly RelayConfig _config;
    private readonly RelayHost _host;
    private readonly TextBox _hub = new() { Dock = DockStyle.Fill, PlaceholderText = "http://192.168.1.20:8080" };
    private readonly TextBox _code = new() { Dock = DockStyle.Fill, PlaceholderText = "ABCDE-23456", CharacterCasing = CharacterCasing.Upper };
    private readonly Button _pair = new() { Text = "Pair", AutoSize = true };
    private readonly Label _hubStatus = Caption("");
    private readonly ListView _phones = new()
    {
        Dock = DockStyle.Fill, View = View.Details, CheckBoxes = true, FullRowSelect = true, HeaderStyle = ColumnHeaderStyle.Nonclickable,
        AccessibleName = "Paired devices",
    };
    private readonly Button _refresh = new() { Text = "Refresh list", AutoSize = true };
    private readonly Label _phoneLink = Caption("Phone Link is running and may compete for your notifications. Quit it if alerts don't appear.");
    private readonly CheckBox _startup = new() { Text = "Start with Windows", AutoSize = true };
    private bool _filling;

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public bool Quitting { get; set; }

    public MainForm(RelayConfig config, RelayHost host)
    {
        (_config, _host) = (config, host);
        Text = "Notification Custodian relay";
        Font = new Font("Segoe UI", 9.75f);
        ClientSize = new Size(LogicalToDeviceUnits(520), LogicalToDeviceUnits(520));
        MinimumSize = new Size(LogicalToDeviceUnits(420), LogicalToDeviceUnits(460));
        StartPosition = FormStartPosition.CenterScreen;
        Icon = Program.AppIcon;
        _phones.Columns.Add("Device", LogicalToDeviceUnits(190));
        _phones.Columns.Add("Status", LogicalToDeviceUnits(270));
        _phoneLink.ForeColor = Color.FromArgb(138, 75, 0);

        var hubRow = new TableLayoutPanel { ColumnCount = 3, AutoSize = true, Dock = DockStyle.Fill, Margin = Padding.Empty };
        hubRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        hubRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        hubRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        hubRow.Controls.Add(Caption("Address"), 0, 0);
        hubRow.Controls.Add(_hub, 1, 0);
        hubRow.SetColumnSpan(_hub, 2);
        hubRow.Controls.Add(Caption("Pairing code"), 0, 1);
        hubRow.Controls.Add(_code, 1, 1);
        hubRow.Controls.Add(_pair, 2, 1);

        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, Padding = new Padding(LogicalToDeviceUnits(14)) };
        layout.Controls.Add(Heading("Hub"));
        layout.Controls.Add(hubRow);
        layout.Controls.Add(_hubStatus);
        layout.Controls.Add(Heading("iPhones"));
        layout.Controls.Add(Caption("Tick each iPhone that this PC should watch. To add one, pair it in Windows Settings, then turn on Share System Notifications for this PC on the iPhone."));
        layout.Controls.Add(_phones);
        layout.Controls.Add(_phoneLink);
        var bottom = new FlowLayoutPanel { AutoSize = true, Dock = DockStyle.Fill, Margin = Padding.Empty };
        bottom.Controls.AddRange([_refresh, _startup]);
        layout.Controls.Add(bottom);
        for (int i = 0; i < layout.Controls.Count; i++)
            layout.RowStyles.Add(layout.Controls[i] == _phones ? new RowStyle(SizeType.Percent, 100) : new RowStyle(SizeType.AutoSize));
        Controls.Add(layout);

        _hub.Text = config.Hub;
        _startup.Checked = RelayConfig.StartsWithWindows;
        _startup.CheckedChanged += (_, _) => RelayConfig.StartsWithWindows = _startup.Checked;
        _pair.Click += async (_, _) => await PairAsync();
        _refresh.Click += async (_, _) => await FillPhonesAsync();
        _phones.ItemChecked += async (_, _) => await PhonesChangedAsync();
        Shown += async (_, _) => await FillPhonesAsync();
        host.Changed += OnHostChanged;
        ShowStatus();
    }

    private static Label Caption(string text) => new() { Text = text, AutoSize = true, Dock = DockStyle.Fill, Margin = new Padding(3, 6, 3, 6) };
    private static Label Heading(string text)
    {
        var label = Caption(text);
        label.Font = new Font("Segoe UI Semibold", 12f);
        return label;
    }

    private void OnHostChanged()
    {
        if (IsHandleCreated && !IsDisposed) BeginInvoke(ShowStatus);
    }

    private void ShowStatus()
    {
        _hubStatus.Text = _host.Hub switch
        {
            null when _config.ProtectedToken == "" => "Not paired. In the hub's web app, choose Relays, then Pair a relay.",
            { Hub: HubState.Connected } => "Connected to the hub.",
            { Detail: { Length: > 0 } detail } => detail,
            _ => "Connecting to the hub...",
        };
        foreach (ListViewItem item in _phones.Items)
            if (item.Tag is PairedDevice device) item.SubItems[1].Text = item.Checked ? _host.PhoneState(device.Address) : "";
    }

    private async Task PairAsync()
    {
        _pair.Enabled = false;
        try
        {
            var hub = HubAddress.Parse(_hub.Text);
            using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(15) };
            var token = await HubAddress.PairAsync(http, hub, _code.Text, Environment.MachineName, "windows", CancellationToken.None);
            _config.Hub = _hub.Text = hub.ToString();
            _config.SetToken(token);
            _config.Save();
            _code.Clear();
            await _host.RestartAsync();
        }
        catch (Exception e)
        {
            var message = e is HttpRequestException or TaskCanceledException ? "Can't reach a hub at that address." : e.Message;
            MessageBox.Show(this, message, "Pairing failed", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        finally { _pair.Enabled = true; }
    }

    private async Task FillPhonesAsync()
    {
        _refresh.Enabled = false;
        _filling = true;
        try
        {
            _phoneLink.Visible = PhoneWatcher.PhoneLinkIsRunning();
            var devices = await PhoneWatcher.FindPairedAsync();
            // Keep chosen phones in the list even while Windows doesn't show them.
            devices.AddRange(_config.Phones.Where(p => devices.All(d => d.Address != p.Address)));
            _phones.Items.Clear();
            foreach (var device in devices)
                _phones.Items.Add(new ListViewItem([device.Name, ""]) { Tag = device, Checked = _config.Phones.Any(p => p.Address == device.Address) });
            if (devices.Count == 0) _phones.Items.Add(new ListViewItem(["No paired devices", ""]));
        }
        catch (Exception e)
        {
            Log.Write($"Could not list devices: {e.GetType().Name} 0x{e.HResult:X8}");
            _phones.Items.Clear();
            _phones.Items.Add(new ListViewItem(["Bluetooth is off or missing", ""]));
        }
        finally
        {
            _filling = false;
            _refresh.Enabled = true;
            ShowStatus();
        }
    }

    private async Task PhonesChangedAsync()
    {
        if (_filling) return;
        _config.Phones = [.. _phones.CheckedItems.Cast<ListViewItem>().Select(i => i.Tag).OfType<PairedDevice>()];
        _config.Save();
        await _host.RestartAsync();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        // The relay keeps running in the tray.
        if (!Quitting && e.CloseReason == CloseReason.UserClosing)
        {
            e.Cancel = true;
            Hide();
        }
        base.OnFormClosing(e);
    }
}
