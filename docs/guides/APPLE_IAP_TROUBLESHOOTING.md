# Apple IAP Troubleshooting Guide

## Common Error: "JWS header missing 'kid' field"

This error typically indicates a configuration issue rather than a code problem. Here's how to diagnose and fix it.

---

## Root Causes

### 1. Products Not Configured in App Store Connect ⚠️ **MOST COMMON**

**Symptoms:**
- Error: "JWS header missing 'kid' field"
- Transactions fail verification
- Client can initiate purchase but server rejects it

**Solution:**
1. Go to App Store Connect → Your App → In-App Purchases
2. Create subscription products (e.g., `pryv.basic`, `pryv.pro`)
3. Ensure products are:
   - ✅ Created and saved
   - ✅ Approved (if in production)
   - ✅ Available in the correct environment (Sandbox/Production)
   - ✅ Associated with your app

**Verification:**
- Products should show as "Ready to Submit" or "Approved"
- Product IDs must match exactly what your code expects (case-sensitive)

---

### 2. Bundle ID Mismatch

**Symptoms:**
- Error: "JWS header missing 'kid' field" or "Bundle ID mismatch"
- Transactions appear malformed

**Solution:**
1. Verify bundle ID in your app's `Info.plist` matches App Store Connect
2. Check server environment variable: `APPLE_APP_BUNDLE_ID`
3. Ensure bundle ID is correct in App Store Connect → App Information

**Example:**
```bash
# Server environment
APPLE_APP_BUNDLE_ID=com.yourcompany.yourapp

# Must match Info.plist
CFBundleIdentifier = com.yourcompany.yourapp
```

---

### 3. Using StoreKit 1 Instead of StoreKit 2

**Symptoms:**
- Error: "JWS header missing 'kid' field"
- Old transaction format

**Solution:**
- **Migrate to StoreKit 2** - StoreKit 1 uses a different transaction format
- StoreKit 2 uses JWS format with `kid` field
- StoreKit 1 uses receipt-based validation (not supported by this server)

**Code Check:**
```swift
// ❌ StoreKit 1 (old)
SKPaymentQueue.default().add(payment)

// ✅ StoreKit 2 (new)
let result = try await product.purchase()
```

---

### 4. Environment Mismatch

**Symptoms:**
- Error: "JWS header missing 'kid' field" or "Unknown signing key"
- Works in one environment but not another

**Solution:**
1. **For Sandbox Testing:**
   - Set `environment: "Sandbox"` in client request
   - Use sandbox Apple ID
   - Products must be available in Sandbox

2. **For Production:**
   - Set `environment: "Production"` (or omit, defaults to Production)
   - Use production credentials
   - Products must be approved and available

**Client Code:**
```swift
// Sandbox
let environment = "Sandbox"

// Production
let environment = "Production" // or omit
```

---

### 5. Products Not Available in Current Environment

**Symptoms:**
- Error: "JWS header missing 'kid' field"
- Products exist but transactions fail

**Solution:**
1. **Sandbox:**
   - Products are automatically available in sandbox
   - No approval needed for sandbox testing

2. **Production:**
   - Products must be approved by Apple
   - Check App Store Connect → In-App Purchases → Status
   - Should show "Ready to Submit" or "Approved"

---

## Diagnostic Checklist

Run through this checklist when you see the 'kid' error:

### App Store Connect Configuration
- [ ] Products created in App Store Connect
- [ ] Product IDs match exactly (case-sensitive): `pryv.basic`, `pryv.pro`
- [ ] Products are saved (not just draft)
- [ ] For production: Products are approved
- [ ] Bundle ID matches between app and App Store Connect

### Server Configuration
- [ ] `APPLE_IAP_ENABLED=true`
- [ ] `APPLE_APP_BUNDLE_ID` matches your app's bundle ID
- [ ] `APPLE_IAP_KEY_ID` is set (from App Store Connect)
- [ ] `APPLE_IAP_ISSUER_ID` is set (from App Store Connect)
- [ ] `APPLE_IAP_PRIVATE_KEY` is set (from .p8 file)

### Client Configuration
- [ ] Using StoreKit 2 (not StoreKit 1)
- [ ] `environment` parameter set correctly ("Sandbox" or "Production")
- [ ] Product IDs match App Store Connect exactly
- [ ] Bundle ID in app matches server configuration

### Testing Environment
- [ ] For sandbox: Using sandbox Apple ID
- [ ] For TestFlight: Using sandbox Apple ID (TestFlight uses sandbox)
- [ ] Products available in the environment being tested

---

## How to Verify Products Are Set Up Correctly

### 1. Check App Store Connect

```
App Store Connect → Your App → In-App Purchases
```

Look for:
- ✅ Products listed with correct IDs
- ✅ Status: "Ready to Submit" or "Approved"
- ✅ Associated with your app

### 2. Test Product Availability

**In Xcode:**
1. Create StoreKit Configuration file
2. Add your products
3. Verify they appear in the configuration

**In App:**
```swift
// StoreKit 2 - Check product availability
let products = try await Product.products(for: ["pryv.basic", "pryv.pro"])
if products.isEmpty {
    print("⚠️ Products not found - check App Store Connect")
}
```

### 3. Check Server Logs

When the error occurs, check server logs for:
```
JWS header: kid=..., alg=..., full_header={...}
```

If `kid` is `null`, the transaction format is invalid, which usually means:
- Products not configured
- Wrong StoreKit version
- Environment mismatch

---

## Quick Fixes

### If Products Aren't Configured:
1. Go to App Store Connect
2. Create subscription products
3. Save them (approval not needed for sandbox)
4. Retry purchase

### If Using Wrong StoreKit Version:
1. Update client code to StoreKit 2
2. Remove any StoreKit 1 code
3. Retry purchase

### If Environment Mismatch:
1. Check if testing in sandbox or production
2. Set `environment` parameter correctly
3. Use matching credentials on server
4. Retry purchase

---

## Still Having Issues?

1. **Check Server Logs:**
   - Look for the full JWS header in logs
   - Check what fields are present/missing
   - Verify bundle ID and product ID

2. **Verify Transaction Format:**
   - Decode the JWS header (first part before first `.`)
   - Should contain: `{"alg":"ES256","kid":"...","typ":"JWT"}`
   - If `kid` is missing, it's a configuration issue

3. **Test with Minimal Setup:**
   - Use Xcode StoreKit Configuration (local testing)
   - Set `APPLE_ALLOW_SANDBOX_UNSAFE=true` temporarily
   - This bypasses verification to test if it's a key issue

4. **Contact Support:**
   - Include server logs with full JWS header
   - Include App Store Connect product screenshots
   - Include client code showing StoreKit 2 usage

---

## Prevention

To avoid this error:

1. ✅ **Set up products in App Store Connect first** (before coding)
2. ✅ **Use StoreKit 2 from the start** (don't mix with StoreKit 1)
3. ✅ **Match bundle IDs exactly** (case-sensitive)
4. ✅ **Test in sandbox first** (before production)
5. ✅ **Verify environment settings** (Sandbox vs Production)
