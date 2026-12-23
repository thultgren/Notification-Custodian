using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Microsoft.Win32;

namespace Custodian.Relay.App;

internal sealed class RelayConfig
{
    private const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string RunName = "NotificationCustodianRelay";

    public string Hub { get; set; } = "";
    /// <summary>Encrypted by Windows for this user account.</summary>
    public string ProtectedToken { get; set; } = "";
    public List<PairedDevice> Phones { get; set; } = [];

    public static string Folder { get; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NotificationCustodian");
    private static string FilePath => Path.Combine(Folder, "relay.json");

    public static RelayConfig Load()
    {
        try { return JsonSerializer.Deserialize<RelayConfig>(File.ReadAllText(FilePath)) ?? new(); }
        catch (Exception e) when (e is IOException or JsonException) { return new(); }
    }

    public void Save()
    {
        Directory.CreateDirectory(Folder);
        var temporary = FilePath + ".new";
        File.WriteAllText(temporary, JsonSerializer.Serialize(this));
        File.Move(temporary, FilePath, overwrite: true);
    }

    public string? GetToken()
    {
        if (ProtectedToken == "") return null;
        try { return Encoding.UTF8.GetString(ProtectedData.Unprotect(Convert.FromBase64String(ProtectedToken), null, DataProtectionScope.CurrentUser)); }
        catch (Exception e) when (e is CryptographicException or FormatException) { return null; }
    }

    public void SetToken(string token) => ProtectedToken = Convert.ToBase64String(
        ProtectedData.Protect(Encoding.UTF8.GetBytes(token), null, DataProtectionScope.CurrentUser));

    public static bool StartsWithWindows
    {
        get
        {
            using var key = Registry.CurrentUser.OpenSubKey(RunKey);
            return key?.GetValue(RunName) is not null;
        }
        set
        {
            using var key = Registry.CurrentUser.CreateSubKey(RunKey);
            if (value) key.SetValue(RunName, $"\"{Environment.ProcessPath}\" --minimized");
            else key.DeleteValue(RunName, throwOnMissingValue: false);
        }
    }
}

/// <summary>A small log for troubleshooting. Callers never pass notification text or device names.</summary>
internal static class Log
{
    private static readonly Lock Gate = new();
    public static string FilePath => Path.Combine(RelayConfig.Folder, "relay.log");

    public static void Write(string message)
    {
        lock (Gate)
        {
            try
            {
                Directory.CreateDirectory(RelayConfig.Folder);
                if (File.Exists(FilePath) && new FileInfo(FilePath).Length > 1_000_000) File.Move(FilePath, FilePath + ".old", true);
                File.AppendAllText(FilePath, $"{DateTime.UtcNow:yyyy-MM-dd HH:mm:ss}Z {message}{Environment.NewLine}");
            }
            catch (IOException) { }
        }
    }
}
