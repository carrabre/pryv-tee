# Deleting an account

`DELETE /account` deletes an account and its data for good. This page says what goes, what stays, and what a client has to tell the user.

## What is deleted

- all chats, encrypted and older plaintext ones, their versions and the chat history
- records of prompts, with any answer they still hold
- previews that wait for approval, and cached data
- API keys. They stop working at once
- account keys and the profile

Nobody can restore it.

## What stays

| What | Why | Reported in `remaining` |
| --- | --- | --- |
| **A subscription that is not over.** Deleting the account does **not** cancel it: Stripe or Apple keeps charging until the user cancels. Its record stays until then, so that the same wallet can still open the billing portal. It also keeps how much of the month's cap was used, so that a deletion does not start a new cap | The customer has to be able to end it | `subscription` |
| Prepaid API credit and its ledger, which lists each API call with time, model and price | The credit was paid for | `apiCreditMicrousd` |
| Apple's subscription messages, and error records of payment events that failed. Both hold the account id and the payment provider's ids | Billing | no |
| A marker with the account id and the time | A late payment message must not create the account again | no |

Signing in with the same wallet afterwards starts an empty account.

## The request

A signed request with action `account_delete`. `confirm` is optional; if it is sent, it must be `"DELETE"`. This uses `call`, `Session` and `ApiError` from the [client guide](FRONTEND_ACCOUNT_GUIDE.md#helpers):

```ts
export type DeletionResult = {
  success: boolean
  message: string
  deleted: {
    chats: number // stored versions, not conversations
    chatHistory: boolean
    subscription: boolean // the stored record, true if there was none
    user: boolean
    apiKeys: number
    promptJobs: number
  }
  remaining: {
    subscription?: {
      provider: 'stripe' | 'apple'
      status: string | null
      cancelAtPeriodEnd: boolean
      currentPeriodEnd: number | null
    }
    apiCreditMicrousd?: number | null // null: there may be credit, it could not be read
  }
}

/** Resolves when everything is deleted. Throws an ApiError with status 503 if some data is left. */
export async function deleteAccount(session: Session, userId: string): Promise<DeletionResult> {
  return (await call(session, 'DELETE', '/account', 'account_delete', { userId, confirm: 'DELETE' })).json()
}

/** What the user must know after a deletion, or null. */
export function billingNotice({ remaining }: DeletionResult): string | null {
  const plan = remaining.subscription
  if (!plan || plan.cancelAtPeriodEnd) return null
  return plan.provider === 'apple'
    ? 'Your Apple subscription is still active. Cancel it in the settings of your Apple account to stop the charges.'
    : 'Your subscription is still active. Cancel it in the billing portal to stop the charges.'
}
```

An answer looks like this:

```json
{
  "success": true,
  "message": "Your account data has been deleted. Your Stripe subscription was not cancelled and is billed until you cancel it.",
  "deleted": {"chats": 5, "chatHistory": true, "subscription": false, "user": true, "apiKeys": 1, "promptJobs": 12},
  "remaining": {
    "subscription": {"provider": "stripe", "status": "active", "cancelAtPeriodEnd": false, "currentPeriodEnd": 1799684814000}
  }
}
```

| Status | Meaning |
| --- | --- |
| `200` | Everything named above is deleted |
| `400` | `userId` is missing, or `confirm` is not `DELETE` |
| `401`, `403` | The request is not signed, or by another wallet. API keys cannot delete an account |
| `503` with `success: false` | Some data is left, `errors` says what. Keep the user signed in and offer to try again: a second call deletes the rest |

A prompt that still runs while its account is deleted ends with `409 DATA_DELETED`. It cannot bring data back. If the server stops in the middle of a deletion, new data of that account is refused in the same way for up to an hour, or until the deletion is repeated.

## In the app

1. **Before:** say that everything is deleted for good, and that a subscription goes on. If `/subscription-status` shows one, offer to cancel it first.
2. Ask for a clear confirmation.
3. **After `200`:** show `billingNotice()` and wait until the user has read it. Then forget the account id, keys, chats, plan and settings on the device, and sign out.
4. **After an error:** keep the session. Do not say that the account is deleted.
5. Do not send the account id or the wallet address to analytics.
