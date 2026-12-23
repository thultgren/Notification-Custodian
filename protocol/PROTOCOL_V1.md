# Relay protocol, version 1

This is the contract between relays and the hub. Message shapes are defined in
`hub/backend/custodian/protocol.py`. The JSON Schemas in `schemas/` are generated from it:

```
cd hub/backend && uv run python -m custodian.protocol
```

`fixtures/` has messages that every implementation must accept or refuse.

**Status: draft.** It becomes final once the Windows probe has run against a real iPhone.

## Get a token

The user makes a pairing code in the web app. It works once and expires after 10 minutes.

```
POST /api/pair
{"code": "ABCDE-23456", "name": "Office PC", "relay_type": "windows"}

201 {"relay_id": "...", "token": "..."}
```

`403` means the code is wrong or expired. `429` means too many attempts. Store the token
where other users of the computer can't read it.

## Connect

Open a WebSocket to `/ws/relay` with `Authorization: Bearer <token>`. Every message is one
JSON object in a text frame, at most 64 KiB, with a `type`. **Ignore unknown types and
unknown fields.** They let either side be upgraded first.

1. The relay sends `relay.hello` within 10 seconds, with the phones connected right now.
2. The hub answers `hub.welcome`.
3. For each connected phone, the relay starts a new ANCS session and sends a snapshot.

The relay sends `ping` every `heartbeat_seconds`. Either side answers `ping` with `pong`.
After 60 seconds of silence, the hub closes the connection.

| Close code | Meaning | What the relay does |
|---|---|---|
| 4400 | Bad message | Reconnect with backoff |
| 4401 | Token unknown or revoked | Stop, and ask the user to pair again |
| 4403 | The hub needs an encrypted connection | Stop, and tell the user |
| 4409 | Another connection used the same token | Stop |
| 4426 | Protocol version not supported | Stop, and ask the user to update |
| Other | | Reconnect with backoff: 1 s, doubling to 60 s, with jitter |

A hub that refuses the connection before it opens answers with HTTP 403.

## Phones and sessions

- `peer_id` identifies a phone to one relay, and must stay the same across reconnects. The
  hub never compares it between relays.
- `session_id` is a new random value for each ANCS subscription.
- **A `uid` means nothing outside its `session_id`.**

| Message | When |
|---|---|
| `peer.connected` | A phone connected, or its name, RSSI or UTC offset changed |
| `peer.disconnected` | A phone disconnected. Its session ends |
| `snapshot.begin` | A new session starts. The hub forgets this peer's older session |
| `ancs.event` | An alert was added, modified or removed |
| `snapshot.end` | The replay is over |

`utc_offset_minutes` comes from the phone's Current Time Service, or is `null`.

### Snapshots

Send `snapshot.end` once both are true:

- no pre-existing alert has arrived for about 3 seconds
- every alert's text has been fetched

Set `complete` to `false` if this took more than 15 seconds, or if any text could not be
fetched, except for alerts that iOS says are gone (`0xA2`). The hub clears alerts that are
missing from a complete snapshot, so **never claim `complete` when unsure.**

## Alerts

`added` and `modified` carry the full content. `removed` needs only the IDs.

- Request at most 128 bytes of title, 128 of subtitle and 512 of message. Different limits
  would stop the hub from matching alerts across relays.
- If the limit cuts a UTF-8 character in half, drop the partial character.
- `date` is the raw ANCS date, without conversion.
- Request a label only if its action flag is set.
- Flags are `silent`, `important`, `pre_existing`, `positive_action` and `negative_action`.
- If iOS announces the same `uid` again in a session, send it as `modified` or drop it.

The hub drops alerts from phones that the user hasn't claimed. After the claim, it sends
`cmd.resync`.

## Commands

### `cmd.dismiss`

Perform the negative action on `uid`. First check, in this order:

1. The phone is connected, or answer `peer_disconnected`.
2. `session_id` is the current session, or answer `stale_session`.
3. The alert is known, or answer `uid_gone`.
4. **It isn't an incoming call**, it has a negative action, and its label equals
   `expected_label`. Otherwise answer `label_not_allowed`.

Then answer within 3 seconds:

| Status | Meaning | What the hub does |
|---|---|---|
| `ok` | iOS accepted the action | Waits 15 s for the `removed` event |
| `uid_gone` | iOS answered `0xA2` | Asks for a resync. Doesn't try other relays |
| Others | | Tries the next relay |

Leave about 250 ms between actions on one phone. `detail` is for diagnostics and must never
contain notification text.

### `cmd.resync`

Unsubscribe, subscribe again and send a new snapshot. If a phone's last session started
less than 30 seconds ago, wait until then. Join repeated requests into one. If `immediate` is
true, don't wait. The hub sets it when the user has just claimed a phone.

### `cmd.update`

Only for relays that list `update` in the `features` of `relay.hello`. They also send their
`board`, so that the hub can refuse firmware made for another one.

1. Download `size` bytes from `GET /api/relay/firmware` with the relay's own token.
2. Install them only if the SHA-256 is `sha256`. **Keep the old version until the new one has
   connected to the hub**, and go back to it if that takes more than 5 minutes.
3. Answer `ok` and restart, or answer `error` with a `detail` for the user.

The relay has 5 minutes to answer, and keeps handling alerts meanwhile.
