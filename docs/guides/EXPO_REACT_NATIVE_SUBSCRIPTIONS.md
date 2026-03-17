# Mobile App Subscription Guide

This guide shows an Expo React Native app how to create and manage subscriptions against the current Pryv backend.

It covers the current product rules:

1. Free iOS users create a subscription with Apple IAP.
2. Users who already subscribed on desktop through Stripe should be unlocked immediately and sent to Stripe billing management.
3. Users who subscribed through Apple should be unlocked immediately and sent to Apple subscription management.

This guide does not recommend mobile Stripe checkout for free iOS users. In the current backend and product model, iOS subscription creation should happen through Apple IAP, while existing Stripe subscribers should manage billing through Stripe.

If you run the backend locally through Docker, point the app at whichever host port your compose stack publishes. The strict local Apple IAP path is tied to that base URL, not to a fixed port like `5002`.

## What the app should do

Use `GET /subscription-status` as the single source of truth for app gating and billing UI.

| Status | Provider | App behavior |
| --- | --- | --- |
| `has_subscription: false` | `null` | Show Apple subscription products and allow purchase or restore |
| `has_subscription: true` | `stripe` | Unlock paid features and show "Manage Stripe subscription" |
| `has_subscription: true` | `apple` | Unlock paid features and show "Manage Apple subscription" |

That means the mobile app only needs one decision tree:

- Fetch the signed-in account's hashed `userId`
- Read `/subscription-status`
- Route to purchase UI or management UI based on `provider`

## Endpoints the app should use

This guide uses the direct authenticated endpoints, not the `/api/mobile/*` wrappers.

### `GET /user-hash`

Purpose:

- Derive the hashed Pryv account id from the signed-in wallet

Wallet auth action:

- `user_hash`

Example response:

```json
{
  "user_hash": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
}
```

### `GET /subscription-status`

Purpose:

- Read the unified subscription state for the account

Wallet auth action:

- `subscription_status`

Example response:

```json
{
  "has_subscription": true,
  "status": "active",
  "subscription_id": "sub_123",
  "expires_at": 1768888000000,
  "plan_id": "price_abc",
  "tier": "pro",
  "cancel_at_period_end": false,
  "ui_state": "subscribed_pro",
  "provider": "stripe",
  "updated_at": 1766296005000,
  "appleIapContext": {
    "appAccountToken": "9fd21f5b-a26a-4f0b-98ca-882d2dcd7f7a",
    "productIds": ["pryv.basic", "pryv.pro"]
  }
}
```

Notes:

- `appleIapContext` is useful even before the user buys anything.
- `appleIapContext.appAccountToken` is the stable token the app should attach to Apple purchases if the installed IAP SDK version supports it.
- `appleIapContext.productIds` is the backend-approved list of Apple subscription product ids.
- On a correctly configured local or deployed server with Apple IAP enabled, free users should still receive `appleIapContext`. If it is missing locally, inspect the effective compose config before clearing the catalog.

### `POST /apple-iap/verify`

Purpose:

- Confirm a fresh Apple purchase or a restored Apple purchase with the backend

Wallet auth action:

- `apple_iap_verify`

Request body:

```json
{
  "userId": "<hashed_user_id>",
  "walletAddress": "0x...",
  "authMessage": "Pryv TEE | action=apple_iap_verify | nonce=... | ts=...",
  "signature": "0x...",
  "signedTransaction": "eyJhbGciOi...",
  "productId": "pryv.pro",
  "environment": "Sandbox"
}
```

Response behavior:

- `200` returns the same unified entitlement shape as `/subscription-status`
- `409` means the account already has an active Stripe subscription, or the Apple transaction token does not match the current app account token

### `POST /stripe/create-portal-session`

Purpose:

- Open Stripe billing management for an existing Stripe subscriber

Wallet auth action:

- `stripe_create_portal_session`

Request body:

```json
{
  "userId": "<hashed_user_id>",
  "walletAddress": "0x...",
  "authMessage": "Pryv TEE | action=stripe_create_portal_session | nonce=... | ts=...",
  "signature": "0x...",
  "returnUrl": "pryvapp://settings/subscription"
}
```

Response:

```json
{
  "url": "https://billing.stripe.com/session/abc"
}
```

## Important product rules

- iOS subscription creation should use Apple IAP.
- If `/subscription-status` already says `provider: "stripe"` and active, do not show Apple purchase buttons.
- If `/subscription-status` already says `provider: "apple"` and active, do not show Apple purchase buttons again. Show Apple management and restore instead.
- Treat `409` from `/apple-iap/verify` as a stale UI or race. Refresh `/subscription-status` and route the user to the correct management state.

## Prerequisites

### Expo app config

```json
{
  "expo": {
    "scheme": "pryvapp",
    "plugins": ["expo-iap"]
  }
}
```

### Packages

```bash
npm install expo-iap
npx expo install expo-dev-client expo-web-browser expo-linking
```

Use a dev build, not Expo Go, for native IAP work.

### Apple products

This guide assumes the backend currently allows:

- `pryv.basic`
- `pryv.pro`

The app should still prefer the runtime values from `appleIapContext.productIds`.

### Apple environment

Use:

- `Sandbox` for real Apple sandbox accounts and TestFlight against the strict local or deployed server
- `Production` for App Store production builds

The strict local server path does not support Xcode StoreKit local-testing receipts. Treat that as a separate development mode if you need it later.

## Recommended file layout

- `src/billing/auth.ts`
- `src/billing/billingApi.ts`
- `src/billing/appleIap.ts`
- `src/hooks/useSubscriptionAccess.ts`
- `src/screens/SubscriptionScreen.tsx`

## `src/billing/auth.ts`

This file handles wallet auth signing and hashed account lookup.

```ts
const DEFAULT_BASE_URL =
  process.env.EXPO_PUBLIC_TEE_ENCLAVE_URL ??
  process.env.EXPO_PUBLIC_TEE_BASE_URL ??
  "https://api.pryv.ai";

export type WalletSigner = (params: {
  walletAddress: string;
  message: string;
}) => Promise<string>;

export type SignedWalletAction = {
  walletAddress: string;
  authMessage: string;
  signature: string;
};

export function getBaseUrl() {
  return DEFAULT_BASE_URL.replace(/\/+$/, "");
}

export function buildAuthMessage(action: string) {
  const nonce =
    globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
  const ts = new Date().toISOString();
  return `Pryv TEE | action=${action} | nonce=${nonce} | ts=${ts}`;
}

export async function signWalletAction(params: {
  walletAddress: string;
  action: string;
  signMessage: WalletSigner;
}): Promise<SignedWalletAction> {
  const authMessage = buildAuthMessage(params.action);
  const signature = await params.signMessage({
    walletAddress: params.walletAddress,
    message: authMessage,
  });

  return {
    walletAddress: params.walletAddress,
    authMessage,
    signature,
  };
}

function parseUserHash(payload: Record<string, unknown>) {
  const maybeUserId =
    payload.user_hash ?? payload.userHash ?? payload.userId;

  if (
    typeof maybeUserId !== "string" ||
    !/^[a-f0-9]{64}$/i.test(maybeUserId)
  ) {
    throw new Error("user-hash response did not include a valid hashed user id");
  }

  return maybeUserId;
}

export async function fetchUserHash(params: {
  walletAddress: string;
  signMessage: WalletSigner;
  baseUrl?: string;
}) {
  const baseUrl = (params.baseUrl ?? getBaseUrl()).replace(/\/+$/, "");
  const signed = await signWalletAction({
    walletAddress: params.walletAddress,
    action: "user_hash",
    signMessage: params.signMessage,
  });

  const url = new URL(`${baseUrl}/user-hash`);
  url.searchParams.set("walletAddress", signed.walletAddress);
  url.searchParams.set("message", signed.authMessage);
  url.searchParams.set("signature", signed.signature);

  const response = await fetch(url.toString());
  const json = (await response.json()) as Record<string, unknown>;

  if (!response.ok) {
    throw new Error(
      `user-hash failed: ${response.status} ${JSON.stringify(json)}`,
    );
  }

  return parseUserHash(json);
}
```

