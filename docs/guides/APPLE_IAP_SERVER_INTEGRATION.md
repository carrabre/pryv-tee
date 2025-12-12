# Apple IAP Server Integration Plan

## Current State

Stripe drives all paid entitlements today. The Flask app exposes price discovery, checkout session creation, and subscription status endpoints that ultimately flow through Stripe webhooks and the Pinata-backed subscription store:

```python
@app.get("/stripe/prices")
def get_price_ids():
    """Get available subscription price IDs."""
    try:
        prices = get_available_price_ids()
        return {"prices": prices}, 200
    except Exception as e:
        return {"error": str(e)}, 400


@app.get("/subscription-status")
def get_user_subscription_status():
    """Check if user has active subscription."""
    user_id = request.args.get("userId")

    dbg_stripe(f"🔍 Subscription status check for: {user_id}")

    if not user_id:
        dbg_stripe("❌ No userId provided")
        return {"error": "userId is required."}, 400

    def log_status_line(uid: str, status_obj: dict):
        try:
            if not DEBUG:
                return
            line = f"{int(time.time()*1000)},{uid},{status_obj.get('has_subscription')},{status_obj.get('status')}\n"
            with open("subscription_status.log", "a") as f:
                f.write(line)
        except Exception as e:
            dbg_stripe(f"⚠️ Failed to write status log: {e}")

    try:
        status = check_user_has_active_subscription(user_id)
        dbg_stripe(f"✅ Status result: {status}")
        log_status_line(user_id, status)
        return status, 200
    except Exception as e:
        dbg_stripe(f"❌ Status check error: {str(e)}")
        return {"error": str(e)}, 400


@app.post("/stripe/create-checkout-session")
def create_checkout_session():
    """Create a Stripe checkout session securely on the server"""
    from pinata import STRIPE_API_BASE, stripe_httpx

    json_data = request.get_json(silent=True) or {}

    dbg_stripe(
        f"🛒 Creating checkout session for user: {json_data.get('userId')}, price: {json_data.get('priceId')}"
    )

    if "userId" not in json_data or not ("priceId" in json_data or "tier" in json_data):
        dbg_stripe(f"❌ Missing required fields: {json_data}")
        return {"error": "userId and (priceId or tier) are required."}, 400

    try:
        prices = get_available_price_ids()
        requested_tier = json_data.get("tier")
        requested_price = json_data.get("priceId")

        if not requested_price and requested_tier:
            resolved = prices.get(requested_tier)
            if not resolved:
                dbg_stripe(f"❌ Unknown tier or missing price for tier: {requested_tier}")
                return {"error": "Unknown tier", "valid_tiers": list(prices.keys())}, 400
            requested_price = resolved
            dbg_stripe(f"↪️ Resolved tier '{requested_tier}' to price: {requested_price}")

        if requested_price not in prices.values():
            dbg_stripe(
                f"❌ Invalid priceId received: {requested_price}; valid: {prices}"
            )
            return {
                "error": "Invalid priceId",
                "received": requested_price,
                "valid_price_ids": prices,
            }, 400

        custom_success_url = json_data.get("successRedirect")
        custom_cancel_url = json_data.get("cancelRedirect")

        if custom_success_url and not validate_redirect_url(custom_success_url):
            dbg_stripe(f"❌ Invalid success redirect URL: {custom_success_url}")
            return {"error": "Invalid successRedirect URL"}, 400

        if custom_cancel_url and not validate_redirect_url(custom_cancel_url):
            dbg_stripe(f"❌ Invalid cancel redirect URL: {custom_cancel_url}")
            return {"error": "Invalid cancelRedirect URL"}, 400

        success_url = custom_success_url or f"{request.host_url}success?session_id={{CHECKOUT_SESSION_ID}}"
        cancel_url = custom_cancel_url or "https://pryv.xyz/chat?payment=cancelled"

        session_data = {
            "payment_method_types[0]": "card",
            "line_items[0][price]": requested_price,
            "line_items[0][quantity]": "1",
            "mode": "subscription",
            "success_url": success_url,
            "cancel_url": cancel_url,
            "metadata[user_id]": json_data["userId"],
        }

        dbg_stripe(f"📤 Sending request to Stripe (success: {success_url[:50]}...)")

        response = stripe_httpx.post(
            f"{STRIPE_API_BASE}/checkout/sessions", data=session_data
        )

        dbg_stripe(f"📥 Stripe response: {response.status_code}")

        if response.status_code == 200:
            session = response.json()
            dbg_stripe(f"✅ Session created: {session.get('id')}")
            return {"sessionId": session["id"], "url": session["url"]}, 200
        else:
            dbg_stripe(f"❌ Stripe error: {response.status_code} - {response.text}")
            return {
                "error": "Failed to create checkout session",
                "details": response.text,
            }, 400

    except Exception as e:
        dbg_stripe(f"❌ Exception: {str(e)}")
        return {"error": str(e)}, 400
```

