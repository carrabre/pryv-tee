# Hard Paywall Frontend Guide

This guide explains how to enforce a strict paid-only experience in the frontend when the backend blocks `POST /prompt` for users without an active subscription.

## Goal

- No free tier UX.
- No unauthenticated or unsubscribed access to chat UI/actions.
- Clear path to checkout and back to app.

## Backend Behavior You Should Rely On

The backend now enforces a hard paywall on `POST /prompt`:

- If user is not actively subscribed, it returns `402` with:
  - `code: "SUBSCRIPTION_REQUIRED"`
  - `subscription_required: true`
  - `ui_state` (usually `"free"`)
- If subscription verification fails transiently, it can return `503` with:
  - `code: "SUBSCRIPTION_CHECK_FAILED"`

Keep `/v1/chat/completions` (API key flow) separate; that path remains credit-based and should not drive consumer app paywall UI.

## Frontend Integration Pattern

Use a centralized entitlement check and a centralized prompt-call wrapper.

### 1) Gate app entry with subscription status

On app load (and when user identity changes), call:

- `GET /subscription-status?userId=<id>`

If `has_subscription !== true`, redirect to your subscribe/paywall screen immediately.

```typescript
type SubscriptionStatus = {
  has_subscription: boolean
  ui_state?: string
  tier?: 'free' | 'basic' | 'pro' | string
}

export async function requireSubscriptionOrRedirect(
  userId: string,
  redirectToCheckout: () => void
) {
  const res = await fetch(`/subscription-status?userId=${encodeURIComponent(userId)}`)
  if (!res.ok) throw new Error(`subscription-status failed: ${res.status}`)
  const status = (await res.json()) as SubscriptionStatus

  if (!status.has_subscription) {
    redirectToCheckout()
    return false
  }
  return true
}
```

### 2) Guard every prompt call

Even with route guards, always handle paywall responses from `/prompt` defensively.

```typescript
type PromptErrorPayload = {
  error?: string
  code?: string
  subscription_required?: boolean
  ui_state?: string
}

export async function callPromptWithPaywallGuard(
  payload: unknown,
  onSubscriptionRequired: () => void
) {
  const res = await fetch('/prompt', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })

  if (res.status === 402) {
    const body = (await res.json()) as PromptErrorPayload
    if (body.code === 'SUBSCRIPTION_REQUIRED' || body.subscription_required) {
      onSubscriptionRequired()
      return null
    }
  }

  if (!res.ok) {
    const text = await res.text()
    throw new Error(`prompt failed: ${res.status} ${text}`)
  }

  return res
}
```

### 3) Use one canonical paywall route

Create a single route/screen, for example:

- `/subscribe`

Responsibilities:

- Explain paid-only policy.
- Show plans (`basic`, `pro`) and CTA buttons.
- Start Stripe checkout via `POST /stripe/create-checkout-session`.

### 4) Post-checkout refresh pattern

After redirect back from Stripe success URL:

1. Show a temporary "activating subscription" state.
2. Poll `/subscription-status` with backoff (2s, 4s, 8s, 16s, ... max attempts).
3. Navigate user to chat only after `has_subscription === true`.

This avoids race conditions while webhook updates are still being processed.

## Recommended App State Model

Track entitlement state explicitly:

- `loading_subscription`
- `subscribed`
- `subscription_required`
- `subscription_pending_activation`

Render chat only in `subscribed`.

## UX Rules for Hard Paywall

- Do not render "free usage left" copy.
- Do not show trial/free onboarding paths.
- Replace generic errors with upgrade CTA when code is `SUBSCRIPTION_REQUIRED`.
- Keep "Manage Billing" visible for subscribed users via portal session flow.

## Edge Cases

- Existing free-tier users: should be treated as blocked and routed to checkout.
- Cancelled subscriptions:
  - If backend reports not active, block chat immediately.
  - If backend reports active-until-period-end, let chat work until expiration and show renewal messaging.
- Transient `503 SUBSCRIPTION_CHECK_FAILED`:
  - Show retry UI and avoid granting access optimistically.

## Implementation Checklist

- Add route guard before chat routes/pages.
- Add `/prompt` response guard for `402 SUBSCRIPTION_REQUIRED`.
- Add centralized redirect to `/subscribe`.
- Remove all free-tier/trial UI text and branches.
- Add post-checkout subscription polling.
- Test with:
  - unsubscribed account,
  - subscribed account,
  - recently-upgraded account (webhook delay).

## Related Docs

- `docs/STRIPE_BILLING_FRONTEND.md`
- `docs/api/FRONTEND_API_GUIDE.md`
