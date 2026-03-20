# Tempo Wallet Setup Guide

This repo is a backend-first codebase, so there is no app frontend here to patch directly.

The current Pryv server already supports EVM wallet auth. To use Tempo Wallet, the frontend only needs to:

1. connect the Tempo wallet account
2. sign Pryv's exact auth message format
3. call the existing Pryv endpoints with that signature

For the canonical Pryv auth contract, see:

- `wallet_auth.py`
- `docs/guides/FRONTEND_ACCOUNT_GUIDE.md`
- `docs/guides/EXPO_MOBILE_AUTH_GUIDE.md`

## What matters for Pryv

Pryv does not require a Tempo-specific backend integration.

It only requires that the wallet can sign the exact message string below with the connected EVM address:

```text
Pryv TEE | action=<action> | nonce=<uuid> | ts=<iso8601>
```

The resulting signature is then sent to Pryv with the wallet address.

## Assumption

Use this guide when Tempo exposes either:

- an injected EIP-1193 provider
- or a wallet SDK method that can sign an arbitrary message for an EVM account

If Tempo's latest docs expose a custom provider object instead of `window.ethereum`, only the provider discovery layer changes. The Pryv message format and endpoint calls stay the same.

## Minimal web setup

The safest integration surface for Pryv is a small wallet adapter that returns:

- `walletAddress`
- `signMessage({ walletAddress, message })`

### `tempoWallet.ts`

```ts
export type WalletSigner = (params: {
  walletAddress: string;
  message: string;
}) => Promise<string>;

type Eip1193Provider = {
  request(args: { method: string; params?: unknown[] | object }): Promise<unknown>;
};

export function getTempoProvider(): Eip1193Provider {
  const injected = (globalThis as typeof globalThis & {
    ethereum?: Eip1193Provider;
  }).ethereum;

  if (!injected) {
    throw new Error("Tempo wallet provider not found");
  }

  return injected;
}

export async function connectTempoWallet(provider = getTempoProvider()) {
  const accounts = await provider.request({
    method: "eth_requestAccounts",
  });

  const walletAddress = Array.isArray(accounts) ? String(accounts[0] ?? "") : "";
  if (!/^0x[a-fA-F0-9]{40}$/.test(walletAddress)) {
    throw new Error("Tempo wallet did not return a valid EVM account");
  }

  return { walletAddress: walletAddress.toLowerCase(), provider };
}

export function createTempoWalletSigner(provider = getTempoProvider()): WalletSigner {
  return async ({ walletAddress, message }) => {
    const signature = await provider.request({
      method: "personal_sign",
      params: [message, walletAddress],
    });

    if (typeof signature !== "string" || !signature.startsWith("0x")) {
      throw new Error("Tempo wallet did not return a valid signature");
    }

    return signature;
  };
}
```

If Tempo's provider requires a different signing method name, adapt only `createTempoWalletSigner`. The rest of the Pryv flow remains unchanged.

## Pryv auth helpers

Use the same helpers already documented for Pryv clients.

```ts
export function buildWalletAuthMessage(action: string) {
  const nonce =
    globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
  const ts = new Date().toISOString();
  return `Pryv TEE | action=${action} | nonce=${nonce} | ts=${ts}`;
}

export async function signWalletAction(params: {
  walletAddress: string;
  action: string;
  signMessage: (params: {
    walletAddress: string;
    message: string;
  }) => Promise<string>;
}) {
  const authMessage = buildWalletAuthMessage(params.action);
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
```

## End-to-end sign-in example

`GET /user-hash` is the first call every Pryv frontend should make after wallet connection.

```ts
function getApiBaseUrl() {
  return (
    process.env.NEXT_PUBLIC_TEE_ENCLAVE_URL ??
    process.env.NEXT_PUBLIC_TEE_BASE_URL ??
    "https://api.pryv.ai"
  ).replace(/\/+$/, "");
}

function parseUserHash(payload: Record<string, unknown>) {
  const maybeUserId = payload.user_hash ?? payload.userHash ?? payload.userId;
  if (typeof maybeUserId !== "string" || !/^[a-f0-9]{64}$/i.test(maybeUserId)) {
    throw new Error("user-hash response did not include a valid hashed user id");
  }
  return maybeUserId;
}

export async function signInWithTempoWallet() {
  const { walletAddress, provider } = await connectTempoWallet();
  const signMessage = createTempoWalletSigner(provider);

  const signed = await signWalletAction({
    walletAddress,
    action: "user_hash",
    signMessage,
  });

  const url = new URL(`${getApiBaseUrl()}/user-hash`);
  url.searchParams.set("walletAddress", signed.walletAddress);
  url.searchParams.set("message", signed.authMessage);
  url.searchParams.set("signature", signed.signature);

  const response = await fetch(url.toString(), {
    method: "GET",
    headers: { Accept: "application/json" },
  });

  const json = await response.json();
  if (!response.ok) {
    throw new Error(json?.error || `user-hash failed (${response.status})`);
  }

  const userId = parseUserHash(json);
  return { walletAddress, userId, signMessage };
}
```

