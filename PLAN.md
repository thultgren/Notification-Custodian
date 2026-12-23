# PLAN: Notification Custodian

Revision 2. This replaces the original handoff plan. It includes the design review
by Claude Code and Gemini, and the owner's decisions. [CHECKLIST.md](CHECKLIST.md)
tracks progress.

## 1. Vision

Notification Custodian gives iPhone users programmable control over their
notifications: time-based, regex-based and AI-assisted. It needs no jailbreak and no
iPhone app. It uses the Apple Notification Center Service (ANCS) over Bluetooth Low
Energy, the same service that smartwatches use.

**Thin relays, smart hub.** Relays hold the Bluetooth connection to one or more
iPhones, forward events and carry out dismissals. All rules, timers, history, privacy
settings and AI live in one hub.

```
iPhone A --+            +-- Windows relay --+
           +-- BLE -----+-- ESP32 relay  ---+-- outbound WebSocket --> Hub
iPhone B --+            +-- Linux relay  ---+
```

The relay must be within Bluetooth range of the iPhone. The hub can run anywhere the
relay can reach.

### Owner decisions

- Relay order: Windows, then ESP32, then Linux.
- One user at first. Every table is user-scoped from the start.
- The hub must not be limited to the home network.
- Privacy must be easy to configure, with many options.
- Onboarding asks whether to turn on history. It is off until the user says yes.

### License

MIT. All ANCS code is written from Apple's public specification and platform
documentation. Never copy from GPL projects such as `ancs4linux`.

## 2. Technology

| Part | Choice |
|---|---|
| Hub backend | Python 3.12+, FastAPI, SQLAlchemy 2.0 async, Alembic, SQLite (WAL), httpx |
| Hub frontend | Vue 3, TypeScript, Vite, Tailwind CSS; served by FastAPI |
| Regex | `google-re2` only. Not `pyre2`, which can fall back to Python's `re` |
| Relay transport | JSON over WebSocket, protocol v1 |
| Windows relay | C#, .NET 10 LTS, `net10.0-windows10.0.19041.0`, WinRT Bluetooth |
| ESP32 relay | PlatformIO `espressif32@~8.0.0` (Arduino core 3.3), `h2zero/NimBLE-Arduino@^2.6.0`, ArduinoJson 7 |
| ESP32 board | ESP32-S3 with PSRAM is the main target. Classic ESP32 is best effort: local network, one phone |
| Linux relay | Python 3.11+, `dbus-fast`, `websockets`, systemd |
| Integrations | Optional MQTT (`aiomqtt`), publishing only, and webhooks |

## 3. Repository layout

```
protocol/            PROTOCOL_V1.md and JSON Schemas
hub/backend/         FastAPI app, tests, simulated relay
hub/frontend/        Vue app
relays/windows/      .NET solution: ANCS core, probe, relay
relays/esp32/        PlatformIO project
relays/linux/        Python BlueZ daemon
```

## 4. Notification identity

ANCS identifiers "are valid only within a particular session". A session is one
relay's subscription to one phone. A UID must never be compared across sessions or
relays.

- Each alert has a hub-generated `notification_id`.
- `uid_bindings` maps `(relay_id, peer_id, session_id, uid)` to `notification_id`.
- Each alert has a **non-unique fingerprint**: phone, app ID, creation time, title,
  subtitle and message.
- All relays request the same maximum lengths, so that fingerprints match: title 128
  bytes, subtitle 128, message 512.

How events are matched:

- **Modified or removed:** look up the binding first. A modification updates the same
  record and its fingerprint, then rules run again.
- **Added:** attach to an active alert with the same fingerprint, but only if that
  alert has no active binding in this same session. Otherwise create a new alert. Two
  identical alerts in one second therefore stay two alerts, and pair up across relays.

Two refinements to the reviewed design:

- **The fingerprint uses the creation time in UTC, not the raw date text.** The raw
  text is in the phone's local time, so it could change when the phone changes time
  zone. The probe records raw dates to check this.
- **The stored fingerprint is an HMAC with a hub secret.** A plain SHA-256 of a short
  text, such as a 6-digit code, can be reversed by trying every value.

## 5. Protocol v1

Relays connect out to `ws(s)://<hub>/ws/relay` with `Authorization: Bearer <token>`.
[protocol/PROTOCOL_V1.md](protocol/PROTOCOL_V1.md) is the contract. It stays a draft until
the probe has run.

| Direction | Type | Purpose |
|---|---|---|
| Relay to hub | `relay.hello` | Protocol version, relay type, firmware, capabilities, connected peers |
| Relay to hub | `peer.connected`, `peer.disconnected` | Peer, name, RSSI, UTC offset |
| Relay to hub | `snapshot.begin`, `snapshot.end` | Bounds the replay for one `session_id`; `end` has `complete` |
| Relay to hub | `ancs.event` | Added, modified or removed, with `session_id`, UID, flags, category and text |
| Hub to relay | `cmd.dismiss` | `cmd_id`, peer, `session_id`, UID, expected label |
| Hub to relay | `cmd.resync` | Start a new ANCS session for a peer |
| Relay to hub | `cmd.ack` | `ok`, `uid_gone`, `stale_session`, `label_not_allowed`, `peer_disconnected`, `error` |
| Both | `ping`, `pong` | Every 20 s. A relay is offline after 60 s of silence |

