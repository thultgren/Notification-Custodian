# Windows relay

This folder holds two programs:

- **custodian-relay** connects your iPhone to the hub. It hasn't been tried with a real
  iPhone yet.
- **custodian-probe** tests whether your PC and iPhone work together. It answers the open
  questions in [PLAN.md](../../PLAN.md), so run it first.

Both come from the latest successful **Windows** run in the repository's Actions tab.

## Set up the relay

1. Pair the iPhone and share its notifications, as in steps 2 to 4 below.
2. Start [the hub](../../hub/README.md). In its web app, choose **Relays > Pair a relay**.
3. Run `custodian-relay.exe`. Enter the hub's address and the code, then choose **Pair**.
4. Tick your iPhone in the list.
5. In the web app, claim the iPhone on the Relays page.

Closing the window leaves the relay running near the clock. To run it without a window,
set it up once, then use `custodian-relay.exe --headless` as the same Windows user.

Its settings and log are in `%LOCALAPPDATA%\NotificationCustodian`. Windows encrypts the
hub token for your account. The log never contains notification text.

## Run the probe

You need Windows 10 (version 2004 or later) or Windows 11, on a 64-bit x64 PC with
Bluetooth.

1. **Get it.** Open the latest successful **Windows** run in the repository's Actions
   tab and download `custodian-probe`. Unzip it into its own folder.
2. **Pair.** On the iPhone, open **Settings > Bluetooth** and leave it open. On the PC,
   open **Settings > Bluetooth & devices > Add device > Bluetooth**, pick the iPhone and
   confirm the code on both.
3. **Share.** On the iPhone, tap the **(i)** next to the PC and turn on **Share System
   Notifications**.
4. **Quit Phone Link**, if you use it. It can compete for notifications.
5. **Run `custodian-probe.exe`.** It isn't signed, so Windows may warn you. Choose
   **More info > Run anyway**.

Then:

1. Pick your iPhone and wait for "Found N alerts".
2. Choose **1** to restart the session. It shows whether alert IDs changed.
3. Turn the iPhone's Bluetooth off for 20 seconds, then on. See if it reconnects.
4. Choose **2** and dismiss an alert you don't need.
5. Choose **3** to test advertising.
6. Choose **q**. The report is saved in the same folder.

If your iPhone isn't in English, add its word for "Clear":
`custodian-probe.exe --allow-label "Löschen"`.

## What the report contains

App IDs, alert times, text lengths, action labels, timings, your phone's UTC offset and
your Windows version. App IDs show which apps notify you, so look through it before you
share it publicly.

It does not contain notification text, device names or Bluetooth addresses. Alert text
appears on screen only. Use `--hide-text` to hide that too.

## Develop

You need the .NET 10 SDK. Everything compiles on Linux and macOS too, but the
programs only run on Windows. `hub/backend/tests/test_windows_relay.py` tests the relay code
against the real hub, with a fake phone.

```
dotnet test --project tests/Ancs.Core.Tests
dotnet test --project tests/Relay.Core.Tests
dotnet publish src/Custodian.Probe -c Release
dotnet publish src/Custodian.Relay.App -c Release
```
