# Hard Paywall Frontend Guide

Use this guide for the first-party app flow, not the public API.

## Product split

There are now two monetization surfaces in the repo:

- app chat flow: `POST /prompt`, gated by active subscription
- public developer API: `/v1/*`, gated by prepaid credits and API keys

Do not mix them in the UI. A consumer paywall should only care about the subscription-gated app routes.

## Backend behavior

For unsubscribed users, `POST /prompt` can return `402` with:

- `code: "SUBSCRIPTION_REQUIRED"`
- `subscription_required: true`
- `ui_state`

Transient subscription lookup problems can return a retry-style error instead of granting access.

## Recommended flow

### 1. Gate app entry

On startup and on account changes, fetch subscription state for the user and decide whether to show:

- chat
- paywall
- pending activation
- retry state

### 2. Guard every prompt call

Even if the route is protected, still handle `402 SUBSCRIPTION_REQUIRED` from `POST /prompt`.

### 3. Centralize checkout

Use one canonical paywall entry point and one canonical checkout path. The backend routes you typically need are:

- `POST /stripe/create-checkout-session`
- `POST /stripe/create-portal-session`
- `GET /subscription-status`
- `GET /subscription-details`

### 4. Poll after checkout

After the user returns from checkout:

1. show an activation state
2. poll subscription status with short backoff
3. unlock chat only when the entitlement is active

## Mobile and Apple IAP

The entitlement model is now broader than older Stripe-only docs:

- Stripe remains the main web checkout path
- Apple IAP verification and notifications update the same effective entitlement state
- Expo/mobile subscription routing is documented in `docs/guides/EXPO_REACT_NATIVE_SUBSCRIPTIONS.md`

Your paywall UI should treat the entitlement as unified, even if acquisition came from different purchase rails.

## UI rules

- do not show a free-tier counter
- do not imply free chat access exists
- make upgrade and manage-billing entry points obvious
- translate `SUBSCRIPTION_REQUIRED` into product UI, not a raw toast
- keep the public API product separate from app subscription copy

## Suggested state machine

- `loading_entitlement`
- `subscription_required`
- `subscription_pending_activation`
- `subscribed`
- `subscription_error`

Only render full chat in `subscribed`.

## Edge cases

### Just-upgraded users

Expect a brief delay between checkout success and final entitlement visibility. Poll instead of assuming immediate success.

### Expired or canceled users

If backend state says inactive, block chat immediately. If the backend says active until period end, you can allow access while showing renewal messaging.

### Mobile helper endpoint

`GET /api/mobile/subscription-status` exists today, but the security review flags it as under-protected in current runtime code. Use it carefully and expect auth hardening to change this contract.

## Practical checklist

- gate chat routes before render
- guard `POST /prompt`
- centralize subscribe and manage-billing actions
- support both Stripe and Apple entitlement refresh paths
- test unsubscribed, subscribed, canceled, and just-upgraded flows

## Related docs

- `docs/STRIPE_BILLING_FRONTEND.md`
- `docs/guides/EXPO_REACT_NATIVE_SUBSCRIPTIONS.md`
- `docs/api/FRONTEND_API_GUIDE.md`
