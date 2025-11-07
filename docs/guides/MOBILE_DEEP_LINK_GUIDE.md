# Mobile Deep Link Integration Guide

## Overview

The mobile subscription flow now supports custom redirect URLs for deep linking, allowing users to return to the mobile app after completing Stripe checkout instead of being stuck on a web page.

## API Changes

### `/api/mobile/subscribe-simple` Endpoint

**New Optional Parameters:**
- `successRedirect` (string): Custom URL to redirect after successful payment
- `cancelRedirect` (string): Custom URL to redirect if payment is cancelled

**Example Request:**

```json
{
  "walletAddress": "0x817312E75736A5301e44BbD1A5d5377729890a18",
  "tier": "basic",
  "successRedirect": "pryvapp://payment/success?session_id={CHECKOUT_SESSION_ID}",
  "cancelRedirect": "pryvapp://chat?cancelled=true"
}
```

**Note:** The `{CHECKOUT_SESSION_ID}` placeholder will be automatically replaced by Stripe with the actual session ID.

## Allowed URL Schemes

For security, only these URL patterns are allowed:
- `pryvapp://` - Recommended custom scheme
- `pryv://` - Alternative custom scheme
- `https://pryv.xyz` - Web fallback
- `https://app.pryv.xyz` - App-specific web URLs
- `http://localhost` - Local testing only
- `http://127.0.0.1` - Local testing only

## Mobile App Setup

### 1. Register URL Scheme

Register your app to handle the `pryvapp://` URL scheme:

**iOS (Info.plist):**
```xml
<key>CFBundleURLTypes</key>
<array>
    <dict>
        <key>CFBundleURLSchemes</key>
        <array>
            <string>pryvapp</string>
        </array>
    </dict>
</array>
```

**Android (AndroidManifest.xml):**
```xml
<activity android:name=".MainActivity">
    <intent-filter>
        <action android:name="android.intent.action.VIEW" />
        <category android:name="android.intent.category.DEFAULT" />
        <category android:name="android.intent.category.BROWSABLE" />
        <data android:scheme="pryvapp" />
    </intent-filter>
</activity>
```

### 2. Handle Deep Links

**React Native Example:**
```typescript
import { Linking } from 'react-native';

// Listen for deep link URLs
Linking.addEventListener('url', (event) => {
  const url = event.url;
  
  if (url.startsWith('pryvapp://payment/success')) {
    // Extract session_id from URL if needed
    const sessionId = new URL(url).searchParams.get('session_id');
    
    // Navigate to success screen or refresh subscription status
    handlePaymentSuccess(sessionId);
  } else if (url.startsWith('pryvapp://chat')) {
    // Navigate back to chat
    navigation.navigate('Chat');
  }
});
```

### 3. Update Subscribe Function

```typescript
async function subscribe(walletAddress: string, tier: 'basic' | 'pro') {
  const response = await fetch('https://your-server.com/api/mobile/subscribe-simple', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      walletAddress,
      tier,
      successRedirect: 'pryvapp://payment/success?session_id={CHECKOUT_SESSION_ID}',
      cancelRedirect: 'pryvapp://chat?cancelled=true'
    })
  });
  
  const { sessionId, url } = await response.json();
  
  // Open Stripe checkout in in-app browser
  await WebBrowser.openAuthSessionAsync(url);
  // After payment completes, user will be redirected to pryvapp:// URL
}
```

## Backward Compatibility

If you don't provide `successRedirect` or `cancelRedirect`, the endpoint will use the default web URLs:
- Success: `{server_url}/success?session_id={CHECKOUT_SESSION_ID}`
- Cancel: `https://pryv.xyz/chat?payment=cancelled`

This ensures existing integrations continue to work.

## Testing

1. **Without deep links (current behavior):**
   ```json
   {
     "walletAddress": "0x...",
     "tier": "basic"
   }
   ```
   → Redirects to web page

2. **With deep links (new behavior):**
   ```json
   {
     "walletAddress": "0x...",
     "tier": "basic",
     "successRedirect": "pryvapp://payment/success",
     "cancelRedirect": "pryvapp://chat"
   }
   ```
   → Redirects to your app

## Security

The server validates all redirect URLs to prevent open redirect vulnerabilities. Only URLs starting with allowed patterns will be accepted. If you try to use an invalid URL, you'll receive:

```json
{
  "error": "Invalid successRedirect URL"
}
```

## Example Flow

1. User taps "Subscribe" in mobile app
2. App calls `/api/mobile/subscribe-simple` with custom redirects
3. App opens returned Stripe checkout URL in in-app browser
4. User completes payment
5. Stripe redirects to `pryvapp://payment/success?session_id=...`
6. Mobile OS opens your app with the deep link
7. App handles the deep link and shows success state

