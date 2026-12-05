# Expo Mobile Auth Guide

This is the current recommended auth flow for the Expo mobile app.

It reflects the backend contract in `app.py` and `wallet_auth.py`.

For the broader account lifecycle, including chats, subscriptions, billing, and account deletion, use `docs/guides/FRONTEND_ACCOUNT_GUIDE.md` as the canonical guide. This page is the mobile-specific auth subset.

## Short version

The app should:

1. Connect the wallet account.
2. Sign a fresh wallet-auth message for `action=user_hash`.
3. Call `GET /user-hash` with `walletAddress`, `message`, and `signature`.
4. Cache only the returned hashed `userId`.
5. For every later protected request, sign a fresh message again for that endpoint's action.

Do not cache signatures. Do not reuse nonces. Do not send the raw wallet address as `userId`.

## Base URL

Use one canonical backend base URL in the app:

```ts
const DEFAULT_BASE_URL =
  process.env.EXPO_PUBLIC_TEE_ENCLAVE_URL ??
  process.env.EXPO_PUBLIC_TEE_BASE_URL ??
  "https://api.example.com";
```

If your deployment is mounted behind a prefix, include it in the base URL.

If you point the app at a local Docker server, use whatever host port your compose stack publishes. For example, `http://127.0.0.1:5001` and `http://127.0.0.1:5002` are both valid when they map to the same backend. The auth and Apple IAP contract is tied to the server behind that base URL, not to a fixed local port.

## Message format

The backend expects the exact signed message format:

```text
Pryv TEE | action=<action> | nonce=<uuid> | ts=<iso8601>
```

Rules:

- `action` must match the endpoint
- `nonce` must be fresh per request
- `ts` must be recent
- sign the exact string with the wallet account

## Action mapping

- `GET /user-hash` -> `user_hash`
- `GET /chat-history` -> `chat_history_read`
- `GET /chat` -> `chat_read`
- `POST /prompt` -> `prompt`
- `GET /subscription-status` -> `subscription_status`
- `POST /apple-iap/verify` -> `apple_iap_verify`
- `POST /stripe/create-portal-session` -> `stripe_create_portal_session`

`GET /subscription-status` uses `subscription_status`. `subscription_status_read` is stale and will fail against the current server with `ACTION_MISMATCH`.

## Expo reference implementation

```ts
const DEFAULT_BASE_URL =
  process.env.EXPO_PUBLIC_TEE_ENCLAVE_URL ??
  process.env.EXPO_PUBLIC_TEE_BASE_URL ??
  "https://api.example.com";

export type WalletSigner = (params: {
  walletAddress: string;
  message: string;
}) => Promise<string>;

export function getBaseUrl() {
  return DEFAULT_BASE_URL.replace(/\/+$/, "");
}

export function buildAuthMessage(action: string) {
  const nonce =
    globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
  const ts = new Date().toISOString();
  return `Pryv TEE | action=${action} | nonce=${nonce} | ts=${ts}`;
}

export async function signWalletAction(params: {
  walletAddress: string;
  action: string;
  signMessage: WalletSigner;
}) {
  const authMessage = buildAuthMessage(params.action);
  const signature = await params.signMessage({
    walletAddress: params.walletAddress,
    message: authMessage,
  });

  return {
    walletAddress: params.walletAddress,
    authMessage,
    signature,
  };
}

function parseUserHash(payload: Record<string, unknown>) {
  const maybeUserId = payload.user_hash ?? payload.userHash ?? payload.userId;
  if (typeof maybeUserId !== "string" || !/^[a-f0-9]{64}$/i.test(maybeUserId)) {
    throw new Error("user-hash response did not include a valid hashed user id");
  }
  return maybeUserId;
}

export async function fetchUserHash(params: {
  walletAddress: string;
  signMessage: WalletSigner;
  baseUrl?: string;
}) {
  const baseUrl = (params.baseUrl ?? getBaseUrl()).replace(/\/+$/, "");
  const signed = await signWalletAction({
    walletAddress: params.walletAddress,
    action: "user_hash",
    signMessage: params.signMessage,
  });

  const url = new URL(`${baseUrl}/user-hash`);
  url.searchParams.set("walletAddress", signed.walletAddress);
  url.searchParams.set("message", signed.authMessage);
  url.searchParams.set("signature", signed.signature);

  const response = await fetch(url.toString());
  const json = (await response.json()) as Record<string, unknown>;

  if (!response.ok) {
    throw new Error(
      `user-hash failed: ${response.status} ${JSON.stringify(json)}`,
    );
  }

  return parseUserHash(json);
}
```

## What to cache

Cache:

- hashed `userId`, keyed by normalized wallet address

Do not cache:

- `authMessage`
- `signature`
- `nonce`

Also:

- dedupe concurrent `/user-hash` lookups
- clear wallet-scoped caches on disconnect
- clear wallet-scoped caches on account switch

## Request shape by endpoint

For protected `GET` requests, send auth in query params:

- `walletAddress`
- `message`
- `signature`

For `POST /prompt` and other protected `POST` routes, send auth in the JSON body:

- `walletAddress`
- `authMessage`
- `signature`
- hashed `userId` when the route needs it

For Apple IAP on the strict local Docker server, expect real Apple Sandbox or TestFlight verification. That path is not the Xcode StoreKit local-receipt flow.

## Troubleshooting

If you see a frontend error such as:

```text
TypeError: Network request failed
```

that is usually not an auth-contract failure. In that case, check:

1. the API base URL
2. DNS resolution
3. TLS certificate validity for `api.example.com`
4. CORS policy
5. device network connectivity

If wallet auth is wrong, the backend usually returns an HTTP response like:

```json
{
  "error": "Invalid wallet auth",
  "code": "ACTION_MISMATCH"
}
```

or, for `GET /user-hash`:

```json
{
  "error": "Failed to verify."
}
```

Useful checks:

```bash
curl -I https://api.example.com/health/presidio
openssl s_client -connect api.example.com:443 -servername api.example.com </dev/null 2>/dev/null | openssl x509 -noout -subject -ext subjectAltName
```

## Related docs

- `docs/guides/FRONTEND_ACCOUNT_GUIDE.md`
- `docs/PRYV_TEE_API.md`
- `docs/guides/EXPO_REACT_NATIVE_SUBSCRIPTIONS.md`