When Stripe confirms a checkout, the webhook fan-out stores the subscription record via `save_user_subscription` and optionally mints blockchain rewards:

```python
if event_type == "checkout.session.completed":
    session = event["data"]["object"]
    user_id = session["metadata"].get("user_id") or session.get("client_reference_id")

    if user_id and session["mode"] == "subscription":
        dbg_stripe(
            "💳 Processing completed checkout for subscription",
            {"user_id": user_id, "session_id": session["id"]},
        )

        subscription_id = session.get("subscription")
        if subscription_id:
            try:
                subscription_details = get_subscription_from_stripe(subscription_id)

                metadata = (subscription_details or {}).get("metadata") or {}
                if not metadata.get("user_id") and user_id:
                    try:
                        from pinata import STRIPE_API_BASE, stripe_httpx

                        stripe_httpx.post(
                            f"{STRIPE_API_BASE}/subscriptions/{subscription_id}",
                            data={"metadata[user_id]": user_id, "expand[]": "metadata"},
                        )
                    except Exception as _:
                        pass

                save_user_subscription(
                    user_id=user_id,
                    subscription_id=subscription_id,
                    status=subscription_details["status"],
                    webhook_data=subscription_details,
                )
                dbg_stripe(
                    "✅ Subscription immediately saved to IPFS",
                    {
                        "user_id": user_id,
                        "subscription_id": subscription_id,
                    },
                )

                if is_minting_configured():
                    try:
                        tier = get_tier_from_subscription(subscription_details)
                        period_end_seconds = subscription_details.get("current_period_end", 0)
                        period_end_ms = period_end_seconds * 1000 if period_end_seconds else 0

                        result = process_subscription_award(
                            wallet_address=user_id,
                            tier=tier,
                            period_end=period_end_ms,
                            subscription_id=subscription_id,
                        )
                        dbg_stripe("✅ Minting completed", result)
                    except Exception as e:
                        elog_on_pinata(
                            request.path,
                            {
                                "minting_error": str(e),
                                "user_id": user_id,
                                "subscription_id": subscription_id,
                            },
                        )
                        dbg_stripe("⚠️ Minting failed", str(e))
                else:
                    try:
                        from minting_config import get_tier_nft_config, get_pryv_config

                        nft_cfg = get_tier_nft_config()
                        pryv_cfg = get_pryv_config()
                        cfg_snapshot = {
                            "minting_enabled_env": os.environ.get("MINTING_ENABLED", "true"),
                            "has_basic_nft": bool((nft_cfg.get("basic") or {}).get("address")),
                            "has_pro_nft": bool((nft_cfg.get("pro") or {}).get("address")),
                            "pryv_token_configured": bool(pryv_cfg.get("token_address")),
                        }
                    except Exception as config_error:
                        cfg_snapshot = {"error": str(config_error)}

                    dbg_stripe(
                        "ℹ️ Minting skipped: configuration incomplete or disabled",
                        {
                            "user_id": user_id,
                            "subscription_id": subscription_id,
                            "context": "checkout.session.completed",
                            "config": cfg_snapshot,
                        },
                    )
            except Exception as e:
                elog_on_pinata(
                    request.path,
                    {"error": str(e), "event_type": event_type},
                )
                dbg_stripe(
                    "⚠️ Failed to fetch subscription details, will save when subscription.created fires",
                    str(e),
                )
        else:
            elog_on_pinata(
                request.path,
                {
                    "error": "missing subscription_id",
                    "user_id": user_id,
                    "event_type": event_type,
                },
            )
    else:
        elog_on_pinata(
            request.path,
            {
                "error": "missing user_id or sessionmode",
                "user_id": user_id,
                'session["mode"]': session.get("mode"),
                "event_type": event_type,
            },
        )
```