### Snapshots and resync

ANCS has no resync command and no end-of-replay marker.

- A resync unsubscribes from and resubscribes to Notification Source, which starts a
  new session. It is limited to once every 30 seconds per peer.
- A relay sends `snapshot.end` once no pre-existing alerts have arrived for about 3
  seconds **and** all of their text has been fetched. The probe measures the real gaps.
- After 15 seconds without going quiet, it sends `snapshot.end` with `complete: false`.
- Relays watch GATT Service Changed and start a new session if ANCS is republished.
- After a hub restart or a lost WebSocket, relays send a new snapshot.

The hub marks an alert as cleared for being missing from a snapshot only when:

1. the snapshot is complete,
2. no other relay with a live session still has it bound, and
3. it is more than 10 seconds old, so an alert that has just arrived is safe.

### Dismissal

- **Never act on incoming calls** (category 1). No setting can change this.
- Require `EventFlagNegativeAction`. Request the action label only when it is set.
- The label must be on an editable allowlist. The default is `Clear`.
- Before acting, the relay checks that the session is current and the label matches.
- Leave about 250 ms between dismissals, so that a backlog doesn't flood the phone.
- Use the healthiest relay. If there is no answer in 3 seconds, try the next one with
  that relay's own UID.
- Error `0xA2` means the UID is gone. Remove that binding and request a resync. Don't
  fail over.
- When iOS removes an alert, every connected relay should report it.

### Time

`NotificationAttributeIDDate` has no time zone. On connect, the relay reads the
phone's Current Time Service and reports the UTC offset, checking for "unknown" values.

1. If the offset matches the phone's configured IANA zone, use the IANA zone. It
   handles alerts from before a daylight saving change.
2. If it differs, the phone is probably traveling. Use the offset and show a notice.
3. If the service can't be read, use the IANA zone.

## 6. Relays

All relays cache app display names for the session, as Apple recommends, and allow
only one attribute request at a time per phone.

### Windows

- Pair from Windows Settings, then turn on **Share System Notifications** on the iPhone.
- Connect as a bonded WinRT GATT client. Clear any old subscription first.
- Microsoft documents advertising type `0x15` as reserved, but two public projects
  describe using it. The probe tests it. The design must not depend on it.
- Detect Phone Link, which can compete for notifications, and warn the user.
- Tray app with status, phones, hub connection and "Start with Windows", plus
  `--headless`.

### ESP32

- NimBLE's bundled ANCS example is an API reference only. It handles one phone, blocks
  in `loop()` and advertises ANCS as a service UUID instead of a solicitation.
- Advertise a type `0x15` solicitation. Restart advertising after each connection until
  the peer limit is reached.
- Never block in a NimBLE callback. Queue the data for a worker task. Keep separate
  buffers and state for each phone.
- Verify TLS certificates with `esp_crt_bundle` or a pinned CA, after the clock is set.
  Never use `setInsecure()` in public mode.
- Hub-triggered OTA updates, verified with SHA-256. New firmware must reach the hub within 5
  minutes, or the relay goes back to the old one.
- Hold BOOT for 5 seconds to clear Wi-Fi and Bluetooth pairings. LED status patterns.
  Pins are set per board, because S3 boards differ.

Setup flow:

1. Flash from a page on GitHub Pages, or from the hub if it has HTTPS. Web Serial does
   not work on plain `http://` pages other than localhost.
2. Improv sets up Wi-Fi, then redirects to a temporary setup page on the ESP32.
3. The user enters the hub URL and a single-use pairing code that expires in 10 minutes.
4. The ESP32 exchanges the code for its own relay token and closes the setup page.

### Linux

- BlueZ over D-Bus: solicitation advertising, pairing and GATT for several phones.
- `custodian-relay doctor` checks the BlueZ version, adapter, LE mode and bearer.
- `custodian-relay install-service` creates the systemd unit.

## 7. Privacy

Four independent settings:

| Setting | Values, strictest first |
|---|---|
| `storage` | `none`, `metadata_only`, `full` |
| `ai` | `none`, `local_only`, `cloud_allowed` |
| `redaction` | `on`, `off` |
| `automatic_dismissal` | `blocked`, `allowed` |

**Resolution.** Each setting is resolved separately, and an unset value inherits from
the next level: exact app, app pattern, ANCS category, user default. If several
patterns match, the strictest value wins. iOS categories are best effort, and the UI
says so. With history off, nothing is written to history, whatever `storage` says.

**Presets:** Strict, Balanced and Open. In Balanced:

| Apps | Storage | AI | Automatic dismissal |
|---|---|---|---|
| Messaging | User default | `local_only` | `blocked` |
| 2FA, password managers, banking, health | `none` | `none` | `blocked` |

**Storage applies to active alerts too, not only history.**

- `none`: held in memory only. After a hub restart, a relay snapshot rebuilds it.
- `metadata_only`: title, subtitle and message are stored as `NULL`. The text stays in
  memory while rules run.
- `full`: text is stored in history, if history is on. **The active alerts table never holds
  text.** After a restart, relays send it again. So with history off, no text reaches the disk.
- Notification text is never written to logs, crash traces or audit events.
- Stricter settings apply to live alerts at once. The Privacy page offers to clean up older history.

## 8. Rules and AI

For each alert: resolve privacy, record history if allowed, run rules in priority
order, then optional catch-all AI.

- **Match on:** phone, app, title, subtitle, message, category, schedule and the
  pre-existing flag. Combine with AND and OR.
- **Actions:** `dismiss_now`, `dismiss_after_ttl`, `keep`, `archive_to_digest`,
  `escalate_webhook`, `ask_ai`.
- **Safety:** dry run per rule, a global dry run that starts on, and `stop_processing`.
- **Regex:** patterns that RE2 rejects, such as lookarounds and backreferences, are
  refused when saved.

### AI limits

Notification text is untrusted. Anyone who can message the user can put instructions
in it.

- One alert per call, with tools disabled and strict JSON Schema output. Notification
  fields are delimited data, never part of the system instructions.
- The model returns `action` (`keep`, `dismiss_now`, `set_ttl`, `archive_to_digest`),
  `ttl_minutes`, `confidence` and `reason`. TTLs are clamped to the rule's limits.
- Confidence below 0.85 means `keep`, plus the "Needs Review" list.
- AI can't override blocked dismissal, the label allowlist, call protection or dry run.
  It can't call webhooks or turn on rules.
- Every call passes the privacy check first, then the redactor when it is on.

### AI features to keep

- Named provider profiles: OpenAI-compatible (including Ollama), Anthropic and Gemini.
  API keys are encrypted at rest.
- Catch-all triage, off by default.
- Rule Assistant: plain language to a rule, tested on past alerts. The user approves it.
- Rule Crystallizer: turns repeated AI decisions into fixed rules and shows accuracy.

## 9. Security and deployment

- Passwords use Argon2id.
- Browser sessions are 256-bit random IDs, stored as SHA-256 hashes, revocable, in
  `HttpOnly`, `SameSite=Lax` cookies. Browser requests that change state need CSRF
  protection.
- Relay tokens are 256-bit random values, stored as SHA-256 hashes, revocable per relay.
- `DEPLOYMENT_MODE=local|public`, `PUBLIC_URL` and `TRUSTED_PROXIES`. Forwarded headers
  are trusted only from listed proxies.

| Mode | Rules |
|---|---|
| `local` | Plain `ws://` only on loopback, private or VPN addresses (RFC 1918, RFC 4193, 100.64.0.0/10), with a warning |
| `public` | HTTPS and WSS required, login and pairing limits, optional TOTP, verified certificates |

A tunnel or proxy that ends TLS can read the traffic. The deployment guide must say so.

## 10. Main tables

`users`, `sessions`, `relays`, `pairing_codes`, `phones`, `phone_aliases`,
`relay_sessions`, `uid_bindings`, `active_notifications`, `notification_history`,
`privacy_policies`, `rules`, `ai_providers`, `ai_decisions`, `ai_usage`, `access_codes`,
`audit_events`.

## 11. Phases

| Phase | Work | Done when |
|---|---|---|
| 0 | Windows probe | The owner's PC and iPhone answer the questions below |
| 1 | Protocol v1, schemas, simulated relay | Fixtures validate in CI |
| 2 | Hub core: identity, rules, privacy, dismissal, auth, minimal UI | Two simulated relays and two phones pass deduplication, failover, resync, time zone and privacy tests |
| 3 | Windows relay | A real alert is dismissed by a hub rule |
| 4 | ESP32 relay | The same on ESP32-S3, over WSS |
| 5 | Linux relay | The same on BlueZ |
| 6 | AI features | Privacy, limits and fallback tests pass |
| 7 | Full UI, onboarding, household management, flasher, integrations, release | A new user can go from install to a live dismissal |

Phases 4, 5 and 6 don't depend on each other.

### Questions for phase 0

1. Can Windows reach ANCS on the owner's PC, and does it reconnect by itself?
2. Do UIDs stay the same across sessions? This is for information only; the design
   never relies on it.
3. How long are the gaps in a replay, and is every replayed alert flagged pre-existing?
4. What are the real action labels? Is `Clear` right?
5. Does the Current Time Service work?
6. Does Windows allow type `0x15` advertising?
7. Does a dismissal reach the phone, and does iOS confirm it?
