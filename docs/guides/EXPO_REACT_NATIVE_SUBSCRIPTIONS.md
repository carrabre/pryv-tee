# Subscriptions in a mobile app

How an iOS app sells a plan with Apple in-app purchases and shows plans that were bought elsewhere. The server decides who has access; the app only asks it.

| `/subscription-status` says | The app shows |
| --- | --- |
| `has_subscription: false` | Apple's products, and "Restore purchases" |
| `has_subscription: true`, `provider: "stripe"` | Everything unlocked, and "Manage" opens Stripe's portal |
| `has_subscription: true`, `provider: "apple"` | Everything unlocked, "Manage" opens `https://apps.apple.com/account/subscriptions`, and "Restore purchases" |

Do not offer Stripe checkout for digital goods inside the iOS app, and do not offer a purchase while a plan is running: the server refuses the second one.

## Settings

**Server:** `APPLE_IAP_ENABLED=true` with the [settings that belong to it](../CONFIGURATION.md#plans-stripe-apple-and-api-credits), the App Store Connect key and [Apple's root certificates](../../apple-secrets/README.md). With one of them missing the server does not start.

**Products:** `pryv.basic` and `pryv.pro` are fixed in `plans.py`. Read the list from `appleIapContext.productIds`.

**Sandbox and TestFlight** purchases are refused with `409 APPLE_SANDBOX_TRANSACTION_ON_PRODUCTION_BACKEND`, unless the server has `APPLE_ALLOW_SANDBOX_VERIFY=1` and the request does not go to the production host name. A TestFlight purchase never replaces a real plan. Purchases of Xcode's local StoreKit testing cannot be verified at all.

## Calls

These functions use `call`, `Session` and `ApiError` from the [client guide](FRONTEND_ACCOUNT_GUIDE.md#helpers).

```ts
export type Plan = {
  has_subscription: boolean
  status: string | null
  tier: string
  ui_state: string
  provider: 'stripe' | 'apple' | null
  expires_at?: number | null
  cancel_at_period_end?: boolean
  appleIapContext?: { appAccountToken: string; productIds: string[] }
}

export async function readPlan(session: Session, userId: string, live = false): Promise<Plan> {
  const query = { userId, refresh: live ? 'live' : undefined }
  return (await call(session, 'GET', '/subscription-status', 'subscription_status', query)).json()
}

export type Verification = { plan: Plan; finish: true } | { error: ApiError; finish: boolean }

/** Hands a purchase or a restored purchase to the server. */
export async function verifyPurchase(session: Session, userId: string, signedTransaction: string): Promise<Verification> {
  try {
    const answer = await call(session, 'POST', '/apple-iap/verify', 'apple_iap_verify', { userId, signedTransaction })
    return { plan: await answer.json(), finish: true }
  } catch (error) {
    if (!(error instanceof ApiError)) throw error
    // Only a final answer ends the transaction. After anything else StoreKit has to deliver it again.
    return { error, finish: error.status === 400 || error.status === 409 }
  }
}

export async function openPortal(session: Session, userId: string, returnUrl: string): Promise<string> {
  const answer = await call(session, 'POST', '/stripe/create-portal-session', 'stripe_create_portal_session', { userId, returnUrl })
  return (await answer.json()).url
}
```

`signedTransaction` is the signed transaction (JWS) of StoreKit 2: three parts, joined by dots. `returnUrl` may use the scheme `pryvapp:`, `pryv:` or an allowed web origin.

## A purchase, step by step

1. Read the plan. Go on only if `has_subscription` is `false` and `appleIapContext` is there.
2. Load the products in `appleIapContext.productIds` from the store.
3. Start the purchase with `appAccountToken` from `appleIapContext`. It ties the purchase to this account, so the server can match renewals and messages from Apple.
4. Call `verifyPurchase()` with the signed transaction that StoreKit returns.
5. **Finish the transaction only if `finish` is `true`.** After a network error, `401`, `429` or `5xx` leave it open: StoreKit delivers it again at the next start, and the customer has paid.
6. Show the plan of the answer. Read it again when the app comes back to the foreground.

**Restore:** ask StoreKit for the current purchases, send each one through step 4, and read the plan at the end. **Listen** for transactions at every start of the app: renewals and purchases that were interrupted arrive there.

## Answers of `/apple-iap/verify`

| Status | Code | Meaning |
| --- | --- | --- |
| `200` | | The plan, in the form of `/subscription-status` |
| `400` | `APPLE_VERIFICATION_INVALID`, `APPLE_LOCAL_TESTING_UNSUPPORTED` | Not a valid purchase of this app |
| `409` | none, with `existing_provider: "stripe"` | A Stripe plan is running. Show its management |
| `409` | `APPLE_TRANSACTION_OWNED_BY_OTHER_USER` | The purchase belongs to another Pryv account |
| `409` | `APPLE_INACTIVE_ENTITLEMENT_NOT_SAVED` | Apple says that the subscription has ended |
| `409` | `APPLE_SANDBOX_TRANSACTION_ON_PRODUCTION_BACKEND` | A test purchase on the production server |
| `409` | none: "appAccountToken mismatch" | Bought for another account token. Read `appleIapContext` again |
| `503` | `APPLE_VERIFICATION_RETRYABLE`, `STORAGE_UNAVAILABLE` | Try again later. Do not finish the transaction |
| `503` | none: "Apple IAP not enabled" | Apple purchases are off on this server |

After every `409`, read the plan and show what it says.

## Ends and changes

Apple tells the server about renewals, refunds, revocations and ends (`/apple-iap/notifications`), and the server also asks Apple. [When a plan starts and ends](../PRYV_TEE_API.md#when-a-plan-starts-and-ends) has the exact rule. A customer who wants to change from Stripe to Apple, or the other way round, has to let the first plan end.