Subscription eligibility checks and plan metadata for every user ultimately come from the Pinata/IPFS record written by `save_user_subscription`, which today expects Stripe identifiers:

```python
def check_user_has_active_subscription(user_id: str):
    """Check if user has an active subscription."""

    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        dbg_stripe("❌ Invalid user_id validation failed")
        raise ValueError("Invalid user_id")

    user_subscription = get_user_subscription(user_id)
    dbg_stripe(f"📋 get_user_subscription returned: {user_subscription}")

    if not user_subscription:
        dbg_stripe("📭 No subscription found, returning false")
        return {"has_subscription": False, "status": None, "tier": "free", "ui_state": "free"}

    try:
        need_periods = not user_subscription.get("current_period_end") or not user_subscription.get("current_period_start")
        subscription_id = user_subscription.get("subscription_id")
        if need_periods and subscription_id and STRIPE_SECRET_KEY:
            fresh = get_subscription_from_stripe(subscription_id)
            save_user_subscription(
                user_id=user_id,
                subscription_id=subscription_id,
                status=fresh.get("status"),
                webhook_data=fresh,
            )
            user_subscription = get_user_subscription(user_id) or user_subscription
    except Exception as e:
        dbg_stripe(f"⚠️ Backfill of period fields failed: {e}")

    status = user_subscription.get("status")
    is_active = status in ["active", "trialing"]

    plan_id = user_subscription.get("plan_id")
    plan = get_plan_by_id(plan_id) if plan_id else None
    tier = (plan or {}).get("tier") or user_subscription.get("tier")

    cancel_at_period_end = bool(user_subscription.get("cancel_at_period_end"))
    current_period_end = user_subscription.get("current_period_end")
    cancel_at_val = user_subscription.get("cancel_at")

    expires_at = None
    if cancel_at_period_end and cancel_at_val:
        expires_at = cancel_at_val
    elif current_period_end:
        expires_at = current_period_end

    plan_change = user_subscription.get("plan_change")
    plan_changed_at = user_subscription.get("plan_changed_at")

    if not is_active:
        ui_state = "free"
    else:
        if cancel_at_period_end:
            ui_state = "cancelled_ending_soon"
        elif plan_change == "upgrade":
            ui_state = "upgraded"
        elif plan_change == "downgrade":
            ui_state = "downgraded"
        elif tier == "pro":
            ui_state = "subscribed_pro"
        elif tier == "basic":
            ui_state = "subscribed_basic"
        else:
            ui_state = "subscribed"

    result = {
        "has_subscription": is_active,
        "status": status,
        "subscription_id": user_subscription.get("subscription_id"),
        "expires_at": expires_at,
        "plan_id": plan_id,
        "tier": tier,
        "cancel_at_period_end": cancel_at_period_end,
        "cancel_at": cancel_at_val,
        "has_pending_update": bool(user_subscription.get("pending_update")),
        "ui_state": ui_state,
        "previous_plan_id": user_subscription.get("previous_plan_id"),
        "previous_tier": user_subscription.get("previous_tier"),
        "plan_change": plan_change,
        "plan_changed_at": plan_changed_at,
        "current_period_end": current_period_end,
        "current_period_start": user_subscription.get("current_period_start"),
    }

    dbg_stripe(f"✅ Final subscription check result: {result}")
    return result
```

