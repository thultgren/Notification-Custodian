# Security

Notifications are private, and a hub can dismiss them, so security problems matter here.

## Report a problem

Please don't open a public issue. Use **Report a vulnerability** in this repository's
**Security** tab. Only the latest version gets fixes.

## What it protects

- Relays and browsers need a token or a password. Tokens are stored as hashes and can be revoked.
- Text is stored only as your privacy settings allow, and never written to logs.
- AI gets an alert only after the privacy check, and after redaction where it is on.
- Relays refuse to act on incoming calls, and only press buttons whose label you allowed.

## What it can't protect

- **Whoever controls the hub's computer** can read its database and memory. The database isn't
  encrypted. API keys in it are, with a key from the same data folder.
- **A VPN, proxy or tunnel that handles HTTPS for you** can read everything that passes through.
- **An unlocked relay.** Someone who holds an ESP32 can read its Wi-Fi password and hub token from
  its memory. Remove a lost relay in the web app.
- **Cloud AI providers** see the alerts that you let them judge. Redaction can miss names.
