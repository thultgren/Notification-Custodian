# Checklist

## Phase 0: Windows probe

- [x] ANCS packet parser, attribute reassembly and dismissal policy, with tests
- [x] Probe app: pairing check, session restart, UID comparison, clock, labels,
      dismissal, advertising test
- [x] CI builds the `.exe`
- [ ] Run on the owner's PC and iPhone
- [ ] Record the answers to the phase 0 questions in `PLAN.md`

The Bluetooth layer compiles, but it has not yet run against a real iPhone.

## Phase 1: Protocol

- [x] `PROTOCOL_V1.md`, JSON Schemas, fixtures, simulated relay
- [ ] Mark version 1 final, once phase 0 has run

## Phase 2: Hub core

- [x] Pairing, relays, phones, alerts, reconciling, dismissal with failover
- [x] Rules, dry run, privacy, history, webhooks
- [x] Web app
- [x] Docker image, built and started in CI
- [ ] Try public mode behind a real HTTPS proxy

## Phase 3: Windows relay

- [x] Relay core, tested with a fake phone and the real hub
- [x] Tray app with pairing, phone list, start with Windows and `--headless`
- [ ] Run with a real iPhone. The Bluetooth layer has only been compiled
- [ ] Reconnect after sleep, and after the iPhone goes out of range

## Phase 4: ESP32 relay

- [x] Portable core, tested on a PC with sanitizers and against the real hub
- [x] Firmware for ESP32-S3 and classic ESP32, compiled in CI
- [x] Wi-Fi setup over USB, pairing page, light, reset button
- [ ] Run on a real board with a real iPhone
- [ ] Hub-triggered updates (OTA)

## Phase 5: Linux relay

- [x] Relay, `pair`, `add-phone`, `run`, `doctor`, `install-service`
- [x] Tested with a fake BlueZ and against the real hub
- [ ] Run on a real computer with a real iPhone

## Phase 6: AI features

- [x] Providers: OpenAI-compatible (including Ollama), Anthropic, Gemini. Keys encrypted
- [x] Privacy check, redactor with the user's own words, preview of what is sent
- [x] "Let AI decide" rules and optional AI for everything else, with a daily limit
- [x] Needs Review, rule suggestions from repeated decisions, Rule Assistant
- [x] Tested with a pretend model server
- [ ] Try each provider with a real model

## Phase 7: Full UI and release

- [x] Household members, invitations, password resets
- [x] Two-step sign-in with recovery codes
- [x] ESP32 updates from the hub, with SHA-256 and a way back to the old version
- [x] MQTT publishing, and clean-up of history after stricter privacy settings
- [x] Release and publish workflows, web page that sets up an ESP32, CONTRIBUTING and SECURITY
- [ ] Update a real ESP32 from the hub, and check that a bad version is undone
- [ ] Make the first release
- [ ] A new user goes from install to a live dismissal
