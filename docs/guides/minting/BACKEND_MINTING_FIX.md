# Backend Changes Required for Token Minting

> **Audience**: Backend developers  
> **Priority**: HIGH - Token minting is currently broken  
> **Last Updated**: December 2025

## 🔴 The Problem

Token minting (NFTs and PRYV tokens) is **not working** because:

1. The frontend sends only `userId` (a SHA256 hash of the wallet address)
2. The server passes this hash to `process_subscription_award(wallet_address=user_id, ...)`
3. Minting calls `Web3.to_checksum_address(wallet_address)` which **fails** because a 64-char hash is not a valid 40-char ETH address

### Proof of Failure

```python
>>> from web3 import Web3
>>> Web3.to_checksum_address("fc5054bfaf2836ba0d93acbd9fe90657cd5723d240e61bf4e7a79ca90b549aa3")
ValueError: Unknown format '...', attempted to normalize to '0xfc5054bfaf2836...'
```

The error is caught and logged as `⚠️ Minting failed (non-fatal)` but users receive no tokens.

---

## ✅ Required Changes

### Summary

| File | Change |
|------|--------|
| `app.py` | Accept `walletAddress` in checkout/verify endpoints, pass to minting |
| `pinata.py` | Store `wallet_address` in subscription record |
| `minting_service.py` | No changes needed (already expects valid ETH address) |

---

## 1. Stripe Checkout Session (`app.py`)

### Location: `/stripe/create-checkout-session` (around line 2019)

**Add `walletAddress` to the accepted fields and store it in Stripe metadata:**

```python
@app.post("/stripe/create-checkout-session")
def create_checkout_session():
    """Create a Stripe checkout session securely on the server"""
    from pinata import STRIPE_API_BASE, stripe_httpx

    json_data = request.get_json(silent=True) or {}
    
    # NEW: Accept walletAddress for minting
    wallet_address = json_data.get("walletAddress")
    
    dbg_stripe(
        f"🛒 Creating checkout session for user: {json_data.get('userId')}, "
        f"wallet: {wallet_address}, price: {json_data.get('priceId')}"
    )

    # ... existing validation ...

    # Create checkout session with Stripe
    session_data = {
        "payment_method_types[0]": "card",
        "line_items[0][price]": requested_price,
        "line_items[0][quantity]": "1",
        "mode": "subscription",
        "success_url": success_url,
        "cancel_url": cancel_url,
        "metadata[user_id]": json_data["userId"],
    }
    
    # NEW: Store wallet address in metadata if provided
    if wallet_address:
        # Validate it's a proper ETH address
        if not _is_valid_eth_address(wallet_address):
            return {"error": "Invalid walletAddress format"}, 400
        session_data["metadata[wallet_address]"] = wallet_address
    
    # ... rest of function ...
```

### Add validation helper (anywhere in `app.py`):

```python
def _is_valid_eth_address(address: str) -> bool:
    """Check if string is a valid Ethereum address format."""
    if not address:
        return False
    if not address.startswith('0x'):
        return False
    if len(address) != 42:
        return False
    try:
        int(address, 16)  # Check it's valid hex
        return True
    except ValueError:
        return False
```

---

## 2. Stripe Webhook Handler (`app.py`)

### Location: `checkout.session.completed` handler (around line 2518)

**Extract `wallet_address` from metadata and use it for minting:**

```python
if event_type == "checkout.session.completed":
    session = event["data"]["object"]
    user_id = session["metadata"].get("user_id") or session.get("client_reference_id")
    
    # NEW: Get wallet address for minting
    wallet_address = session["metadata"].get("wallet_address")

    if user_id and session["mode"] == "subscription":
        # ... existing subscription save logic ...
        
        # Trigger minting for new subscription
        if is_minting_configured():
            try:
                tier = get_tier_from_subscription(subscription_details)
                period_end_seconds = subscription_details.get('current_period_end', 0)
                period_end_ms = period_end_seconds * 1000 if period_end_seconds else 0

                # NEW: Use wallet_address for minting, not user_id
                if wallet_address:
                    result = process_subscription_award(
                        wallet_address=wallet_address,  # ← Changed from user_id
                        tier=tier,
                        period_end=period_end_ms,
                        subscription_id=subscription_id,
                    )
                    dbg_stripe("✅ Minting completed", result)
                else:
                    dbg_stripe("⚠️ No wallet_address in metadata, skipping minting")
            except Exception as e:
                # ... existing error handling ...
```

