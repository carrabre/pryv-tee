# Frontend Changes Required for Token Minting

> **Audience**: Frontend/Mobile developers  
> **Priority**: HIGH - Token minting is currently broken  
> **Last Updated**: December 2025

## 🔴 The Problem

Token minting (NFTs and PRYV tokens) is **not working** for any subscribers because the server only receives the **hashed user ID**, not the **raw wallet address** needed for blockchain transactions.

### Current Broken Flow

```
Frontend has wallet: 0x817312E75736A5301e44BbD1A5d5377729890a18

Frontend sends:     userId = "fc5054bfaf2836ba0d93..." (hashed)
                    ❌ walletAddress is NOT sent

Server tries:       mint_to("fc5054bfaf2836ba0d93...")  
                    💥 FAILS - hash is not a valid ETH address
```

## ✅ The Fix

Send **both** the hashed `userId` AND the raw `walletAddress` to all subscription endpoints.

---

## Web Frontend Changes

### 1. Stripe Checkout Session

**File**: Your Stripe checkout integration (e.g., `stripeBilling.ts`)

**Before** (broken):
```typescript
const response = await fetch('/stripe/create-checkout-session', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    userId: hashedUserId,  // Only sending hash
    tier: 'pro'
  })
});
```

**After** (fixed):
```typescript
const response = await fetch('/stripe/create-checkout-session', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    userId: hashedUserId,           // Hash for account lookup
    walletAddress: rawWalletAddress, // Raw address for minting ← NEW
    tier: 'pro'
  })
});
```

### 2. Full Example with Wallet Connection

```typescript
// Example: User subscribes after connecting wallet

async function handleSubscribe(tier: 'basic' | 'pro') {
  // 1. Get raw wallet address from connected wallet
  const rawWalletAddress = account.address; // e.g., "0x817312E75736A5301e44BbD1A5d5377729890a18"
  
  // 2. Get or use the hashed userId (already stored from /user-hash call)
  const hashedUserId = userStore.userId; // e.g., "fc5054bfaf2836ba0d93..."
  
  // 3. Send BOTH to the checkout endpoint
  const response = await fetch('/stripe/create-checkout-session', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      userId: hashedUserId,
      walletAddress: rawWalletAddress,  // ← This is the new required field
      tier: tier
    })
  });
  
  const { sessionId, url } = await response.json();
  // Redirect to Stripe...
}
```

---

## iOS/Mobile Changes

### 1. Apple IAP Verification

**Before** (broken):
```swift
let body: [String: Any] = [
    "userId": hashedUserId,
    "signedTransaction": transaction.jwsRepresentation,
    "productId": product.id,
    "environment": environment
]
```

**After** (fixed):
```swift
let body: [String: Any] = [
    "userId": hashedUserId,
    "walletAddress": rawWalletAddress,  // ← NEW: Raw ETH address
    "signedTransaction": transaction.jwsRepresentation,
    "productId": product.id,
    "environment": environment,
    "appAccountToken": appAccountToken  // Optional
]
```

### 2. Mobile Stripe Checkout

**Before** (broken):
```swift
let body: [String: Any] = [
    "walletAddress": rawWalletAddress,  // This was being hashed server-side
    "tier": "pro"
]
// POST to /api/mobile/subscribe-simple
```

**After** (fixed):
```swift
let body: [String: Any] = [
    "userId": hashedUserId,              // ← NEW: Pre-hashed user ID
    "walletAddress": rawWalletAddress,   // Raw address for minting
    "tier": "pro"
]
// POST to /api/mobile/subscribe-simple
```

### 3. Getting Both Values in iOS

```swift
class WalletManager {
    // Raw wallet address from WalletConnect/MetaMask/embedded wallet
    var rawWalletAddress: String  // "0x817312E75736A5301e44BbD1A5d5377729890a18"
    
    // Hashed user ID (get from /user-hash endpoint or compute locally)
    var hashedUserId: String      // "fc5054bfaf2836ba0d93acbd9fe90657cd5723d240e61bf4e7a79ca90b549aa3"
    
    // If computing locally (must match server's salt!)
    func computeHashedUserId() -> String {
        let salt = "pryv-user-hash-salt-08ma2480mac28"
        let input = salt + rawWalletAddress.lowercased()
        return SHA256.hash(data: input.data(using: .utf8)!)
            .map { String(format: "%02x", $0) }
            .joined()
    }
}
```

---

## API Endpoint Summary

### Stripe Web Checkout
```
POST /stripe/create-checkout-session

{
  "userId": "fc5054bfaf2836...",           // Required: hashed user ID
  "walletAddress": "0x817312E75736...",    // NEW Required: raw ETH address
  "tier": "pro",                           // Required: "basic" or "pro"
  "priceId": "price_xxx",                  // Optional: specific Stripe price
  "successRedirect": "...",                // Optional: custom redirect
  "cancelRedirect": "..."                  // Optional: custom redirect
}
```

### Mobile Stripe Checkout
```
POST /api/mobile/subscribe-simple

{
  "userId": "fc5054bfaf2836...",           // NEW Required: hashed user ID
  "walletAddress": "0x817312E75736...",    // Required: raw ETH address
  "tier": "pro"                            // Required: "basic" or "pro"
}
```

### Apple IAP Verification
```
POST /apple-iap/verify

{
  "userId": "fc5054bfaf2836...",           // Required: hashed user ID
  "walletAddress": "0x817312E75736...",    // NEW Required: raw ETH address
  "signedTransaction": "eyJ0eXAi...",      // Required: StoreKit JWS
  "productId": "pryv.pro",                 // Required: Apple product ID
  "environment": "Production",             // Optional: "Sandbox" or "Production"
  "appAccountToken": "uuid..."             // Optional: for webhook resolution
}
```

---

## Validation Requirements

The `walletAddress` field must be:
- A valid Ethereum address
- 42 characters: `0x` + 40 hexadecimal characters
- Example: `0x817312E75736A5301e44BbD1A5d5377729890a18`

The server will reject requests where:
- `walletAddress` is missing (for minting-enabled endpoints)
- `walletAddress` is not a valid ETH address format

---

## Testing Checklist

- [ ] Web Stripe checkout sends both `userId` and `walletAddress`
- [ ] Mobile Stripe checkout sends both `userId` and `walletAddress`
- [ ] Apple IAP verify sends both `userId` and `walletAddress`
- [ ] `walletAddress` is the raw `0x...` format (not hashed)
- [ ] After subscribing, check `/mint/award-status/{walletAddress}` for awards
- [ ] Verify NFT balance on chain: https://explorer.appchain.xyz/address/{walletAddress}

---

## Questions?

If you're unsure whether you have the raw wallet address available:
1. It's the address the user signed with during authentication
2. It's what you'd send to `GET /user-hash?walletAddress=...`
3. It starts with `0x` and is 42 characters

The hashed userId is what `/user-hash` returns and what you use for `/chat`, `/prompt`, etc.

