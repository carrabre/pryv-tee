# Pryv Remote MCP Sidecar

This repo now includes a parent-host MCP sidecar in [`pryv_mcp/`](../pryv_mcp).

## Runtime shape

- The Flask app inside the Nitro enclave stays the source of truth for:
  - chat execution
  - PII preview
  - model discovery
  - subscription entitlement
- The new MCP sidecar runs on the AWS parent EC2 host and exposes:
  - `GET/POST /mcp`
  - `/.well-known/oauth-authorization-server`
  - `/.well-known/oauth-protected-resource/mcp`
  - `/authorize`
  - `/token`
  - `/register`
  - `/oauth/interaction`

## Parent-host env

Important variables:

- `MCP_PORT`
- `MCP_DOMAIN_NAME`
- `MCP_PUBLIC_BASE_URL`
- `MCP_ISSUER_URL`
- `MCP_RESOURCE_SERVER_URL`
- `MCP_SQLITE_PATH`
- `MCP_INTERNAL_SHARED_SECRET`
- `MCP_JWT_PRIVATE_KEY_PATH`
- `MCP_COOKIE_SECRET`
- `MCP_SUBSCRIPTION_URL`

The sidecar persists OAuth state in `MCP_SQLITE_PATH`. If `MCP_JWT_PRIVATE_KEY_PEM` is not provided, the sidecar creates an ES256 key at `MCP_JWT_PRIVATE_KEY_PATH` on first boot.

## Enclave env

The enclave only needs the shared-secret and verifier knobs used by `/internal/mcp/*`:

- `MCP_INTERNAL_SHARED_SECRET`
- `MCP_INTERNAL_NONCE_TTL_MS`
- `MCP_INTERNAL_MAX_SKEW_MS`
- `MCP_DEFAULT_RPM`
- `MCP_DEFAULT_TPM`

## Browser auth flow

1. The MCP client discovers OAuth metadata from the sidecar.
2. `/authorize` creates a pending auth request and redirects the browser to `/oauth/interaction`.
3. The user signs a wallet-auth message with the wallet tied to their Pryv subscription.
4. The sidecar verifies the signature, checks live entitlement, stores consent, and issues an auth code.
5. `/token` exchanges the code for an ES256 access token and an optional rotating refresh token.

## MCP surface

Resources:

- `pryv://models`
- `pryv://capabilities`

Tools:

- `chat.run`
- `pii.preview`
- `account.status`

`chat.run` advertises optional task support. Standard calls return a final structured result. Task-augmented calls create an MCP task and complete it with the same structured payload.
