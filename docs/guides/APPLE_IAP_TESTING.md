# Apple IAP Testing Guide

## Testing Environments

You can test Apple IAP in **three different environments** before going to production:

### 1. Xcode Local Sandbox (Easiest for Development)

**What it is:** Testing directly in Xcode with StoreKit Configuration files.

**How to use:**
- Create a StoreKit Configuration file in Xcode
- Run the app from Xcode (not TestFlight)
- Transactions are signed with `Apple_Xcode_Key` (local key)

**Server Configuration:**
```bash
# Enable unsafe decode for Xcode sandbox (required)
APPLE_ALLOW_SANDBOX_UNSAFE=true
APPLE_IAP_ENABLED=true
```

**Client Request:**
```json
{
  "userId": "...",
  "signedTransaction": "...",
  "productId": "pryv.pro",
  "environment": "Sandbox"  // Important: set to Sandbox
}
```

**Limitations:**
- Transactions cannot be verified server-side (uses unsafe decode)
- Not suitable for testing webhooks/notifications
- Best for initial development and UI testing

---

### 2. Apple Sandbox Environment (Recommended for Testing)

**What it is:** Apple's official sandbox environment using real Apple infrastructure.

**How to use:**
- Use TestFlight or a sandbox Apple ID
- Create test products in App Store Connect
- Transactions are real but don't charge money

**Server Configuration:**
```bash
# Standard sandbox configuration
APPLE_IAP_ENABLED=true
APPLE_IAP_KEY_ID=your_key_id
APPLE_IAP_ISSUER_ID=your_issuer_id
APPLE_IAP_PRIVATE_KEY=your_private_key
APPLE_APP_BUNDLE_ID=your.bundle.id

# Optional: Allow unsafe fallback for edge cases
APPLE_IAP_ALLOW_UNSAFE_SANDBOX=true  # Only if needed
```

**Client Request:**
```json
{
  "userId": "...",
  "signedTransaction": "...",
  "productId": "pryv.pro",
  "environment": "Sandbox"  // Must be "Sandbox"
}
```

**Benefits:**
- ✅ Full server-side verification
- ✅ Can test webhooks/notifications
- ✅ Realistic testing environment
- ✅ No real charges

**Setup Steps:**
1. Create sandbox test user in App Store Connect
2. Configure products in App Store Connect
3. Use sandbox credentials in server environment
4. Test with TestFlight or sandbox Apple ID

---

### 3. Production Environment

**What it is:** Real production environment with actual purchases.

**When to use:**
- After thorough testing in sandbox
- With real users
- For final validation

**Server Configuration:**
```bash
APPLE_IAP_ENABLED=true
APPLE_IAP_KEY_ID=your_production_key_id
APPLE_IAP_ISSUER_ID=your_production_issuer_id
APPLE_IAP_PRIVATE_KEY=your_production_private_key
APPLE_APP_BUNDLE_ID=your.bundle.id
APPLE_IAP_NOTIFICATION_SECRET=your_notification_secret
```

**Client Request:**
```json
{
  "userId": "...",
  "signedTransaction": "...",
  "productId": "pryv.pro",
  "environment": "Production"  // or omit (defaults to Production)
}
```

---

## Testing Checklist

### For Sandbox Testing:

- [ ] Set `environment: "Sandbox"` in client requests
- [ ] Configure sandbox credentials on server
- [ ] Use sandbox test user account
- [ ] Verify transactions are stored correctly
- [ ] Test subscription status endpoint
- [ ] Test restore purchases flow
- [ ] Test webhook notifications (if configured)

### For Xcode Local Testing:

- [ ] Set `APPLE_ALLOW_SANDBOX_UNSAFE=true` on server
- [ ] Set `environment: "Sandbox"` in client requests
- [ ] Create StoreKit Configuration file
- [ ] Test purchase flow
- [ ] Verify subscription status updates

---

## Common Issues

### Issue: "JWS header missing 'kid' field"

**Possible causes:**
1. Using Xcode sandbox without `APPLE_ALLOW_SANDBOX_UNSAFE=true`
2. Malformed transaction from client
3. Wrong environment setting

**Solutions:**
- For Xcode: Enable `APPLE_ALLOW_SANDBOX_UNSAFE=true`
- For Sandbox: Ensure `environment: "Sandbox"` is set
- Check server logs for full transaction header

### Issue: "Unknown signing key"

**Possible causes:**
1. Wrong environment (Sandbox vs Production)
2. Keys not fetched from Apple API
3. Stale key cache

**Solutions:**
- Verify environment matches your credentials
- Check that `APPLE_IAP_KEY_ID`, `APPLE_IAP_ISSUER_ID`, and `APPLE_IAP_PRIVATE_KEY` are set
- Server will automatically refresh keys if not found

---

## Recommended Testing Flow

1. **Start with Xcode Local Sandbox**
   - Quick iteration
   - No Apple setup needed
   - Test basic flow

2. **Move to Apple Sandbox**
   - Full verification
   - Test webhooks
   - Realistic environment

3. **Final validation in Production**
   - Real users
   - Actual purchases
   - Monitor closely

---

## Environment Variables Reference

| Variable | Required For | Description |
|----------|--------------|-------------|
| `APPLE_IAP_ENABLED` | All | Enable/disable Apple IAP |
| `APPLE_IAP_KEY_ID` | Sandbox/Production | Key ID from App Store Connect |
| `APPLE_IAP_ISSUER_ID` | Sandbox/Production | Issuer ID from App Store Connect |
| `APPLE_IAP_PRIVATE_KEY` | Sandbox/Production | Private key (.p8 file content) |
| `APPLE_APP_BUNDLE_ID` | All | Your app's bundle ID |
| `APPLE_IAP_NOTIFICATION_SECRET` | Production (recommended) | Webhook secret |
| `APPLE_ALLOW_SANDBOX_UNSAFE` | Xcode only | Allow unsafe decode for Xcode |
| `APPLE_IAP_ALLOW_UNSAFE_SANDBOX` | Sandbox (optional) | Fallback for sandbox edge cases |

---

## Testing with TestFlight

TestFlight uses the **Sandbox environment** automatically:

1. Build app with TestFlight
2. Install on test device
3. Sign in with **sandbox Apple ID** (not your regular Apple ID)
4. Make purchases (no real charges)
5. Set `environment: "Sandbox"` in API calls

**Note:** TestFlight purchases are sandbox transactions, so you must use sandbox credentials and set `environment: "Sandbox"` in your requests.
