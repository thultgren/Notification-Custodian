# Linux relay

Connects your iPhones to the hub from a Linux computer, such as a Raspberry Pi. **Its logic
is tested against the real hub and a fake BlueZ, but it hasn't run with a real iPhone yet.**

You need Python 3.11 or later, BlueZ 5.56 or later, and a Bluetooth adapter that supports
Low Energy.

## Set up

1. Install it. With [uv](https://docs.astral.sh/uv/), from this folder: `uv tool install .`
2. In the hub's web app, choose **Relays > Pair a relay**. Then run:
   `custodian-relay pair http://192.168.1.20:8080 ABCDE-23456`
3. Run `custodian-relay add-phone` and follow what it says.
4. Run `custodian-relay run`. In the web app, claim the iPhone on the Relays page.
5. To start it with the computer, run `custodian-relay install-service` and follow what it
   prints.

If something doesn't work, run `custodian-relay doctor`.

It pairs with a new phone only while `add-phone` runs. The hub token is in
`~/.config/custodian-relay/config.json`, which only you can read. The log never contains
notification text.

## Develop

```
uv sync && uv run pytest && uv run ruff check .
```

The BlueZ tests need `dbus-daemon`. `hub/backend/tests/test_relays.py` also runs the relay
against the real hub, with a fake phone.
