# MCP sidecar

[`pryv_mcp/`](../pryv_mcp) is a separate process that lets MCP clients, such as coding tools, use a subscriber's Pryv plan: chat with a model, preview redaction, run a coding command.

> [!IMPORTANT]
> The [enclave deployment](NITRO_DEPLOYMENT.md#7-feature-impact) disables MCP: the installer stops the sidecar and removes its settings, and an enclave without `MCP_INTERNAL_SHARED_SECRET` answers `500` on `/internal/mcp/*`. There is no supported production setup for MCP today. Use this guide with a backend that you run yourself, for development or testing.

The sidecar handles prompts in plaintext. It must not run on the parent host of an enclave, because the parent must never see them.

## Start it

```bash
python -m pip install -r requirements-mcp.txt
python -m pryv_mcp.asgi
```

It listens on `http://127.0.0.1:3002`, expects the backend on `127.0.0.1:${PARENT_PROXY_PORT:-5000}`, and shares `MCP_INTERNAL_SHARED_SECRET` with it. The [settings](CONFIGURATION.md#mcp-sidecar) are in one table. Two things to set for anything but a quick test: a lasting private file in `MCP_SQLITE_PATH`, and a key in `MCP_JWT_PRIVATE_KEY_PATH` (it is created on first start).

| Route of the sidecar | Purpose |
| --- | --- |
| `GET`, `POST /mcp` | The MCP endpoint. Requests up to 20 MiB, for pictures, PDFs and files |
| `/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource/mcp` | OAuth metadata |
| `/register`, `/authorize`, `/token`, `/revoke` | OAuth for MCP clients |
| `/oauth/interaction`, `/oauth/switch-account` | Sign-in and approval in the browser |
| `/oauth/connections` | Lists the approved apps, with a **Disconnect** button |
| `/health` | State |

## Sign-in and approval

1. The MCP client reads the OAuth metadata and registers.
2. `/authorize` sends the browser to `/oauth/interaction`.
3. That page sends it on to the web app's sign-in (`MCP_WEB_APP_BASE_URL`), which sets a cookie signed with `PRYV_AUTH_SHARED_SECRET`. Signing a wallet text on the sidecar itself needs `MCP_ENABLE_WALLET_LOGIN_FALLBACK=true`.
4. The sidecar checks the cookie and the plan, asks for approval, and issues a code.
5. `/token` exchanges the code for an ES256 access token (15 minutes) and a refresh token that changes with every use.

Anyone can register an app under any name, so the approval page also names the address that receives the access. It cannot be shown inside another site. Access tokens are valid only for `MCP_RESOURCE_SERVER_URL`.

**Ending access.** The subscriber selects **Disconnect** at `/oauth/connections`, or the app sends one of its tokens to `/revoke`. Both end every token of the app at once, and it has to ask again. Deleting the Pryv account also ends the access: an app notices it when it renews its access token, at the latest after 15 minutes.

**What is stored.** Hashes of codes, refresh tokens and browser sessions. Client secrets are stored as they are, because the OAuth library compares them itself. A registration may hold 8,000 characters. The number of registrations is not limited: do that per address in the proxy in front of the sidecar.

## Tools and resources

| Tool | What it does |
| --- | --- |
| `chat.run` | One chat answer. Also as an MCP task |
| `pii.preview` | What a model would get |
| `agent.command` | A coding command: `plan`, `write_code`, `review_code`, `explain_code`, `generate_patch` or `debug`. It returns text and structured results and runs nothing. It sends its prompt without a preview, unless `PRYV_REQUIRE_PREVIEW` blocks it. See [Coding agent](PRIVATE_AGENT_SECURITY.md) |
| `account.status` | The plan |

Resources: `pryv://models`, `pryv://capabilities`.

`chat.run` and `agent.command` need an active plan and count towards its monthly cap, as in the app. Once it is used up they answer `429 limit_reached` with `timeUntilReset`. An answer that reaches the cap ends there, with `limitReached: true`. Redaction is the same as everywhere and cannot be switched off.

## Between sidecar and backend

Every call to `/internal/mcp/*` is signed with HMAC-SHA256 over the method, the path with its query, the time, the nonce, the body's hash and the user. It is valid for five minutes, and each nonce is accepted once by all workers together. Nothing else keeps outsiders away from these paths: use at least 32 random bytes, and block `/internal/` in your proxy. Release sidecar and backend together, because they must agree on what is signed.

## Tests

```bash
python -m pytest tests/test_pryv_mcp_server.py tests/test_pryv_mcp_access.py tests/test_mcp_internal_routes.py
```