## Goals

1. Accept App Store in-app purchases (IAP) for iOS clients without relying on Stripe.
2. Keep the server (`app.py`) the source of truth for entitlements to avoid client-side trust.
3. Reuse as much of the existing subscription infrastructure (Pinata storage, `check_user_has_active_subscription`, minting) as possible by adding an Apple “provider” path.
4. Support real-time and eventual-consistency updates via App Store Server API and App Store Server Notifications (ASSN v2).

## Proposed Architecture

### 1. App Store Server Client

Create a new helper module (e.g., `apple_iap.py`) that encapsulates:

- JWS verification utilities using Apple’s public keys.
- Signed JWT generation for the App Store Server API (issuer ID, key ID, private key).
- Convenience wrappers for:
  - `GET /inApps/v1/history/{originalTransactionId}`
  - `GET /inApps/v1/subscriptions/{transactionId}`
  - `POST /inApps/v1/transactions/consumption`

The module should expose idempotent methods like `fetch_latest_apple_entitlement(original_transaction_id)` returning normalized fields (`status`, `expires_at_ms`, `tier`, `is_in_billing_retry`, etc.) matching the shape already persisted for Stripe.

### 2. Data Model & Persistence Updates

Extend `save_user_subscription` so it can store both Stripe and Apple records side-by-side:

- Add `provider` (`"stripe"` | `"apple"`) and `original_transaction_id` fields.
- Allow non-`sub_` identifiers when `provider == "apple"`.
- Store the latest signed transaction (`signed_transaction_info`) for auditing.
- Track Apple-specific state such as `recent_notification_type`, `environment`, and `renewal_status`.

In Pinata, keep the single current subscription file per user but include:

```json
{
  "provider": "apple",
  "subscription_id": "1000000001234567",     // transactionId
  "original_transaction_id": "1000000001234500",
  "status": "active",
  "current_period_start": 1735699200000,
  "current_period_end": 1738291200000,
  "tier": "pro",
  "apple": {
    "environment": "Production",
    "recent_notification_type": "DID_RENEW",
    "last_receipt": "<base64>"
  }
}
```

Backward compatibility:

- Keep existing keys (`plan_id`, `tier`, `ui_state`) so `check_user_has_active_subscription` continues to work.
- When `provider` is missing, treat it as `"stripe"`.

### 3. API Surface Changes

1. **Device verification endpoint** – `POST /apple-iap/verify`:
   - Accepts the signed transaction (from `transaction.jwt` returned by StoreKit 2) plus the client’s hashed `userId`.
   - Validates the JWS by calling the App Store Server API to confirm subscription status.
   - Persists the normalized record via the enhanced `save_user_subscription`.
   - Returns unified entitlement payload (matches `/subscription-status` response) so the app can unlock features immediately.

2. **Status endpoint reuse** – update `GET /subscription-status` and `/api/mobile/subscription-status` to surface Apple entitlements transparently by:
   - Checking whether the stored record is from Apple.
   - Backfilling expired/missing fields by calling the App Store Server API instead of Stripe.

3. **Admin/backfill routes** – optional internal endpoints:
   - `POST /internal/apple-iap/refresh` to re-fetch a subscription by `original_transaction_id`.
   - `GET /internal/apple-iap/debug/{userId}` for support tooling.

### 4. App Store Server Notifications (ASSN v2)

Add a new webhook endpoint, e.g. `POST /apple-iap/notifications`, that:

- Validates the `signedPayload` with Apple’s root certificate chain.
- Enforces the shared secret / authentication token configured in App Store Connect.
- Parses `notificationType` (`DID_RENEW`, `EXPIRED`, `GRACE_PERIOD_EXPIRED`, etc.).
- Resolves the internal `user_id` by hashing the wallet address stored in `app_account_token` or by looking up `originalTransactionId` in Pinata.
- Calls `save_user_subscription` / `remove_user_subscription` with the normalized Apple data.
- Triggers `process_subscription_award` when a new paid period begins, mirroring the Stripe behavior.