## Protected follow-up requests

After `/user-hash`, cache only the hashed Pryv `userId`.

For every later protected request:

1. build a new auth message for that endpoint action
2. sign it again with Tempo
3. send `walletAddress`, `authMessage`, and `signature`

Examples:

- `GET /user` -> `user_read`
- `GET /chat-history` -> `chat_history_read`
- `POST /prompt` -> `prompt`
- `GET /subscription-status` -> `subscription_status`
- `POST /stripe/create-portal-session` -> `stripe_create_portal_session`
- `DELETE /account` -> `account_delete`

Do not reuse the `/user-hash` signature for any other route.

## Example protected GET request

```ts
export async function fetchAuthedUser(params: {
  walletAddress: string;
  userId: string;
  signMessage: (params: {
    walletAddress: string;
    message: string;
  }) => Promise<string>;
}) {
  const signed = await signWalletAction({
    walletAddress: params.walletAddress,
    action: "user_read",
    signMessage: params.signMessage,
  });

  const url = new URL(`${getApiBaseUrl()}/user`);
  url.searchParams.set("userId", params.userId);
  url.searchParams.set("walletAddress", signed.walletAddress);
  url.searchParams.set("authMessage", signed.authMessage);
  url.searchParams.set("signature", signed.signature);

  const response = await fetch(url.toString(), {
    method: "GET",
    headers: { Accept: "application/json" },
  });

  const json = await response.json();
  if (!response.ok) {
    throw new Error(json?.error || `user failed (${response.status})`);
  }

  return json;
}
```

## Example protected POST request

```ts
export async function fetchSubscriptionPortal(params: {
  walletAddress: string;
  userId: string;
  returnUrl: string;
  signMessage: (params: {
    walletAddress: string;
    message: string;
  }) => Promise<string>;
}) {
  const signed = await signWalletAction({
    walletAddress: params.walletAddress,
    action: "stripe_create_portal_session",
    signMessage: params.signMessage,
  });

  const response = await fetch(`${getApiBaseUrl()}/stripe/create-portal-session`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify({
      userId: params.userId,
      returnUrl: params.returnUrl,
      walletAddress: signed.walletAddress,
      authMessage: signed.authMessage,
      signature: signed.signature,
    }),
  });

  const json = await response.json();
  if (!response.ok) {
    throw new Error(json?.error || `portal session failed (${response.status})`);
  }

  return json;
}
```

## Tempo-specific checklist

- connect the active Tempo account before calling Pryv
- normalize the connected address to lowercase for client storage
- use the exact Pryv auth message format
- sign a fresh message for every protected request
- store Pryv's hashed `userId`, not the raw wallet address, as the account id
- branch subscription UI from `GET /subscription-status`, not local wallet state

## Troubleshooting

### `Tempo wallet provider not found`

Tempo may not inject on `window.ethereum` in your target environment. Replace `getTempoProvider()` with Tempo's documented provider lookup and keep the rest of the flow unchanged.

### `403 Invalid wallet auth`

Usually one of:

- wrong action name
- reused nonce
- expired timestamp
- signature created for a different message
- sending raw wallet address where Pryv expects hashed `userId`

### `/user-hash` succeeds but app still looks signed out

Treat `/user-hash` success as a successful sign-in. Hydrate `/user` and `/subscription-status` after that, but do not block authenticated UI on those follow-up calls.

## Related docs

- `docs/guides/FRONTEND_ACCOUNT_GUIDE.md`
- `docs/guides/EXPO_MOBILE_AUTH_GUIDE.md`
- `docs/guides/NEXTJS_SIGNIN_CONFIRMATION_FIX.md`
- `docs/PRYV_TEE_API.md`