If your app already standardizes on `EXPO_PUBLIC_TEE_ENCLAVE_URL`, prefer that and keep `EXPO_PUBLIC_TEE_BASE_URL` only as a backward-compatible fallback.

## `src/billing/billingApi.ts`

This file wraps the server endpoints the mobile app should trust.

```ts
import { getBaseUrl, signWalletAction, type WalletSigner } from "./auth";

export class ApiError extends Error {
  status: number;
  body: unknown;

  constructor(message: string, status: number, body: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

export type SubscriptionStatus = {
  has_subscription: boolean;
  status: string | null;
  subscription_id?: string | null;
  expires_at?: number | null;
  plan_id?: string | null;
  tier: string;
  cancel_at_period_end?: boolean;
  ui_state: string;
  provider: "stripe" | "apple" | null | string;
  updated_at?: number | null;
  appleIapContext?: {
    appAccountToken: string;
    productIds: string[];
  };
};

type SignedAccount = {
  userId: string;
  walletAddress: string;
  signMessage: WalletSigner;
  baseUrl?: string;
};

async function parseJson(response: Response) {
  const contentType = response.headers.get("content-type") ?? "";
  if (!contentType.includes("application/json")) {
    return null;
  }

  return response.json();
}

export async function getSubscriptionStatus(account: SignedAccount) {
  const baseUrl = (account.baseUrl ?? getBaseUrl()).replace(/\/+$/, "");
  const signed = await signWalletAction({
    walletAddress: account.walletAddress,
    action: "subscription_status",
    signMessage: account.signMessage,
  });

  const url = new URL(`${baseUrl}/subscription-status`);
  url.searchParams.set("userId", account.userId);
  url.searchParams.set("walletAddress", signed.walletAddress);
  url.searchParams.set("message", signed.authMessage);
  url.searchParams.set("signature", signed.signature);

  const response = await fetch(url.toString());
  const json = await parseJson(response);

  if (!response.ok) {
    throw new ApiError("subscription-status failed", response.status, json);
  }

  return json as SubscriptionStatus;
}

export async function createStripePortalSession(
  params: SignedAccount & { returnUrl: string },
) {
  const baseUrl = (params.baseUrl ?? getBaseUrl()).replace(/\/+$/, "");
  const signed = await signWalletAction({
    walletAddress: params.walletAddress,
    action: "stripe_create_portal_session",
    signMessage: params.signMessage,
  });

  const response = await fetch(`${baseUrl}/stripe/create-portal-session`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      userId: params.userId,
      walletAddress: signed.walletAddress,
      authMessage: signed.authMessage,
      signature: signed.signature,
      returnUrl: params.returnUrl,
    }),
  });

  const json = (await parseJson(response)) as { url?: string } | null;

  if (!response.ok || !json?.url) {
    throw new ApiError("stripe portal session failed", response.status, json);
  }

  return json.url;
}

export async function verifyApplePurchase(
  params: SignedAccount & {
    signedTransaction: string;
    productId: string;
    environment: "Sandbox" | "Production";
  },
) {
  const baseUrl = (params.baseUrl ?? getBaseUrl()).replace(/\/+$/, "");
  const signed = await signWalletAction({
    walletAddress: params.walletAddress,
    action: "apple_iap_verify",
    signMessage: params.signMessage,
  });

  const response = await fetch(`${baseUrl}/apple-iap/verify`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      userId: params.userId,
      walletAddress: signed.walletAddress,
      authMessage: signed.authMessage,
      signature: signed.signature,
      signedTransaction: params.signedTransaction,
      productId: params.productId,
      environment: params.environment,
    }),
  });

  const json = await parseJson(response);

  if (!response.ok) {
    throw new ApiError("apple-iap verify failed", response.status, json);
  }

  return json as SubscriptionStatus;
}
```

