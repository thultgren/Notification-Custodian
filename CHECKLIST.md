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
- [ ] Not started

## Phase 5: Linux relay
- [ ] Not started

## Phase 6: AI features
- [ ] Not started

## Phase 7: Full UI and release
- [ ] Not started
