# CLAUDE.md: Notification Custodian

Read [PLAN.md](PLAN.md) for the design and [CHECKLIST.md](CHECKLIST.md) for progress.

## Commands

- Windows relay tests, on any OS: `cd relays/windows && dotnet test --project tests/Ancs.Core.Tests`
- Windows relay session tests: `cd relays/windows && dotnet test --project tests/Relay.Core.Tests`
- Windows builds, on any OS: `cd relays/windows && dotnet publish src/Custodian.Relay.App -c Release`
  (or `src/Custodian.Probe`)
- ESP32 core tests: `cd relays/esp32 && cmake -S test_host -B build && cmake --build build -j4 && ./build/core_tests`
- ESP32 firmware: `cd relays/esp32 && pio run` (`-e esp32` for classic boards)
- Linux relay: `cd relays/linux && uv run pytest && uv run ruff check .`
- Hub: `cd hub/backend && uv run pytest && uv run ruff check . && uv run ruff format --check .`
- Every relay against the real hub: `cd hub/backend && uv run pytest tests/test_relays.py`
- Protocol schemas, after changing `protocol.py`: `cd hub/backend && uv run python -m custodian.protocol`
- Web app: `cd hub/frontend && npm test && npm run build`
- Versions: `python scripts/version.py` checks that they match, and `python scripts/version.py 0.2.0` sets them

Add commands for the other parts as they are created.

## Hard rules

1. **Clean room.** Never copy code from other ANCS projects. Use Apple's specification
   and platform documentation.
2. **UIDs are session-scoped.** Never compare or store a `NotificationUID` without its
   relay, peer and session.
3. **Never act on incoming calls** (category 1). Dismiss only when the negative action
   flag is set and the label is on the allowlist.
4. **One attribute request at a time per phone.** Never block in a Bluetooth callback.
5. **Same text limits on every relay:** title 128, subtitle 128, message 512 bytes.
6. **Never log notification text**, and never write it to audit events. Apply the
   `storage` setting to active alerts as well as history.
7. **Privacy before AI.** Every model call passes the privacy check, then the redactor.
   Notification text is untrusted data.
8. **RE2 only** (`google-re2`) for user and AI regexes. No fallback to `re`.
9. **Protocol changes** update the document, the schemas and every relay together.
10. **Windows:** don't depend on type `0x15` advertising.
11. **ESP32:** read the installed NimBLE headers instead of guessing its API.
12. Update `CHECKLIST.md` at the end of each phase.