## `src/billing/appleIap.ts`

This file keeps the Apple-specific pieces isolated from the rest of the app.

```ts
import { Alert, Linking, Platform } from "react-native";

export type ApplePurchase = {
  id?: string;
  productId?: string;
  jwsRepresentationIos?: string | null;
  transactionReceipt?: string | null;
};

export type AppleStoreProduct = {
  id: string;
  title: string;
  displayPrice?: string;
  description?: string;
};

export type AppleIapClient = {
  connected: boolean;
  products: AppleStoreProduct[];
  requestProducts?: (args: { skus: string[]; type: string }) => Promise<unknown>;
  getProducts?: (skus: string[]) => Promise<unknown>;
  requestPurchase: (args: unknown) => Promise<unknown>;
  restorePurchases: () => Promise<ApplePurchase[]>;
  finishTransaction: (args: {
    purchase: ApplePurchase;
    isConsumable: boolean;
  }) => Promise<unknown>;
  currentPurchase?: ApplePurchase | null;
};

export async function loadSubscriptionProducts(
  iap: AppleIapClient,
  productIds: readonly string[],
) {
  if (Platform.OS !== "ios" || !iap.connected || productIds.length === 0) {
    return;
  }

  if (iap.requestProducts) {
    // Use the subscription product type your installed expo-iap version expects.
    await iap.requestProducts({ skus: [...productIds], type: "subs" });
    return;
  }

  if (iap.getProducts) {
    await iap.getProducts([...productIds]);
    return;
  }

  throw new Error("expo-iap client is missing requestProducts/getProducts");
}

export async function purchaseSubscription(params: {
  iap: AppleIapClient;
  productId: string;
  appAccountToken?: string;
}) {
  if (Platform.OS !== "ios") {
    throw new Error("Apple IAP is only available on iOS");
  }

  const iosRequest: Record<string, unknown> = {
    sku: params.productId,
  };

  // If your installed expo-iap version supports attaching appAccountToken on iOS,
  // pass the stable token from subscription-status here.
  if (params.appAccountToken) {
    iosRequest.appAccountToken = params.appAccountToken;
  }

  await params.iap.requestPurchase({
    request: {
      ios: iosRequest,
      android: { skus: [params.productId] },
    },
  });
}

export async function restoreApplePurchases(iap: AppleIapClient) {
  if (Platform.OS !== "ios") {
    return [];
  }

  return iap.restorePurchases();
}

export function extractSignedTransaction(purchase: ApplePurchase) {
  const candidates = [
    purchase.jwsRepresentationIos,
    purchase.transactionReceipt,
  ];

  const signedTransaction = candidates.find((value): value is string => {
    return typeof value === "string" && value.split(".").length === 3;
  });

  if (!signedTransaction) {
    throw new Error(
      "StoreKit 2 JWS was not present on the purchase. The backend expects a signed transaction JWT.",
    );
  }

  return signedTransaction;
}

export function getPurchaseProductId(purchase: ApplePurchase) {
  const productId = purchase.productId ?? purchase.id;
  if (!productId || typeof productId !== "string") {
    throw new Error("purchase did not include a product id");
  }
  return productId;
}

export async function openAppleSubscriptions() {
  if (Platform.OS !== "ios") {
    return;
  }

  const managementUrl = "https://apps.apple.com/account/subscriptions";

  try {
    const supported = await Linking.canOpenURL(managementUrl);
    if (supported) {
      await Linking.openURL(managementUrl);
      return;
    }
  } catch {
    // Fall through to the manual instructions below.
  }

  Alert.alert(
    "Manage Apple subscription",
    "Open Settings > Apple Account > Subscriptions to manage your Apple subscription.",
  );
}
```

