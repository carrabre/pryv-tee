# Stripe Billing Session Management (TypeScript Frontend)

This README shows how to invoke the Stripe subscription flows that `app.py` already exposes. The TEE encloses all sensitive logic (API keys, price validation, webhook storage), so the frontend only needs the publishable key plus a few fetch helpers to steer customers toward checkout or the billing portal.

## What you get
- Fetch server-approved price IDs so the UI never hardcodes Stripe secrets.
- Create subscription Checkout sessions and redirect with `@stripe/stripe-js`.
- Open the Stripe Billing Customer Portal for upgrades, payment-method updates, or cancellations.
- Read subscription state to decide when to show checkout vs. manage billing CTAs.

## Prerequisites

### Server configuration (`.env` consumed by Flask)
- `STRIPE_SECRET_KEY` – server-side key used by `stripe_httpx`.
- `STRIPE_WEBHOOK_SECRET` – signature verification for `/stripe/webhook`.
- `STRIPE_PRICE_ID_BASIC` / `STRIPE_PRICE_ID_PRO` (+ matching `STRIPE_PRODUCT_ID_*`) – exposed via `/stripe/prices`.
- `PLAN_MAX_USD_SPENT_*` – already required; keeps request limits aligned with tiers.

All of the variables above are documented in `docs/README.md#configuration--secrets`. Restart the server whenever you change them.

### Frontend configuration
- Install Stripe’s browser SDK where your React/Next.js app runs:
  ```bash
  npm install @stripe/stripe-js
  ```
- Export the server base URL and publishable key to the browser:
  ```bash
  # .env.local (Next.js example)
  NEXT_PUBLIC_TEE_ENCLAVE_URL=https://tee.pryv.xyz
  NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY=pk_live_xxx    # or pk_test_xxx locally
  ```
  The publishable key **must** start with `pk_`; never embed your secret key in the frontend bundle.

## API surface exposed by the enclave

| Method & Path | Purpose | Request essentials | Response gist |
| --- | --- | --- | --- |
| `GET /stripe/prices` | Returns `{ prices: { tier: priceId } }` based on the env-configured plans. | none | 200 + map |
| `GET /stripe/price-details` | Enrich UI with amount/currency/interval for each tier. | none | 200 + `{ prices: { tier: {...} } }` |
| `POST /stripe/create-checkout-session` (alias `/api/subscribe`) | Creates a subscription Checkout session and stores `user_id` metadata. | JSON `{ userId, priceId? , tier?, successRedirect?, cancelRedirect? }` | 200 + `{ sessionId, url }` |
| `POST /stripe/create-portal-session` | Generates a Stripe Billing Portal link for an existing customer. | JSON `{ userId?, subscriptionId?, returnUrl? }` + wallet auth (or API key) | 200 + `{ url }` |
| `GET /subscription-status?userId=...` | Returns the server's unified entitlement snapshot for the account. | `userId` query param + wallet auth (or API key) | 200 + `{ has_subscription, status, tier, ui_state, provider, expires_at, ... }` |
| `GET /subscription-details?userId=...` | Fetches the full Stripe subscription payload (server-to-server). | `userId` query param + wallet auth (or API key) | Stripe JSON |

> Tip: hit `http://localhost:8000/stripe-test` in DEBUG mode to see each endpoint wired together in plain JavaScript before porting to your TypeScript UI.
>
> Note: wallet auth requires `walletAddress`, `message`, and `signature` (anti-replay). In local dev, `LOCAL_DEV_AUTH_BYPASS=1` can bypass signature checks for loopback requests.

## What `/subscription-status` returns
`GET /subscription-status?userId=...` is the main account-status read endpoint on the server. It returns the normalized subscription view used by the UI, regardless of whether the entitlement came from Stripe or Apple IAP.

Example response:

```json
{
  "has_subscription": true,
  "status": "active",
  "subscription_id": "sub_123",
  "expires_at": 1768888000000,
  "plan_id": "price_abc",
  "tier": "pro",
  "cancel_at_period_end": false,
  "cancel_at": null,
  "has_pending_update": false,
  "ui_state": "subscribed_pro",
  "previous_plan_id": null,
  "previous_tier": null,
  "plan_change": null,
  "plan_changed_at": null,
  "current_period_end": 1768888000000,
  "current_period_start": 1766296000000,
  "provider": "stripe",
  "updated_at": 1766296005000
}
```

Notes:
- If the account has no active subscription, the server returns `has_subscription: false`, `tier: "free"`, `ui_state: "free"`, and `provider: null`.
- When the entitlement comes from Apple, the payload may also include `apple: { environment, original_transaction_id }`.
- `ui_state` is what the frontend should branch on for UX details like active, cancelled-at-period-end, upgraded, or downgraded states.

## TypeScript helper module

Create a lightweight client (e.g. `frontend/lib/stripeBilling.ts`) that wraps the endpoints and stripe-js. This keeps components tiny and enforces consistent error reporting.

