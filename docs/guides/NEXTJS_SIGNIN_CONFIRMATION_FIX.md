# Next.js Sign-In Confirmation Fix

This note explains the production sign-in issue we observed on the live Nitro-backed server and what a Next.js TypeScript frontend should change.

## Summary

The backend is stateless. There is no separate server-side session to "confirm" after wallet auth succeeds.

Production logs show that recent failing frontend flows did successfully complete:

- `GET /user-hash`

but then stopped before issuing the normal follow-up account calls:

- `GET /user`
- `GET /subscription-status`

That means the frontend is treating a successful wallet-auth exchange as a failed sign-in, even though the backend already accepted it.

## What Production Logs Showed

Observed on March 17, 2026:

- `2026-03-17T21:10:01.142Z`: `auth.user_hash.start`
- `2026-03-17T21:10:02.087Z`: `auth.user_hash.ok`

The stored production diagnostic payload for that request showed:

- `action: "user_hash"`
- nonce present
- timestamp present
- `ts_age_ms: 188`

That request was accepted by the backend.

After that, there were no `/user` or `/subscription-status` events for the same sign-in attempt.

## Root Cause

The frontend is likely doing one of these:

- treating `/user-hash` as only a preliminary step instead of the actual auth success point
- expecting a separate "server session confirmed" signal that the backend does not implement
- failing to parse the returned hashed user id from the `/user-hash` response
- blocking login on `/user` or `/subscription-status` completing successfully

## Backend Contract

### 1. `GET /user-hash`

Purpose:

- verify wallet auth
- derive the stable hashed Pryv `userId`

Required wallet-auth action:

- `user_hash`

Request query params:

- `walletAddress`
- `message`
- `signature`

Response:

The route returns `user_hash` in Python, but server casing middleware camelizes many responses on the wire. Frontends must accept all of:

- `userHash`
- `user_hash`
- `userId`

### 2. `GET /user`

Purpose:

- hydrate account profile and usage

Required wallet-auth action:

- `user_read`

Request query params:

- `userHash=<hashedUserId>`
- `walletAddress`
- `message`
- `signature`

### 3. `GET /subscription-status`

Purpose:

- fetch entitlement and billing state

Required wallet-auth action:

- `subscription_status`

Do not use:

- `subscription_status_read`

Request query params:

- `userId=<hashedUserId>`
- `walletAddress`
- `message`
- `signature`

## Required Frontend Changes

### 1. Treat `/user-hash` success as sign-in success

If `/user-hash` returns `200` and includes a valid 64-character hash, the wallet auth step succeeded.

The frontend should:

- store that hash as the authenticated Pryv `userId`
- transition UI to signed-in state
- stop showing "server session not confirmed" or similar errors

Do not require `/user` or `/subscription-status` to succeed before the app considers the user signed in.

### 2. Parse the returned hash defensively

Use:

```ts
export function parsePryvUserId(payload: Record<string, unknown>): string {
  const raw = payload.userHash ?? payload.user_hash ?? payload.userId;
  if (typeof raw !== 'string' || !/^[a-f0-9]{64}$/i.test(raw)) {
    throw new Error('response did not include a valid hashed user id');
  }
  return raw;
}
```

### 3. Make `/user` and `/subscription-status` background hydration

After sign-in succeeds:

1. set authenticated state using the hashed user id
2. fetch `/user`
3. fetch `/subscription-status`

If `/user` fails:

- keep the user signed in
- show a recoverable account-loading warning
- retry in the background

If `/subscription-status` fails:

- keep the user signed in
- default entitlement UI to free or unknown
- retry separately

### 4. Sign each protected request separately

Do not reuse the `/user-hash` signature.

Each request must get a fresh message/signature pair with the correct action:

- `/user-hash` -> `user_hash`
- `/user` -> `user_read`
- `/subscription-status` -> `subscription_status`

### 5. Do not invent a backend "session confirmation" state

The backend does not create a cookie-backed or server-memory auth session for this wallet flow.

For this API, "session confirmed" should mean:

- the frontend has a valid hashed `userId`
- optionally, the wallet can still sign authenticated follow-up requests

It should not mean:

- `/user` finished
- `/subscription-status` finished
- a second backend session endpoint returned success

## Suggested Next.js Flow

```ts
type AuthBootstrapResult = {
  userId: string;
  user?: unknown;
  subscription?: unknown;
};

export async function bootstrapPryvAccount(params: {
  walletAddress: string;
  signMessage: (message: string) => Promise<string>;
  baseUrl: string;
}): Promise<AuthBootstrapResult> {
  const authMessage = buildAuthMessage('user_hash');
  const signature = await params.signMessage(authMessage);

  const userHashUrl = new URL('/user-hash', params.baseUrl);
  userHashUrl.searchParams.set('walletAddress', params.walletAddress.toLowerCase());
  userHashUrl.searchParams.set('message', authMessage);
  userHashUrl.searchParams.set('signature', signature);

  const userHashRes = await fetch(userHashUrl.toString(), {
    method: 'GET',
    headers: { Accept: 'application/json' },
  });

  const userHashJson = await userHashRes.json();
  if (!userHashRes.ok) {
    throw new Error(userHashJson?.error || `user-hash failed (${userHashRes.status})`);
  }

  const userId = parsePryvUserId(userHashJson);

  // At this point, sign-in succeeded.
  // Persist userId locally and transition UI to authenticated state now.

  const [userResult, subscriptionResult] = await Promise.allSettled([
    fetchAuthedUser({ baseUrl: params.baseUrl, walletAddress: params.walletAddress, userId, signMessage: params.signMessage }),
    fetchAuthedSubscriptionStatus({ baseUrl: params.baseUrl, walletAddress: params.walletAddress, userId, signMessage: params.signMessage }),
  ]);

  return {
    userId,
    user: userResult.status === 'fulfilled' ? userResult.value : undefined,
    subscription: subscriptionResult.status === 'fulfilled' ? subscriptionResult.value : undefined,
  };
}
```

## UI State Recommendation

Recommended client state machine:

- `signed_out`
- `signing_wallet_message`
- `exchanging_for_user_hash`
- `signed_in_pending_hydration`
- `signed_in_ready`

Do not use:

- `signed_in_but_server_not_confirmed`

That state does not map cleanly to the current backend.

## Logging Recommendation

When troubleshooting frontend auth, log all of:

- request URL path only, not full sensitive query strings
- response status
- parsed response JSON
- parsed `userId`
- `X-Request-Id` response header when present

For example:

```ts
console.log('[AUTH] /user-hash status', res.status);
console.log('[AUTH] /user-hash request id', res.headers.get('x-request-id'));
console.log('[AUTH] /user-hash payload', json);
console.log('[AUTH] parsed userId', userId);
```

If a request fails, include the request id in your error telemetry so backend diagnostics can be correlated quickly.

## Verification Checklist

After updating the Next.js frontend, confirm this exact order in browser devtools:

1. `GET /user-hash` returns `200`
2. frontend extracts a valid 64-char hashed `userId`
3. frontend marks the user signed in
4. `GET /user` is issued with `action=user_read`
5. `GET /subscription-status` is issued with `action=subscription_status`
6. failure of steps 4 or 5 does not bounce the user back to signed-out state

## Related Docs

- [FRONTEND_ACCOUNT_GUIDE.md](./FRONTEND_ACCOUNT_GUIDE.md)
- [PRYV_TEE_API.md](../PRYV_TEE_API.md)
- [FRONTEND_API_GUIDE.md](../api/FRONTEND_API_GUIDE.md)