## `src/hooks/useSubscriptionAccess.ts`

This hook owns the subscription routing logic:

- fetch hashed `userId`
- read unified subscription state
- load Apple products for free iOS users
- verify new Apple purchases
- restore Apple purchases
- open Stripe or Apple management

```ts
import { useEffect, useMemo, useRef, useState } from "react";
import { AppState, Platform } from "react-native";
import * as Linking from "expo-linking";
import * as WebBrowser from "expo-web-browser";
import { useIAP } from "expo-iap";

import { fetchUserHash, type WalletSigner } from "../billing/auth";
import {
  ApiError,
  createStripePortalSession,
  getSubscriptionStatus,
  verifyApplePurchase,
  type SubscriptionStatus,
} from "../billing/billingApi";
import {
  extractSignedTransaction,
  getPurchaseProductId,
  loadSubscriptionProducts,
  openAppleSubscriptions,
  purchaseSubscription,
  restoreApplePurchases,
} from "../billing/appleIap";

type UseSubscriptionAccessParams = {
  walletAddress: string;
  signMessage: WalletSigner;
  appStoreEnvironment: "Sandbox" | "Production";
};

export function useSubscriptionAccess(params: UseSubscriptionAccessParams) {
  const [userId, setUserId] = useState<string | null>(null);
  const [status, setStatus] = useState<SubscriptionStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [purchasing, setPurchasing] = useState(false);
  const [restoring, setRestoring] = useState(false);

  const verifyingPurchaseRef = useRef(false);
  const iap = useIAP();

  const appleProductIds = useMemo(() => {
    return status?.appleIapContext?.productIds ?? ["pryv.basic", "pryv.pro"];
  }, [status?.appleIapContext?.productIds]);

  const appleAppAccountToken = status?.appleIapContext?.appAccountToken;

  async function ensureUserId() {
    if (userId) {
      return userId;
    }

    const nextUserId = await fetchUserHash({
      walletAddress: params.walletAddress,
      signMessage: params.signMessage,
    });

    setUserId(nextUserId);
    return nextUserId;
  }

  async function refreshStatus() {
    setError(null);
    const resolvedUserId = await ensureUserId();
    const nextStatus = await getSubscriptionStatus({
      userId: resolvedUserId,
      walletAddress: params.walletAddress,
      signMessage: params.signMessage,
    });
    setStatus(nextStatus);
  }

  async function manageStripe() {
    const resolvedUserId = await ensureUserId();
    const returnUrl = Linking.createURL("/settings/subscription");
    const portalUrl = await createStripePortalSession({
      userId: resolvedUserId,
      walletAddress: params.walletAddress,
      signMessage: params.signMessage,
      returnUrl,
    });

    await WebBrowser.openAuthSessionAsync(portalUrl, returnUrl);
    await refreshStatus();
  }

  async function purchaseApple(productId: string) {
    setError(null);
    setPurchasing(true);

    try {
      if (status?.has_subscription && status.provider === "stripe") {
        throw new Error(
          "This account already has an active Stripe subscription. Show Stripe management instead of Apple purchase.",
        );
      }

      if (status?.has_subscription && status.provider === "apple") {
        throw new Error(
          "This account already has an active Apple subscription. Show Apple management instead of purchase.",
        );
      }

      await purchaseSubscription({
        iap,
        productId,
        appAccountToken: appleAppAccountToken,
      });
    } catch (purchaseError) {
      setPurchasing(false);
      const message =
        purchaseError instanceof Error
          ? purchaseError.message
          : "Apple purchase failed";
      setError(message);
      throw purchaseError;
    }
  }

  async function restoreApple() {
    setError(null);
    setRestoring(true);

    try {
      const resolvedUserId = await ensureUserId();
      const restoredPurchases = await restoreApplePurchases(iap);

      for (const restored of restoredPurchases) {
        const signedTransaction = extractSignedTransaction(restored);
        const productId = getPurchaseProductId(restored);

        await verifyApplePurchase({
          userId: resolvedUserId,
          walletAddress: params.walletAddress,
          signMessage: params.signMessage,
          signedTransaction,
          productId,
          environment: params.appStoreEnvironment,
        });
      }

      await refreshStatus();
    } catch (restoreError) {
      const message =
        restoreError instanceof Error
          ? restoreError.message
          : "Apple restore failed";
      setError(message);
      throw restoreError;
    } finally {
      setRestoring(false);
    }
  }

  async function manageApple() {
    await openAppleSubscriptions();
  }

  useEffect(() => {
    let cancelled = false;

    async function boot() {
      setLoading(true);
      setError(null);

      try {
        const nextUserId = await fetchUserHash({
          walletAddress: params.walletAddress,
          signMessage: params.signMessage,
        });

        if (cancelled) {
          return;
        }

        setUserId(nextUserId);

        const nextStatus = await getSubscriptionStatus({
          userId: nextUserId,
          walletAddress: params.walletAddress,
          signMessage: params.signMessage,
        });

        if (!cancelled) {
          setStatus(nextStatus);
        }
      } catch (bootError) {
        if (!cancelled) {
          setError(
            bootError instanceof Error
              ? bootError.message
              : "Failed to load subscription state",
          );
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }

    boot();

    return () => {
      cancelled = true;
    };
  }, [params.walletAddress, params.signMessage]);

  useEffect(() => {
    if (Platform.OS !== "ios") {
      return;
    }

    loadSubscriptionProducts(iap, appleProductIds).catch((loadError) => {
      setError(
        loadError instanceof Error
          ? loadError.message
          : "Failed to load Apple products",
      );
    });
  }, [iap.connected, appleProductIds]);

  useEffect(() => {
    if (Platform.OS !== "ios") {
      return;
    }

    if (!iap.currentPurchase || verifyingPurchaseRef.current) {
      return;
    }

    let cancelled = false;
    verifyingPurchaseRef.current = true;

    async function verifyCurrentPurchase() {
      try {
        const resolvedUserId = await ensureUserId();
        const signedTransaction = extractSignedTransaction(iap.currentPurchase!);
        const productId = getPurchaseProductId(iap.currentPurchase!);

        await verifyApplePurchase({
          userId: resolvedUserId,
          walletAddress: params.walletAddress,
          signMessage: params.signMessage,
          signedTransaction,
          productId,
          environment: params.appStoreEnvironment,
        });

        if (!cancelled) {
          await refreshStatus();
        }
      } catch (verifyError) {
        if (verifyError instanceof ApiError && verifyError.status === 409) {
          if (!cancelled) {
            await refreshStatus();
            setError(
              "This account cannot complete a new Apple purchase right now. Refreshing subscription state.",
            );
          }
        } else if (!cancelled) {
          setError(
            verifyError instanceof Error
              ? verifyError.message
              : "Failed to verify Apple purchase",
          );
        }
      } finally {
        try {
          if (iap.currentPurchase) {
            await iap.finishTransaction({
              purchase: iap.currentPurchase,
              isConsumable: false,
            });
          }
        } catch {
          // Keep the UI usable even if queue cleanup fails.
        }

        if (!cancelled) {
          setPurchasing(false);
        }

        verifyingPurchaseRef.current = false;
      }
    }

    verifyCurrentPurchase().catch(() => {
      verifyingPurchaseRef.current = false;
    });

    return () => {
      cancelled = true;
    };
  }, [
    iap.currentPurchase,
    params.walletAddress,
    params.signMessage,
    params.appStoreEnvironment,
  ]);

  useEffect(() => {
    const subscription = AppState.addEventListener("change", (nextState) => {
      if (nextState === "active" && userId) {
        refreshStatus().catch((refreshError) => {
          setError(
            refreshError instanceof Error
              ? refreshError.message
              : "Failed to refresh subscription state",
          );
        });
      }
    });

    return () => {
      subscription.remove();
    };
  }, [userId]);

  return {
    userId,
    status,
    loading,
    error,
    purchasing,
    restoring,
    products: iap.products ?? [],
    refreshStatus,
    manageStripe,
    purchaseApple,
    restoreApple,
    manageApple,
  };
}
```

