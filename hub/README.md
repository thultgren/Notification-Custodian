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

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `CUSTODIAN_DATA_DIR` | `data` (`/data` in Docker) | Database and secret key |
| `CUSTODIAN_SECRET_KEY` | Made on first start | At least 32 characters. If it changes, saved alerts are treated as new |
| `CUSTODIAN_DEPLOYMENT_MODE` | `local` | `local` or `public` |
| `CUSTODIAN_PUBLIC_URL` | | Required in public mode |
| `CUSTODIAN_TRUSTED_PROXIES` | | Proxy addresses or networks, separated by commas |
| `CUSTODIAN_HOST`, `CUSTODIAN_PORT` | `0.0.0.0`, `8080` | Where to listen |

**Back up the data folder** to keep your rules and history. Treat backups as private.

## Develop

```
cd hub/backend  && uv sync && uv run pytest && uv run ruff check .
cd hub/frontend && npm ci && npm test && npm run build
cd hub/frontend && npm run dev     # with the backend running on port 8080
```
