# Production 502 Bad Gateway and Connection Timeout

## Symptoms

- **502 Bad Gateway** on `https://www.pryv.ai/api/tee/user-hash`, `/api/subscribe/prices`, `/api/subscribe/status`
- **ERR_CONNECTION_TIMED_OUT** on `https://api.pryv.ai/stripe/price-details`, `https://api.pryv.ai/stripe/user-data/...`
- Everything works locally (same app, same routes).

## Root cause (infrastructure, not app code)

These errors indicate a **deployment / proxy / networking** problem, not a bug in this repo.

### 1. 502 on www.pryv.ai

The frontend calls:

| Frontend URL | This app’s route |
|--------------|-------------------|
| `www.pryv.ai/api/tee/user-hash` | `/user-hash` |
| `www.pryv.ai/api/subscribe/prices` | `/stripe/prices` |
| `www.pryv.ai/api/subscribe/status` | `/subscription-status` |

A reverse proxy in front of **www.pryv.ai** (Vercel, Cloudflare, nginx, etc.) must:

1. Forward `/api/tee/*` and `/api/subscribe/*` to the **TEE backend** (this app).
2. Either strip the prefix (e.g. `/api/tee/user-hash` → upstream `/user-hash`) or the backend is mounted under that prefix.
3. Reach an **upstream that is running and healthy**.

**502** means the proxy received an invalid or no response from the upstream. Typical causes:

- **Upstream not running** — TEE backend (or the host that serves it) is down.
- **Wrong upstream URL** — Proxy points to the wrong host/port or path.
- **Upstream timeout** — Backend is slow or stuck; proxy times out and returns 502.
- **Upstream crash** — Backend returns 5xx or closes the connection; proxy surfaces 502.

### 2. ERR_CONNECTION_TIMED_OUT on api.pryv.ai

The client cannot open a TCP connection to **api.pryv.ai** at all. Common causes:

- **Nothing listening** — Caddy (or whatever serves api.pryv.ai) or the TEE app is not running on that host.
- **DNS** — api.pryv.ai does not resolve to the server where the app is deployed.
- **Firewall / security group** — Port 443 (or 80) is not open to the internet.
- **Wrong server** — Deployment or Caddy is bound to a different host/port (e.g. only `localhost`).

The `Caddyfile` in this repo shows api.pryv.ai reverse-proxying to `0.0.0.0:{$AUTODNS_REVERSE_PROXY_PORT}`. That only works if:

- Caddy is running on the machine that receives traffic for api.pryv.ai.
- `AUTODNS_REVERSE_PROXY_PORT` is set and the TEE app (or another backend) is listening on that port.

## What to check (production)

1. **Is the TEE backend running?**
   - On the host that should serve api.pryv.ai (or the upstream used by www.pryv.ai), confirm the process is up (e.g. `curl http://localhost:5000/health` or the port you use).

2. **How does www.pryv.ai route to the API?**
   - Inspect the config that proxies www.pryv.ai (Vercel rewrites, Cloudflare Workers, nginx `proxy_pass`, etc.).
   - Confirm the upstream URL is correct and that `/api/tee/*` and `/api/subscribe/*` map to the TEE backend as in the table above.

3. **Is api.pryv.ai reachable?**
   - From your machine: `curl -v https://api.pryv.ai/health`.
   - If this times out, the problem is before the app (DNS, firewall, or nothing listening on that host/port).

4. **Caddy / reverse proxy**
   - If you use the repo’s Caddyfile, ensure Caddy is running and `AUTODNS_REVERSE_PROXY_PORT` points to the TEE app.
   - Check Caddy and app logs for connection or upstream errors.

5. **Two hosts (www vs api)**
   - If www.pryv.ai proxies to api.pryv.ai for `/api/tee` and `/api/subscribe`, then fixing api.pryv.ai (so it responds to `curl https://api.pryv.ai/health`) is the first step; 502 on www.pryv.ai will often clear once the api host is up and reachable.

## Summary

| Symptom | Likely cause |
|--------|----------------|
| 502 on www.pryv.ai/api/tee/... and /api/subscribe/... | Upstream (TEE backend) down, wrong URL, or proxy timeout. |
| ERR_CONNECTION_TIMED_OUT on api.pryv.ai | Nothing listening on api.pryv.ai, or DNS/firewall blocking. |

No code change in this repo is required for “everything works locally” — the app is fine; fix the production deployment, proxy config, and/or DNS and firewall so the backend is running and reachable at the URLs the frontend uses.