## `src/screens/SubscriptionScreen.tsx`

This screen shows the three important states:

- free user: create subscription with Apple IAP
- Stripe subscriber: manage in Stripe
- Apple subscriber: manage in Apple

```tsx
import React from "react";
import {
  ActivityIndicator,
  Button,
  SafeAreaView,
  ScrollView,
  Text,
  View,
} from "react-native";

import { useSubscriptionAccess } from "../hooks/useSubscriptionAccess";
import type { WalletSigner } from "../billing/auth";

type SubscriptionScreenProps = {
  walletAddress: string;
  signMessage: WalletSigner;
  appStoreEnvironment: "Sandbox" | "Production";
};

export function SubscriptionScreen(props: SubscriptionScreenProps) {
  const subscription = useSubscriptionAccess({
    walletAddress: props.walletAddress,
    signMessage: props.signMessage,
    appStoreEnvironment: props.appStoreEnvironment,
  });

  if (subscription.loading) {
    return (
      <SafeAreaView>
        <ActivityIndicator />
        <Text>Loading subscription state...</Text>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView>
      <ScrollView contentContainerStyle={{ padding: 20, gap: 16 }}>
        <Text style={{ fontSize: 28, fontWeight: "700" }}>Subscription</Text>
        <Text>
          Signed-in account: {subscription.userId?.slice(0, 12)}
          ...
        </Text>

        {subscription.error ? (
          <View>
            <Text>{subscription.error}</Text>
          </View>
        ) : null}

        {subscription.status?.has_subscription &&
        subscription.status.provider === "stripe" ? (
          <View style={{ gap: 12 }}>
            <Text>Desktop Stripe subscription detected</Text>
            <Text>
              Tier: {subscription.status.tier}{"\n"}
              State: {subscription.status.ui_state}
            </Text>
            <Button
              title="Manage Stripe subscription"
              onPress={() => {
                subscription.manageStripe().catch(() => {});
              }}
            />
          </View>
        ) : null}

        {subscription.status?.has_subscription &&
        subscription.status.provider === "apple" ? (
          <View style={{ gap: 12 }}>
            <Text>Apple subscription active</Text>
            <Text>
              Tier: {subscription.status.tier}{"\n"}
              State: {subscription.status.ui_state}
            </Text>
            <Button
              title="Manage Apple subscription"
              onPress={() => {
                subscription.manageApple().catch(() => {});
              }}
            />
            <Button
              title={subscription.restoring ? "Restoring..." : "Restore purchases"}
              disabled={subscription.restoring}
              onPress={() => {
                subscription.restoreApple().catch(() => {});
              }}
            />
          </View>
        ) : null}

        {!subscription.status?.has_subscription ? (
          <View style={{ gap: 12 }}>
            <Text>Choose an Apple subscription</Text>
            <Text>
              This mobile flow creates subscriptions with Apple IAP. If the
              account already has a desktop Stripe subscription, the app should
              unlock automatically instead of offering a new Apple purchase.
            </Text>

            {subscription.products
              .filter((product) =>
                subscription.status?.appleIapContext?.productIds?.includes(
                  product.id,
                ) ?? ["pryv.basic", "pryv.pro"].includes(product.id),
              )
              .map((product) => (
                <View key={product.id} style={{ gap: 8 }}>
                  <Text>{product.title}</Text>
                  <Text>{product.description}</Text>
                  <Button
                    title={
                      subscription.purchasing
                        ? "Purchasing..."
                        : product.displayPrice ?? "Buy"
                    }
                    disabled={subscription.purchasing}
                    onPress={() => {
                      subscription.purchaseApple(product.id).catch(() => {});
                    }}
                  />
                </View>
              ))}

            <Button
              title={
                subscription.restoring
                  ? "Restoring..."
                  : "Restore Apple purchases"
              }
              disabled={subscription.restoring}
              onPress={() => {
                subscription.restoreApple().catch(() => {});
              }}
            />
          </View>
        ) : null}
      </ScrollView>
    </SafeAreaView>
  );
}
```

