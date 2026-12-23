# Contributing

Thank you for helping. The most useful thing right now is **trying it with a real iPhone** and
reporting what happened.

## Before you change code

- Read [PLAN.md](PLAN.md) for the design. [CLAUDE.md](CLAUDE.md) has the commands and the hard
  rules, which apply to people too.
- **Clean room.** Write ANCS code from Apple's specification and platform documentation. Don't
  copy from, or adapt, other ANCS projects. Several use the GPL, which doesn't fit this
  project's MIT license.
- For a larger change, open an issue first.

## Change the protocol

Update these together: [the document](protocol/PROTOCOL_V1.md), `protocol.py`, the generated
schemas, the fixtures and every relay.

## Report a problem

**Remove notification text before you share a log or screenshot.** The programs' own logs never
contain it. Report security problems as described in [SECURITY.md](SECURITY.md).

## Make a release

1. Run `python scripts/version.py 0.2.0`, commit it, and wait for CI.
2. Push the tag `v0.2.0`. GitHub builds everything and makes a draft release.
3. Try the files, then publish the draft. That also publishes the Docker image and the page
   that sets up an ESP32. The page needs **Settings > Pages > Source: GitHub Actions** once.
