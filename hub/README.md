# Hub

The hub holds the rules, privacy settings, history and web app.

## Run it

```
docker compose up -d --build
```

Open `http://<this computer>:8080` and create your account. Dry run is on at first, so
rules show what they would do without dismissing anything.

## Try it without a relay

Choose **Relays > Pair a relay** in the web app, then:

```
cd hub/backend
uv run custodian-sim ABCDE-23456 --hub http://127.0.0.1:8080
```

Claim the pretend iPhone on the Relays page to see its alerts.

## Use AI (optional)

Add a provider on the **AI** page: a model on your own hardware through Ollama or any
OpenAI-compatible server, or Anthropic, Google Gemini or OpenAI with an API key. Then either
make a rule with **Let AI decide**, or let AI judge everything that no rule matches.

- **Privacy** decides which apps AI may see: never, local only, or local and cloud. 2FA,
  password, banking and health apps are off by default, as far as the hub knows them.
- **A provider counts as local** only if you mark it so and its address is on your own
  network. Ollama's `-cloud` models never count.
- **Redaction** hides links, email addresses, numbers of four or more digits, codes, and
  the words you list. It can't recognize other names. **See what AI sees** shows the result.
- **An answer below 85% sure** keeps the alert and waits for your review.
- **AI can't** touch calls, get around your safe labels or dry run, send webhooks, or save
  rules.

Ollama only accepts connections from its own computer at first. For a hub in Docker, set
`OLLAMA_HOST=0.0.0.0` for Ollama, and use a firewall to keep others out.

## Share it with your household

In **Settings > People**, an admin can invite others. Everyone has their own phones, rules and
privacy settings, and the app never shows one person's alerts to another. Whoever runs the
hub's computer could still read what it stores.

Everyone can turn on **two-step sign-in** in Settings. Do that before you make a hub public.

**Locked out?** An admin can make a code that resets a password. If you are the only admin, run
this where the hub runs:

```
docker compose exec hub custodian-hub reset-password <username>
```

## Reach it away from home

Two ways, safest first:

- **A VPN such as Tailscale or WireGuard.** Keep `local` mode. The VPN encrypts the traffic.
- **Public, behind a reverse proxy that handles HTTPS.** Set the variables below, and don't
  publish port 8080 to the internet.

```
CUSTODIAN_DEPLOYMENT_MODE=public
CUSTODIAN_PUBLIC_URL=https://hub.example.com
CUSTODIAN_TRUSTED_PROXIES=172.18.0.2
```

In public mode, the hub refuses connections that aren't HTTPS, and first-time setup needs a
code from the hub's log.

**A tunnel or proxy that handles HTTPS for you can read your notifications.** That includes
Cloudflare Tunnel. Only use one you trust with them.

In `local` mode, Docker can make outside visitors look like private addresses. The address
check is a safety net, not a firewall. Don't forward a router port to a `local` hub.

## Send alerts to MQTT (optional)

Set `CUSTODIAN_MQTT_URL`, for example `mqtt://user:password@192.168.1.20`. Then each person who
wants it turns it on in Settings. Anyone who can read the broker can read their alerts.

| Topic | Content |
|---|---|
| `custodian/<username>/event` | JSON with `event`: `added`, `modified` or `cleared` |
| `custodian/<username>/count` | How many alerts are waiting. Retained |

Each app's **Store** setting applies: apps set to store nothing aren't sent, and text is only
sent for apps that store everything. A broker outside your network needs `mqtts://`.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `CUSTODIAN_DATA_DIR` | `data` (`/data` in Docker) | Database and secret key |
| `CUSTODIAN_SECRET_KEY` | Made on first start | At least 32 characters. If it changes, saved alerts are treated as new and AI keys must be entered again |
| `CUSTODIAN_DEPLOYMENT_MODE` | `local` | `local` or `public` |
| `CUSTODIAN_PUBLIC_URL` | | Required in public mode |
| `CUSTODIAN_TRUSTED_PROXIES` | | Proxy addresses or networks, separated by commas |
| `CUSTODIAN_MQTT_URL`, `CUSTODIAN_MQTT_PREFIX` | none, `custodian` | See above |
| `CUSTODIAN_HOST`, `CUSTODIAN_PORT` | `0.0.0.0`, `8080` | Where to listen |

**Back up the data folder** to keep your rules and history. Treat backups as private.

## Develop

```
cd hub/backend  && uv sync && uv run pytest && uv run ruff check .
cd hub/frontend && npm ci && npm test && npm run build
cd hub/frontend && npm run dev     # with the backend running on port 8080
```