```typescript
// frontend/lib/stripeBilling.ts
import { loadStripe, Stripe } from '@stripe/stripe-js'

const stripePromise = loadStripe(
  process.env.NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY ?? ''
)

const API_BASE =
  process.env.NEXT_PUBLIC_TEE_ENCLAVE_URL ?? 'http://localhost:8000'

async function fetchJson<T>(
  path: string,
  init?: RequestInit
): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    ...init
  })
  if (!res.ok) {
    const detail = await res.text()
    throw new Error(`Stripe API (${path}) failed: ${res.status} ${detail}`)
  }
  return res.json() as Promise<T>
}

export type StripeTier = 'basic' | 'pro'

export type SubscriptionStatus = {
  has_subscription: boolean
  status: string | null
  subscription_id?: string | null
  expires_at?: number | null
  plan_id?: string | null
  tier: 'free' | StripeTier | string
  cancel_at_period_end?: boolean
  cancel_at?: number | null
  has_pending_update?: boolean
  ui_state: string
  previous_plan_id?: string | null
  previous_tier?: string | null
  plan_change?: 'upgrade' | 'downgrade' | string | null
  plan_changed_at?: number | null
  current_period_end?: number | null
  current_period_start?: number | null
  provider: 'stripe' | 'apple' | string | null
  updated_at?: number | null
  apple?: {
    environment?: string | null
    original_transaction_id?: string | null
  }
}

type AuthContext =
  | { apiKey: string }
  | { walletAddress: string; message: string; signature: string }

function buildAuthedPath(path: string, auth: AuthContext) {
  const url = new URL(`${API_BASE}${path}`)
  const headers: HeadersInit = {}

  if ('apiKey' in auth) {
    headers.Authorization = `Bearer ${auth.apiKey}`
  } else {
    url.searchParams.set('walletAddress', auth.walletAddress)
    url.searchParams.set('message', auth.message)
    url.searchParams.set('signature', auth.signature)
  }

  return {
    path: `${url.pathname}${url.search}`,
    headers
  }
}

export async function listPriceIds() {
  return fetchJson<{ prices: Record<string, string> }>('/stripe/prices')
}

type CheckoutOptions = {
  priceId?: string
  tier?: StripeTier
  successRedirect?: string
  cancelRedirect?: string
}

export async function startSubscriptionCheckout(
  userId: string,
  options: CheckoutOptions
) {
  if (!userId) throw new Error('Missing userId for checkout')
  const stripe = await stripePromise
  if (!stripe) throw new Error('Stripe publishable key not configured')

  const payload = {
    userId,
    ...('priceId' in options ? { priceId: options.priceId } : {}),
    ...('tier' in options ? { tier: options.tier } : {}),
    ...('successRedirect' in options
      ? { successRedirect: options.successRedirect }
      : {}),
    ...('cancelRedirect' in options
      ? { cancelRedirect: options.cancelRedirect }
      : {})
  }

  const { sessionId } = await fetchJson<{ sessionId: string }>(
    '/stripe/create-checkout-session',
    { method: 'POST', body: JSON.stringify(payload) }
  )

  const { error } = await stripe.redirectToCheckout({ sessionId })
  if (error) throw error
}

export async function openBillingPortal(
  userId: string,
  returnUrl: string,
  auth: AuthContext
) {
  const { headers } = buildAuthedPath('/', auth)
  const { url } = await fetchJson<{ url: string }>(
    '/stripe/create-portal-session',
    {
      method: 'POST',
      headers,
      body: JSON.stringify({ userId, returnUrl })
    }
  )
  window.location.assign(url)
}

export async function getSubscriptionStatus(
  userId: string,
  auth: AuthContext
) {
  const { path, headers } = buildAuthedPath(
    `/subscription-status?userId=${encodeURIComponent(userId)}`,
    auth
  )
  return fetchJson<SubscriptionStatus>(path, { headers })
}
```

### Notes on redirects
`app.py`'s `validate_redirect_url` currently allows `https://pryv.xyz`, `https://app.pryv.xyz`, `http://localhost`, `http://127.0.0.1`, and the custom URI schemes `pryv://`, `pryvapp://`, and `com.pryv.xyz://`. Update that allowlist before passing new deep links in `successRedirect`/`cancelRedirect`.

## Creating a subscription checkout flow
1. **Render plan cards** – hydrate UI with `await listPriceIds()` or `GET /stripe/price-details` so the select box stays in sync with the backend.
2. **Collect a `userId`** – this is the same identifier you send to `/prompt`; the server stores it in `metadata[user_id]`.
3. **Call `startSubscriptionCheckout(userId, { priceId })`** from your button handler.
4. **Let Stripe host the payment step** – the helper uses `stripe.redirectToCheckout`, so no card data ever touches your app.
5. **Post-checkout** – webhooks store the subscription on Pinata/IPFS; `/subscription-status` will flip to `has_subscription: true`. Use `successRedirect` to bring the user back into your app (defaults to `/success` served by Flask).

```typescript
// Example React handler
import { startSubscriptionCheckout } from '@/lib/stripeBilling'

async function handleSubscribe(tier: 'basic' | 'pro') {
  setLoading(true)
  try {
    await startSubscriptionCheckout(currentUserId, {
      tier,
      successRedirect: 'https://app.pryv.xyz/payments/success',
      cancelRedirect: 'https://app.pryv.xyz/payments/cancelled'
    })
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Checkout failed')
  } finally {
    setLoading(false)
  }
}
```