### Also update `invoice.paid` handler (around line 2840) similarly.

---

## 3. Mobile Subscribe Simple (`app.py`)

### Location: `/api/mobile/subscribe-simple` (around line 2221)

**Accept both `userId` and `walletAddress`:**

```python
@app.post("/api/mobile/subscribe-simple")
def mobile_subscribe_simple():
    """Mobile-friendly checkout session creation"""
    json_data = request.get_json(silent=True) or {}
    
    # Support both old flow (walletAddress only) and new flow (both)
    wallet_address = json_data.get("walletAddress")
    user_id = json_data.get("userId")
    tier = json_data.get("tier", "basic")
    
    dbg_stripe(f"🛒 Mobile checkout for wallet: {wallet_address}, userId: {user_id}, tier: {tier}")
    
    if not wallet_address:
        return {"error": "walletAddress is required."}, 400
    
    # Normalize wallet address
    wallet_address = wallet_address.lower()
    
    # If userId not provided, compute it (backward compatibility)
    if not user_id:
        user_id = salt_wallet_address(wallet_address)
    
    dbg_stripe(f"🔑 User ID: {user_id[:16]}..., Wallet: {wallet_address}")
    
    # Convert mobile format to server format
    server_request = {
        "userId": user_id,
        "walletAddress": wallet_address,  # ← NEW: Pass through for minting
        "tier": tier
    }
    
    # ... rest of function ...
```

---

## 4. Apple IAP Verify (`app.py`)

### Location: `/apple-iap/verify` (around line 1777)

**Accept `walletAddress` and use it for minting:**

```python
@app.post("/apple-iap/verify")
def verify_apple_iap():
    """Verify an Apple IAP transaction and store the subscription."""
    # ... existing imports and checks ...
    
    body = request.get_json(force=True) or {}
    user_id = body.get("userId")
    wallet_address = body.get("walletAddress")  # ← NEW
    signed_tx = body.get("signedTransaction")
    product_id = body.get("productId")
    environment = body.get("environment") or "Production"
    app_account_token = body.get("appAccountToken")
    
    dbg_apple(f"🍎 Verify request: user={user_id[:16] if user_id else None}..., "
              f"wallet={wallet_address}, product={product_id}")
    
    if not all([user_id, signed_tx, product_id]):
        dbg_apple("❌ Missing required fields")
        return {"error": "userId, signedTransaction, and productId are required"}, 400
    
    # NEW: Validate wallet address if provided
    if wallet_address and not _is_valid_eth_address(wallet_address):
        return {"error": "Invalid walletAddress format"}, 400
    
    try:
        # ... existing entitlement normalization ...
        
        # Save the subscription (include wallet_address in webhook_data)
        save_user_subscription(
            user_id=user_id,
            subscription_id=entitlement.subscription_id,
            status=entitlement.status,
            webhook_data={
                "current_period_start": entitlement.current_period_start_ms,
                "current_period_end": entitlement.current_period_end_ms,
                "environment": entitlement.environment,
                "recent_notification_type": "INITIAL_BUY",
                "last_signed_transaction": entitlement.raw_signed_transaction,
                "app_account_token": app_account_token,
                "wallet_address": wallet_address,  # ← NEW
            },
            provider="apple",
            original_transaction_id=entitlement.original_transaction_id,
            tier=entitlement.tier,
            plan_id=entitlement.product_id,
        )
        
        # Get the full subscription status
        status = check_user_has_active_subscription(user_id)
        
        # Trigger minting for new Apple subscription
        if entitlement.status == "active":
            try:
                tier = entitlement.tier
                period_end_ms = entitlement.current_period_end_ms
                
                # NEW: Use wallet_address for minting
                if wallet_address:
                    dbg_apple(f"🎁 Triggering minting: tier={tier}, wallet={wallet_address}")
                    result = process_subscription_award(
                        wallet_address=wallet_address,  # ← Changed from user_id
                        tier=tier,
                        period_end=period_end_ms,
                        subscription_id=entitlement.subscription_id,
                    )
                    dbg_apple(f"🎁 Minting result: {result}")
                else:
                    dbg_apple("⚠️ No wallet_address provided, skipping minting")
            except Exception as e:
                dbg_apple(f"⚠️ Minting failed (non-fatal): {e}")
        
        # ... rest of function ...
```

