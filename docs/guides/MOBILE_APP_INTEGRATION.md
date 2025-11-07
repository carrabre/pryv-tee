# Mobile App Integration - Subscription Deep Linking

## Quick Start

### What Changed?
The subscription API now supports deep links so users return to the app after payment instead of being stuck on a web page.

### Required Changes (3 Steps)

---

## Step 1: Update Your Subscribe API Call

Add two new optional fields to your existing API request:

**Before:**
```typescript
const response = await fetch('YOUR_SERVER/api/mobile/subscribe-simple', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    walletAddress: userWallet,
    tier: 'basic'  // or 'pro'
  })
});
```

**After:**
```typescript
const response = await fetch('YOUR_SERVER/api/mobile/subscribe-simple', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    walletAddress: userWallet,
    tier: 'basic',
    // NEW: Add these two fields
    successRedirect: 'pryvapp://payment/success?session_id={CHECKOUT_SESSION_ID}',
    cancelRedirect: 'pryvapp://chat?cancelled=true'
  })
});
```

**Note:** The `{CHECKOUT_SESSION_ID}` placeholder is replaced automatically by Stripe.

---

## Step 2: Register URL Scheme in Your App

### iOS (Info.plist)
Add this to your `Info.plist`:

```xml
<key>CFBundleURLTypes</key>
<array>
    <dict>
        <key>CFBundleURLSchemes</key>
        <array>
            <string>pryvapp</string>
        </array>
        <key>CFBundleURLName</key>
        <string>com.pryv.app</string>
    </dict>
</array>
```

### Android (AndroidManifest.xml)
Add this intent filter to your main activity:

```xml
<intent-filter>
    <action android:name="android.intent.action.VIEW" />
    <category android:name="android.intent.category.DEFAULT" />
    <category android:name="android.intent.category.BROWSABLE" />
    <data android:scheme="pryvapp" />
</intent-filter>
```

### React Native - Expo
Add to `app.json`:

```json
{
  "expo": {
    "scheme": "pryvapp"
  }
}
```

---

## Step 3: Handle Deep Links in Your App

### React Native Example

```typescript
import { useEffect } from 'react';
import { Linking } from 'react-native';
import { useNavigation } from '@react-navigation/native';

function App() {
  const navigation = useNavigation();

  useEffect(() => {
    // Handle deep links when app is already open
    const handleUrl = ({ url }: { url: string }) => {
      if (url.startsWith('pryvapp://payment/success')) {
        // Payment succeeded! Refresh subscription status
        checkSubscriptionStatus();
        // Show success screen
        navigation.navigate('SubscriptionSuccess');
      } else if (url.includes('cancelled=true')) {
        // User cancelled payment
        navigation.navigate('Chat');
      }
    };

    // Listen for URLs while app is open
    const subscription = Linking.addEventListener('url', handleUrl);

    // Check if app was opened via deep link
    Linking.getInitialURL().then((url) => {
      if (url) handleUrl({ url });
    });

    return () => subscription.remove();
  }, []);

  return <YourApp />;
}

async function checkSubscriptionStatus() {
  const response = await fetch(
    `YOUR_SERVER/api/mobile/subscription-status?walletAddress=${userWallet}`
  );
  const { has_subscription } = await response.json();
  // Update UI based on subscription status
}
```

### Flutter Example

```dart
import 'package:uni_links/uni_links.dart';

class _MyAppState extends State<MyApp> {
  StreamSubscription? _sub;

  @override
  void initState() {
    super.initState();
    initDeepLinks();
  }

  Future<void> initDeepLinks() async {
    // Handle deep links
    _sub = uriLinkStream.listen((Uri? uri) {
      if (uri != null && uri.scheme == 'pryvapp') {
        if (uri.path == '/payment/success') {
          // Payment succeeded
          checkSubscriptionStatus();
          Navigator.pushNamed(context, '/success');
        } else if (uri.queryParameters['cancelled'] == 'true') {
          // Payment cancelled
          Navigator.pushNamed(context, '/chat');
        }
      }
    });
  }

  @override
  void dispose() {
    _sub?.cancel();
    super.dispose();
  }
}
```

---

## Complete Flow Example

Here's a complete subscription flow:

```typescript
import { Linking } from 'react-native';
import { InAppBrowser } from 'react-native-inappbrowser-reborn';

async function handleSubscribe(walletAddress: string, tier: 'basic' | 'pro') {
  try {
    // 1. Create checkout session with deep link redirects
    const response = await fetch('YOUR_SERVER/api/mobile/subscribe-simple', {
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

    // 2. Open Stripe checkout in in-app browser
    await InAppBrowser.open(url, {
      // Browser will automatically close when redirecting to pryvapp://
      dismissButtonStyle: 'cancel',
      preferredBarTintColor: '#1a1a1a',
      preferredControlTintColor: 'white'
    });

    // 3. Deep link handler (from Step 3) will catch the redirect
    // and show success/cancel screen

  } catch (error) {
    console.error('Subscription error:', error);
  }
}

// Deep link handler (add this to your app root)
useEffect(() => {
  const handleDeepLink = ({ url }: { url: string }) => {
    if (url.startsWith('pryvapp://payment/success')) {
      // Extract session ID if needed
      const urlObj = new URL(url);
      const sessionId = urlObj.searchParams.get('session_id');
      
      // Close the in-app browser
      InAppBrowser.close();
      
      // Refresh subscription status
      refreshSubscriptionStatus();
      
      // Show success message
      showSuccessAlert();
    } else if (url.includes('cancelled=true')) {
      InAppBrowser.close();
      // Optionally show "Payment cancelled" message
    }
  };

  const subscription = Linking.addEventListener('url', handleDeepLink);
  return () => subscription.remove();
}, []);
```

---

## Testing

### 1. Test Without Deep Links (Current Behavior)
Don't send `successRedirect` or `cancelRedirect`:
```json
{
  "walletAddress": "0x...",
  "tier": "basic"
}
```
→ Will redirect to web page (old behavior)

### 2. Test With Deep Links (New Behavior)
Send custom redirects:
```json
{
  "walletAddress": "0x...",
  "tier": "basic",
  "successRedirect": "pryvapp://payment/success",
  "cancelRedirect": "pryvapp://chat"
}
```
→ Will redirect to your app

### 3. Test Deep Link Handler
You can test the deep link handling without going through Stripe:

```bash
# iOS Simulator
xcrun simctl openurl booted "pryvapp://payment/success?session_id=test123"

# Android (with device connected)
adb shell am start -W -a android.intent.action.VIEW -d "pryvapp://payment/success?session_id=test123"
```

---

## Allowed URL Schemes

For security, only these URL patterns are allowed:
- ✅ `pryvapp://` (recommended)
- ✅ `pryv://`
- ✅ `https://pryv.xyz`
- ✅ `https://app.pryv.xyz`
- ❌ Any other URLs will be rejected

---

## Backward Compatibility

**Good news:** This is completely backward compatible!

- If you **don't** send `successRedirect`/`cancelRedirect`, the app works exactly as before (web redirects)
- If you **do** send them, users get the better deep link experience

You can roll this out gradually or add it immediately.

---

## Dependencies

You'll likely need one of these packages for in-app browser:

**React Native:**
```bash
npm install react-native-inappbrowser-reborn
# or
npm install react-native-webview
```

**Expo:**
```bash
expo install expo-web-browser
```

**Flutter:**
```yaml
dependencies:
  uni_links: ^0.5.1
  url_launcher: ^6.1.0
```

---

## Troubleshooting

### Deep link not opening the app?
- Check that the URL scheme is registered in Info.plist / AndroidManifest.xml
- Make sure the scheme matches exactly (`pryvapp://` not `pryvApp://`)
- On iOS, rebuild the app after changing Info.plist

### App opens but nothing happens?
- Check that your deep link listener is set up in the app root component
- Add console logs in the handler to verify it's being called
- Verify the URL format matches what you're checking for

### "Invalid successRedirect URL" error?
- Make sure your URL starts with `pryvapp://` or another allowed scheme
- Don't include typos or extra characters

---

## Need Help?

See the full technical documentation in `MOBILE_DEEP_LINK_GUIDE.md` for:
- More detailed examples
- Additional platform-specific setup
- Security considerations
- Advanced use cases