## Managing billing via the Customer Portal
Only show the portal button when `getSubscriptionStatus` reports an active subscription.

```typescript
import { openBillingPortal } from '@/lib/stripeBilling'

function ManageBillingButton({
  userId,
  walletAuth
}: {
  userId: string
  walletAuth: { walletAddress: string; message: string; signature: string }
}) {
  const [loading, setLoading] = useState(false)

  return (
    <button
      disabled={loading}
      onClick={async () => {
        setLoading(true)
        try {
          await openBillingPortal(
            userId,
            'https://app.pryv.xyz/payments/manage',
            walletAuth
          )
        } finally {
          setLoading(false)
        }
      }}
    >
      Manage billing
    </button>
  )
}
```

The server now defaults `returnUrl` to `https://pryv.xyz/manage` and validates any override with the same whitelist that protects checkout `successRedirect`/`cancelRedirect` URLs. Invalid values will surface as an HTTP 400 error.

`returnUrl` must be an allowlisted origin (see note above). Stripe will push the customer back there after they change plans, download invoices, or update cards.

## Reading subscription state for UI logic
- `GET /subscription-status?userId=...` → unified account entitlement snapshot (`has_subscription`, `tier`, `ui_state`, `provider`, `expires_at`, and related metadata), cached in Pinata.
- `GET /subscription-details?userId=...` → live Stripe payload (use sparingly if you need `current_period_end`, `items`, etc.).

Typical UI pattern:
1. On app load, fetch `subscription-status`.
2. If `has_subscription` is false, show the checkout CTA.
3. If true, hide checkout and expose the portal button plus plan metadata (maybe call `/stripe/price-details` to show what "Pro" includes).

## ⚠️ API Polling Best Practices

The backend caches subscription and user data for **10 seconds** to reduce load on the underlying Pinata/IPFS storage. Excessive polling can trigger rate limits.

### Recommended Polling Intervals

| Endpoint | Recommended Interval | Notes |
|----------|---------------------|-------|
| `/subscription-status` | **10+ seconds** | Cached server-side; polling faster provides no benefit |
| `/subscription-details` | **30+ seconds** | Live Stripe call, use sparingly |
| `/user` | **10+ seconds** | Cached server-side |

### Post-Checkout Polling Pattern

After a successful Stripe checkout, the webhook may take a few seconds to process. Use exponential backoff:

```typescript
async function pollSubscriptionStatus(
  userId: string,
  auth: AuthContext,
  maxAttempts = 5,
  initialDelay = 2000
) {
  for (let i = 0; i < maxAttempts; i++) {
    const status = await getSubscriptionStatus(userId, auth)
    if (status.has_subscription) {
      return status
    }
    // Exponential backoff: 2s, 4s, 8s, 16s, 32s
    const delay = initialDelay * Math.pow(2, i)
    await new Promise(r => setTimeout(r, delay))
  }
  throw new Error('Subscription not found after checkout')
}
```

### Don't Do This ❌

```typescript
// BAD: Polling every 500ms will overwhelm the API
setInterval(() => getSubscriptionStatus(userId), 500)

// BAD: Multiple simultaneous status checks
Promise.all([
  getSubscriptionStatus(userId),
  getSubscriptionDetails(userId),
  getUserData(userId)
])
```

### Do This ✅

```typescript
// GOOD: Single request on page load, cache locally
const [status, setStatus] = useState(null)

useEffect(() => {
  getSubscriptionStatus(userId).then(setStatus)
}, [userId])

// GOOD: Refresh on user action (not timer)
const handleRefresh = () => getSubscriptionStatus(userId).then(setStatus)
```

## Webhooks & local testing
- Production webhooks hit `POST /stripe/webhook` and store subscriptions via `save_user_subscription`.
- DEBUG builds additionally expose `/stripe/webhook/test` and `/stripe-test` (the HTML playground in `templates/stripe_test.html`) so you can simulate events without live Stripe calls.
- When iterating locally, run `ngrok http 8000` and use the forwarding URL inside the Stripe Dashboard so the webhook signature matches your `STRIPE_WEBHOOK_SECRET`.

## Troubleshooting checklist
- `Missing default configuration` errors during portal creation mean Stripe Billing Portal wasn’t enabled yet; `create_portal_session` auto-creates a minimal configuration, but verify it once in the dashboard.
- `Invalid priceId` responses mean the frontend is trying to use a price that isn’t present in `plans.py` / env. Always derive IDs from `/stripe/prices`.
- `Stripe not initialized` exceptions come from `loadStripe` receiving an empty publishable key—double-check `NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY`.
- If redirects silently fail on mobile, confirm the deep-link scheme is allowlisted in `validate_redirect_url`.

With these pieces in place, the frontend never touches secrets yet can fully control subscription sign-up and management flows. Keep the helper module as the single integration surface so future backend changes (new tiers, different return URLs, etc.) only require tweaks in one place.
