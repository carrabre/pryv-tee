# Stripe billing

How a client sells and manages plans through this server. The browser never talks to Stripe's API and needs no Stripe key: the server creates the checkout page and the billing portal, and the client opens them.

## Routes

| Route | Who | What it does |
| --- | --- | --- |
| `GET /stripe/prices` | anyone | Configured price ids: `{"prices": {"basic": "price_...", "pro": "price_..."}}` |
| `GET /stripe/price-details` | anyone | The same with amount, currency and interval from Stripe |
| `POST /stripe/create-checkout-session` | wallet, `stripe_create_checkout_session` | Address of a checkout page for `tier` or `priceId` |
| `POST /stripe/create-portal-session` | wallet, `stripe_create_portal_session` | Address of the billing portal, to cancel or change the card |
| `GET /subscription-status` | wallet, `subscription_status` | Whether the account has access. Also for Apple plans |
| `POST /stripe/webhook` | Stripe | Renewals, cancellations and payments |

The [client guide](guides/FRONTEND_ACCOUNT_GUIDE.md) has the code for all of them, and the [API reference](PRYV_TEE_API.md#account-and-plan-wallet) the fields.

## Prices

```bash
curl -sS "$PRYV_API/stripe/price-details"
```

```json
{
  "prices": {
    "basic": {
      "id": "price_basic",
      "unit_amount": 500,
      "unit_amount_decimal": "5.00",
      "unit_amount_major": 5.0,
      "currency": "usd",
      "display_amount": "$5.00",
      "display_price": "$5.00/month",
      "recurring": {"interval": "month", "interval_count": 1},
      "nickname": null,
      "product": "prod_x",
      "plan_max_usd_spent": 6.0
    }
  }
}
```

`unit_amount` is in the currency's smallest unit. Show `display_price`. Each worker keeps the answer for five minutes, so a price changed in Stripe shows up after that.

## Buying

1. Read `/subscription-status`. If `has_subscription` is `true`, offer the management instead.
2. Create the checkout session and send the browser to its `url`.
3. After the payment Stripe sends the customer to `/success` of this server, which links back to the web app. With `successRedirect` and `cancelRedirect` you choose other pages, on an origin in `PRYV_ALLOWED_REDIRECT_ORIGINS`.
4. Read `/subscription-status` again, with `refresh=live`. Do not unlock anything because of an address like `?payment=success`: anyone can open it.

A second plan is refused with `409 ALREADY_SUBSCRIBED`. The portal that the server sets up offers cancelling and a new card, but no change between Basic and Pro. That is a setting in Stripe.

## Settings

`STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_PRICE_ID_BASIC`, `STRIPE_PRICE_ID_PRO`, `PLAN_MAX_USD_SPENT_BASIC`, `PLAN_MAX_USD_SPENT_PRO` and `PUBLIC_WEB_APP_URL`. [Configuration](CONFIGURATION.md#plans-stripe-apple-and-api-credits) says what each does. Restart the server after a change.

**The webhook** must send `checkout.session.completed`, `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.payment_succeeded` and `invoice.payment_failed` to `https://<DOMAIN_NAME>/stripe/webhook`, in the same mode (live or test) as the key. An event that could not be stored gets a 5xx, so failed deliveries in Stripe's dashboard after a storage problem are normal: Stripe sends them again. A strict enclave needs [a relay in between](NITRO_DEPLOYMENT.md), because Stripe's sender offers no hybrid key exchange.

## Without a Stripe key

With `STRIPE_PAYMENT_LINKS` and `STRIPE_PORTAL_LOGIN_URL` set and `STRIPE_SECRET_KEY` left out, the server holds nothing that could charge, refund or look up a customer. Clients use the same calls:

- `/stripe/create-checkout-session` returns the plan's Payment Link with the account as `client_reference_id`, and `sessionId: null`. Where Stripe sends the customer afterwards is a setting of the link, so `successRedirect` and `cancelRedirect` have no effect.
- `/stripe/create-portal-session` returns `STRIPE_PORTAL_LOGIN_URL`. Customers sign in there with the email of their purchase.
- Plans change only through the signed events `checkout.session.completed`, `checkout.session.async_payment_succeeded` and `customer.subscription.*`, in live mode. The newest event counts. A plan ends when Stripe says so, or when its paid period has been over for four days without an event.

Each link must sell the price of `STRIPE_PRICE_ID_BASIC` or `STRIPE_PRICE_ID_PRO`, one per plan. API credits cannot be bought this way. A purchase through a link that was opened without an account is not assigned to anybody: the log has `paid without an account`, and the customer has to be refunded.

## Local tests

With the [settings of the README](../README.md#run-the-server-itself) and a Stripe test key:

```bash
curl -sS http://127.0.0.1:5001/stripe/prices
curl -sS http://127.0.0.1:5001/stripe/price-details
stripe listen --forward-to http://127.0.0.1:5001/stripe/webhook
```

`stripe listen` prints the `STRIPE_WEBHOOK_SECRET` to use. If the first call works and the second does not, the key or the price ids are wrong.
