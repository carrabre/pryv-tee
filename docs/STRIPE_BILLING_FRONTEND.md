# Stripe Billing Frontend Integration

This document describes the current billing path used by the `pryv-chat-ui-latest` web app, plus the raw Stripe-related endpoints exposed by this server.

## Current frontend flow

For the current Next.js web app, the browser should not call `https://api.pryv.ai/stripe/*` directly.

The browser-facing routes are:

| Frontend route | Purpose |
| --- | --- |
| `GET /api/subscribe/prices` | Fetch configured Stripe price IDs for `basic` and `pro`. |
| `GET /api/subscribe/price-details` | Fetch formatted pricing metadata for `basic` and `pro`. |
| `POST /api/subscribe` | Create a Stripe Checkout session. |
| `POST /api/subscribe/portal` | Create a Stripe Billing Portal session. |
| `GET /api/subscribe/status` | Read the current subscription state for the signed-in user. |

Those Next routes proxy to the raw TEE billing routes on this server:

| Raw backend route | Purpose |
| --- | --- |
| `GET /stripe/prices` | Return `{ prices: { basic, pro } }` from env-configured plans. |
| `GET /stripe/price-details` | Return Stripe price metadata plus UI-safe display fields and the configured plan usage cap. |
| `POST /stripe/create-checkout-session` | Create Stripe Checkout session. |
| `POST /stripe/create-portal-session` | Create Stripe Billing Portal session. |
| `GET /subscription-status` | Return normalized entitlement state. |
| `GET /subscription-details` | Return full subscription details. |

## Correct local endpoints

If you are testing the current web app locally, the endpoints you should hit in the browser are:

- `http://127.0.0.1:8743/api/subscribe/prices`
- `http://127.0.0.1:8743/api/subscribe/price-details`

Those currently return configured values locally.

The underlying local server endpoints are:

- `http://127.0.0.1:5001/stripe/prices`
- `http://127.0.0.1:5001/stripe/price-details`

## Important local-development behavior

In the current frontend, billing is resolved differently in development than in production.

In development, the billing proxy prefers these upstream bases first:

- `http://127.0.0.1:5001`
- `http://localhost:5001`

Only after that does it fall back to:

- `TEE_ENCLAVE_URL`
- `NEXT_PUBLIC_TEE_ENCLAVE_URL`
- `NEXT_PUBLIC_TEE_ENDPOINT`

This means local billing can work even when the broader frontend is otherwise configured against `api.pryv.ai`.

## Required server configuration

This server exposes billing plans only when these env vars are present:

- `STRIPE_SECRET_KEY`
- `STRIPE_WEBHOOK_SECRET`
- `STRIPE_PRICE_ID_BASIC`
- `STRIPE_PRICE_ID_PRO`
- `STRIPE_PRODUCT_ID_BASIC`
- `STRIPE_PRODUCT_ID_PRO`

The price list served by `/stripe/prices` is built from the env-configured plans in `plans.py`. `GET /stripe/price-details` keeps Stripe's raw `unit_amount` in minor units and also returns `unit_amount_major`, `unit_amount_decimal`, `display_amount`, `display_price`, and `plan_max_usd_spent` so UIs do not have to guess how to format or compare pricing. Restart the backend process after changing Stripe env vars so the running app reloads them.

## Required frontend configuration

For the current Next.js app:

- `NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY` is required in the browser.
- One of `TEE_ENCLAVE_URL`, `NEXT_PUBLIC_TEE_ENCLAVE_URL`, or `NEXT_PUBLIC_TEE_ENDPOINT` must be set for production billing proxying.

In local dev, billing can still resolve through `127.0.0.1:5001` even if the public TEE env points elsewhere.

## Recommended frontend integration

For the current web app, use the internal Next routes:

```typescript
async function getBillingPrices() {
  const res = await fetch('/api/subscribe/prices', {
    cache: 'no-store',
    credentials: 'include',
    headers: {Accept: 'application/json'},
  })

  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return (await res.json()) as {
    prices: Partial<Record<'basic' | 'pro', string>>
    stripeConfigured?: boolean
  }
}

async function getBillingPriceDetails() {
  const res = await fetch('/api/subscribe/price-details', {
    cache: 'no-store',
    credentials: 'include',
    headers: {Accept: 'application/json'},
  })

  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return (await res.json()) as {
    prices: Partial<Record<'basic' | 'pro', unknown>>
    errors?: Partial<Record<'basic' | 'pro', string>> | null
    stripeConfigured: boolean
  }
}
```

Use these routes for reads because they preserve the current frontend behavior, including:

- the shared billing upstream resolution
- dev fallback to local `5001`
- `no-store` behavior
- normalized `stripeConfigured` and error payloads

## When to call the raw backend directly

Call the raw `/stripe/*` endpoints directly only if you are building a separate client that does not go through the current Next.js web app.

For the current web app, direct browser calls to the raw backend are stale guidance and should be avoided.

## Quick verification checklist

If local billing is expected to work, verify all four of these:

1. `GET http://127.0.0.1:8743/api/subscribe/prices`
2. `GET http://127.0.0.1:8743/api/subscribe/price-details`
3. `GET http://127.0.0.1:5001/stripe/prices`
4. `GET http://127.0.0.1:5001/stripe/price-details`

If the first two fail but the second two work, the problem is in the frontend proxy layer.

If the second two fail, the problem is in the billing backend configuration.