## End-to-end flows

### Free user creating a subscription

1. App signs wallet auth and calls `/user-hash`
2. App calls `/subscription-status`
3. Backend returns `has_subscription: false`
4. App loads products from `appleIapContext.productIds`
5. User buys `pryv.basic` or `pryv.pro`
6. App extracts the StoreKit 2 signed transaction JWS
7. App calls `/apple-iap/verify` with wallet auth
8. Backend stores the Apple entitlement and returns the unified subscription shape
9. App refreshes `/subscription-status`
10. App unlocks paid features and shows Apple management

### Existing Stripe subscriber opening the app

1. App signs wallet auth and calls `/user-hash`
2. App calls `/subscription-status`
3. Backend returns `provider: "stripe"` and active state
4. App unlocks paid features immediately
5. App shows "Manage Stripe subscription"
6. Tapping that button calls `/stripe/create-portal-session`

### Existing Apple subscriber opening the app

1. App signs wallet auth and calls `/user-hash`
2. App calls `/subscription-status`
3. Backend returns `provider: "apple"` and active state
4. App unlocks paid features immediately
5. App shows Apple management and restore actions

### Restore after reinstall

1. User taps "Restore Apple purchases"
2. App calls `restorePurchases()`
3. For each restored purchase, app extracts the signed transaction JWS
4. App calls `/apple-iap/verify` with wallet auth
5. App refreshes `/subscription-status`
6. App unlocks the user and shows Apple management