### 5. Subscription Status Resolver

Refactor `check_user_has_active_subscription` so that:

- If `provider == "apple"` and the stored `current_period_end` is within a stale window (e.g., >6 hours old), call `apple_iap.fetch_latest_apple_entitlement` to refresh before returning.
- `is_active` is derived from Apple’s `status` (`SUBSCRIBED`, `IN_GRACE_PERIOD`, `IN_BILLING_RETRY`, `EXPIRED`).
- `ui_state` maps Apple states to existing UI semantics (`cancelled_ending_soon`, `subscribed_pro`, etc.).

### 6. Minting & Rewards

Trigger minting the same way the Stripe path does by reusing `process_subscription_award`. When `provider == "apple"`:

- Use the hashed wallet/user ID (the mobile app continues sending `walletAddress` that gets salted server-side).
- Invoke minting whenever Apple reports `DID_RENEW` or `SUBSCRIBED`.
- Persist Apple metadata needed later by `minting_service` (tier, period boundaries) so replays are possible.

### 7. Configuration & Secrets

Add new environment variables:

- `APPLE_IAP_KEY_ID`
- `APPLE_IAP_ISSUER_ID`
- `APPLE_IAP_PRIVATE_KEY` (store in KMS/Secret Manager, not .env)
- `APPLE_APP_BUNDLE_ID`
- `APPLE_APP_APPLE_ID`
- `APPLE_IAP_NOTIFICATION_SECRET`

Ensure `Dockerfile`, `app.py`, and deployment manifests load these values just like the Stripe secrets today.

### 8. Observability & Alerting

- Mirror Stripe logging with `dbg_stripe`/`elog_on_pinata` equivalents (`dbg_iap`, etc.).
- Export metrics: notification counts by `notificationType`, verification duration, failure reasons.
- Write ASSN payloads to Pinata (encrypted) for forensic review when verification fails.

## Build Plan

1. **Foundations**
   - Implement `apple_iap.py` client helpers with unit tests against Apple’s sandbox mock data.
   - Introduce feature flag `APPLE_IAP_ENABLED` to gate new code paths.

2. **Persistence upgrades**
   - Relax `save_user_subscription` validation (allow Apple IDs, add provider/original_transaction_id fields).
   - Migrate existing entries by backfilling `provider: "stripe"` via a one-time script.

3. **API endpoints**
   - Add `POST /apple-iap/verify` and update status endpoints to route through Apple when needed.
   - Document request/response format in `docs/api/FRONTEND_API_GUIDE.md`.

4. **Notification ingestion**
   - Build `/apple-iap/notifications`, verify signature chain, and wire normalization to `save_user_subscription`.
   - Handle all major `notificationType` + `subtype` combinations with unit tests.

5. **Minting integration**
   - Reuse `process_subscription_award` by adding an enum for provider and ensuring wallet IDs align.
   - Backfill NFTs for Apple users by iterating stored entitlements.

6. **Rollout**
   - Start in Apple sandbox with a dedicated environment, enable verbose logging.
   - After confidence, enable `APPLE_IAP_ENABLED` in production, then turn on ASSN.

## Testing Strategy

- Unit tests for `apple_iap.py` verifying JWT signing, JWS verification, and payload normalization.
- Integration tests hitting the sandbox App Store Server API with mock signed transactions.
- Contract tests ensuring `check_user_has_active_subscription` returns identical schema for Stripe and Apple paths.
- End-to-end mobile flow in TestFlight: purchase → server verify → `/subscription-status` reflects Apple data → minting runs.

## Deliverables

1. `apple_iap.py` module + tests.
2. Updated `app.py` endpoints and new ASSN handler.
3. Pinata subscription schema changes (migration script).
4. Documentation updates for mobile and backend teams (this doc + frontend guide changes).
5. Monitoring dashboards / alerts for Apple verification failures.

Following this plan keeps the existing entitlement plumbing intact while adding Apple IAP as a first-class provider with parity to the current Stripe experience.