---

## 5. Apple IAP Notifications Webhook (`app.py`)

### Location: `/apple-iap/notifications` (around line 1868)

For renewal notifications, retrieve `wallet_address` from stored subscription data:

```python
# After resolving user_id, get wallet_address from subscription record
if user_id:
    user_subscription = get_user_subscription(user_id)
    wallet_address = (user_subscription or {}).get("wallet_address")
    
    # ... existing entitlement processing ...
    
    # Trigger minting for renewal notifications
    if is_renewal_notification(notification_type) and entitlement.status == "active":
        try:
            if wallet_address:
                dbg_apple(f"🎁 Triggering minting for {notification_type}")
                result = process_subscription_award(
                    wallet_address=wallet_address,  # ← Use stored wallet
                    tier=entitlement.tier,
                    period_end=entitlement.current_period_end_ms,
                    subscription_id=entitlement.subscription_id,
                )
                dbg_apple(f"🎁 Minting result: {result}")
            else:
                dbg_apple("⚠️ No wallet_address in subscription, skipping minting")
        except Exception as e:
            dbg_apple(f"⚠️ Minting failed (non-fatal): {e}")
```

---

## 6. Store Wallet Address in Subscription (`pinata.py`)

### Location: `save_user_subscription` function

The `wallet_address` should be stored in the subscription record so it can be retrieved for renewal minting:

```python
# In webhook_data processing section, store wallet_address:
if webhook_data:
    # ... existing field extraction ...
    
    # NEW: Store wallet_address for minting
    stored_wallet = webhook_data.get("wallet_address")
    if stored_wallet:
        subscription_record["wallet_address"] = stored_wallet
```

---

## Testing the Fix

### 1. Verify Stripe Metadata

After creating a checkout session, check that metadata includes both:
```json
{
  "metadata": {
    "user_id": "fc5054bfaf2836...",
    "wallet_address": "0x817312E75736..."
  }
}
```

### 2. Test Minting Manually

```bash
curl -X GET "http://localhost:8000/mint/simulate?to=0x817312E75736A5301e44BbD1A5d5377729890a18"
```

### 3. Check Award Status

```bash
curl "http://localhost:8000/mint/award-status/0x817312E75736A5301e44BbD1A5d5377729890a18"
```

### 4. Verify on Chain

Check the wallet has received NFT/tokens:
- Explorer: `https://explorer.appchain.xyz/address/{wallet_address}`

---

## Backward Compatibility

- If `walletAddress` is not provided, minting is skipped (logged as warning)
- Subscription access still works without minting
- Existing subscriptions without `wallet_address` stored won't receive tokens on renewal

---

## Files Changed Summary

| File | Lines | Changes |
|------|-------|---------|
| `app.py` | ~2019, ~2518, ~2221, ~1777, ~1868, ~2840 | Accept/extract/pass `walletAddress` |
| `pinata.py` | In `save_user_subscription` | Store `wallet_address` in record |

---

## Migration Note

For existing subscribers who don't have `wallet_address` stored:
1. They can re-verify their subscription (re-call `/apple-iap/verify` with wallet)
2. Or a backfill script can be run to associate wallets with subscriptions
3. Or they can manually claim via a future `/mint/claim` endpoint