### `409` from `/apple-iap/verify`

Treat this as a fallback path, not the primary UX:

1. Refresh `/subscription-status`
2. If the account is active on Stripe, switch to Stripe management
3. If the backend reports an Apple token mismatch, refresh state and retry purchase only after the app has the latest `appleIapContext`

## What not to use here

This guide does not recommend:

- `GET /api/mobile/subscription-status`
- `POST /api/mobile/create-portal-session`
- `POST /stripe/create-checkout-session` for free iOS users

The direct authenticated endpoints above are the clearer long-term mobile contract.

## Test checklist

### Free iOS user

- `/subscription-status` returns free state
- `appleIapContext.productIds` is present
- Apple products load
- purchase succeeds
- `/apple-iap/verify` returns Apple entitlement
- app refreshes into `provider: "apple"`

### Existing desktop Stripe subscriber

- `/subscription-status` returns `provider: "stripe"`
- Apple purchase UI is hidden
- paid app unlocks immediately
- Stripe portal opens successfully

### Existing Apple subscriber

- `/subscription-status` returns `provider: "apple"`
- paid app unlocks immediately
- Apple management opens successfully

### Restore flow

- restore purchases succeeds
- restored signed transactions are re-verified
- app unlocks and shows Apple management

### Auth failures

- missing wallet auth on `/subscription-status` shows a recoverable sign-in error
- missing wallet auth on `/apple-iap/verify` shows a recoverable sign-in error
- missing wallet auth on `/stripe/create-portal-session` shows a recoverable sign-in error

### Refresh behavior

- app refreshes state on foreground resume
- app refreshes after purchase and after restore
- app does not keep stale purchase UI after the backend reports a paid provider

## References

- Wallet auth contract: [EXPO_MOBILE_AUTH_GUIDE.md](./EXPO_MOBILE_AUTH_GUIDE.md)
- Backend billing contract: [../STRIPE_BILLING_FRONTEND.md](../STRIPE_BILLING_FRONTEND.md)
- Apple server flow: [APPLE_IAP_SERVER_INTEGRATION.md](./APPLE_IAP_SERVER_INTEGRATION.md)
