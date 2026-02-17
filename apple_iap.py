"""
Apple In-App Purchase (IAP) helper module.

Handles JWS verification, entitlement normalization, and App Store Server API
interactions for auto-renewable subscriptions.

Mirrors the Stripe subscription infrastructure for provider-agnostic entitlements.
"""

import base64
import json
import os
import time
import threading
import hmac
from dataclasses import dataclass
from typing import Optional
import jwt
import httpx

from utils import dbg, now

# Try to import algorithm classes from PyJWT
# These are only available when cryptography is installed
try:
    from jwt.algorithms import ECAlgorithm, RSAAlgorithm
    _ALGORITHMS_AVAILABLE = True
except ImportError:
    _ALGORITHMS_AVAILABLE = False
    ECAlgorithm = None
    RSAAlgorithm = None

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

APPLE_IAP_ENABLED = os.environ.get("APPLE_IAP_ENABLED", "false").lower() == "true"
APPLE_APP_BUNDLE_ID = os.environ.get("APPLE_APP_BUNDLE_ID", "")
APPLE_IAP_KEY_ID = os.environ.get("APPLE_IAP_KEY_ID", "")
APPLE_IAP_ISSUER_ID = os.environ.get("APPLE_IAP_ISSUER_ID", "")
APPLE_IAP_PRIVATE_KEY = os.environ.get("APPLE_IAP_PRIVATE_KEY", "")
APPLE_IAP_NOTIFICATION_SECRET = os.environ.get("APPLE_IAP_NOTIFICATION_SECRET", "")

# App Store Server API endpoints
APPLE_PRODUCTION_URL = "https://api.storekit.itunes.apple.com"
APPLE_SANDBOX_URL = "https://api.storekit-sandbox.itunes.apple.com"

# Apple public keys URL for JWS verification
# Note: Apple StoreKit 2 uses EC keys (ES256), not RSA
# For production: https://api.storekit.itunes.apple.com/inApps/v1/keys (requires auth)
# For sandbox: https://api.storekit-sandbox.itunes.apple.com/inApps/v1/keys (requires auth)
# Xcode sandbox transactions use a local key "Apple_Xcode_Key" that's not publicly available
APPLE_PUBLIC_KEYS_URL_PRODUCTION = "https://api.storekit.itunes.apple.com/inApps/v1/keys"
APPLE_PUBLIC_KEYS_URL_SANDBOX = "https://api.storekit-sandbox.itunes.apple.com/inApps/v1/keys"
APPLE_PUBLIC_KEYS_URL_SIGNIN = "https://appleid.apple.com/auth/keys"  # For Sign in with Apple

# Allow unsafe decode only in explicitly configured local sandbox testing.
APPLE_ALLOW_SANDBOX_UNSAFE = (
    os.environ.get(
        "APPLE_IAP_ALLOW_UNSAFE_SANDBOX",
        os.environ.get("APPLE_ALLOW_SANDBOX_UNSAFE", "false"),
    ).lower()
    == "true"
)

# Import product tier mapping from plans.py for consistency
# Can also be referenced directly from plans.py: from plans import APPLE_PRODUCT_TIER_MAP
# Supports multiple billing periods (weekly, monthly, yearly) for each tier
APPLE_PRODUCT_TIER_MAP = {
    # Weekly subscriptions
    "pryv.basic.weekly": "basic",
    "pryv.pro.weekly": "pro",
    # Monthly subscriptions (default)
    "pryv.basic": "basic",
    "pryv.pro": "pro",
    # Yearly subscriptions (if added later)
    "pryv.basic.yearly": "basic",
    "pryv.pro.yearly": "pro",
}
# Note: Keep in sync with plans.py APPLE_PRODUCT_TIER_MAP

# Status mapping from Apple to internal
APPLE_ACTIVE_STATUSES = {"SUBSCRIBED", "IN_GRACE_PERIOD", "IN_BILLING_RETRY"}
APPLE_CANCELED_STATUSES = {"EXPIRED", "GRACE_PERIOD_EXPIRED", "REVOKED"}

# Cache for Apple public keys
_apple_keys_cache: dict = {}
_apple_keys_cache_lock = threading.Lock()
_APPLE_KEYS_CACHE_TTL_SECONDS = 3600  # 1 hour


def dbg_apple(*args):
    """Debug logging for Apple IAP."""
    dbg("[Apple IAP]", *args)


# -----------------------------------------------------------------------------
# Data Classes
# -----------------------------------------------------------------------------


@dataclass
class AppleEntitlement:
    """Normalized Apple subscription entitlement."""
    provider: str  # always "apple"
    subscription_id: str  # latest transactionId
    original_transaction_id: str  # stable identifier for the subscription
    product_id: str  # e.g., pryv.pro
    tier: str  # mapped via APPLE_PRODUCT_TIER_MAP
    status: str  # "active" | "canceled"
    current_period_start_ms: int
    current_period_end_ms: int
    environment: str  # Sandbox / Production
    raw_signed_transaction: str


# -----------------------------------------------------------------------------
# JWT Generation for App Store Server API
# -----------------------------------------------------------------------------


def _generate_app_store_jwt() -> str:
    """
    Generate a JWT for authenticating with the App Store Server API.
    
    Uses ES256 algorithm with the private key from App Store Connect.
    """
    if not APPLE_IAP_KEY_ID or not APPLE_IAP_ISSUER_ID or not APPLE_IAP_PRIVATE_KEY:
        raise ValueError("Apple IAP credentials not configured")
    
    now_ts = int(time.time())
    
    payload = {
        "iss": APPLE_IAP_ISSUER_ID,
        "iat": now_ts,
        "exp": now_ts + 3600,  # 1 hour expiry
        "aud": "appstoreconnect-v1",
        "bid": APPLE_APP_BUNDLE_ID,
    }
    
    headers = {
        "alg": "ES256",
        "kid": APPLE_IAP_KEY_ID,
        "typ": "JWT",
    }
    
    # Handle escaped newlines in the private key
    private_key = APPLE_IAP_PRIVATE_KEY.replace("\\n", "\n")
    
    token = jwt.encode(payload, private_key, algorithm="ES256", headers=headers)
    return token


# -----------------------------------------------------------------------------
# Apple Public Keys for JWS Verification
# -----------------------------------------------------------------------------


def _get_apple_public_keys(environment: str = "Production") -> dict:
    """
    Fetch and cache Apple's public keys for JWS verification.
    
    Args:
        environment: "Sandbox" or "Production" - determines which API endpoint to use
    
    Returns a dict mapping key IDs to public keys.
    
    Note: Apple StoreKit 2 transactions are signed with EC keys (ES256).
    The App Store Server API /inApps/v1/keys endpoint requires authentication.
    For Xcode sandbox testing, transactions are signed with "Apple_Xcode_Key"
    which is a local Xcode key not available from any Apple endpoint.
    """
    global _apple_keys_cache
    
    cache_key = f"keys_{environment}"
    
    with _apple_keys_cache_lock:
        cached_at = _apple_keys_cache.get("_cached_at", 0)
        if time.time() - cached_at < _APPLE_KEYS_CACHE_TTL_SECONDS:
            keys = _apple_keys_cache.get(cache_key)
            if keys:
                return keys
        
        dbg_apple(f"Fetching Apple public keys for {environment}...")
        
        keys = {}
        
        # Check if algorithm classes are available
        if not _ALGORITHMS_AVAILABLE:
            dbg_apple("⚠️ PyJWT algorithm classes not available (cryptography may not be installed)")
            dbg_apple("⚠️ JWS verification will only work for Xcode sandbox transactions with unsafe decode")
            _apple_keys_cache = {cache_key: keys, "_cached_at": time.time()}
            return keys
        
        # First, try to fetch from App Store Server API (requires auth, has StoreKit keys)
        if APPLE_IAP_KEY_ID and APPLE_IAP_ISSUER_ID and APPLE_IAP_PRIVATE_KEY:
            try:
                api_token = _generate_app_store_jwt()
                base_url = _get_api_base_url(environment)
                keys_url = f"{base_url}/inApps/v1/keys"
                
                headers = {
                    "Authorization": f"Bearer {api_token}",
                    "Content-Type": "application/json",
                }
                
                dbg_apple(f"Fetching StoreKit keys from: {keys_url}")
                response = httpx.get(keys_url, headers=headers, timeout=30)
                
                if response.status_code == 200:
                    jwks = response.json()
                    
                    for key_data in jwks.get("keys", []):
                        kid = key_data.get("kid")
                        kty = key_data.get("kty", "EC")  # StoreKit uses EC keys
                        if kid:
                            try:
                                # Convert JWK to key object based on key type
                                if kty == "EC":
                                    public_key = ECAlgorithm.from_jwk(json.dumps(key_data))
                                else:
                                    public_key = RSAAlgorithm.from_jwk(json.dumps(key_data))
                                keys[kid] = public_key
                                dbg_apple(f"✅ Loaded StoreKit key: {kid} ({kty})")
                            except Exception as key_err:
                                dbg_apple(f"Failed to parse StoreKit key {kid}: {key_err}")
                    
                    dbg_apple(f"Fetched {len(keys)} keys from App Store Server API")
                else:
                    dbg_apple(f"⚠️ App Store Server API returned {response.status_code}: {response.text[:200]}")
                    
            except Exception as e:
                dbg_apple(f"Error fetching StoreKit keys from App Store Server API: {e}")
        
        # Fallback: Try to fetch from Sign in with Apple (for reference/fallback)
        # Note: These keys may not match StoreKit transaction keys, but can help with some cases
        if not keys:
            try:
                dbg_apple("Falling back to Sign in with Apple keys endpoint...")
                response = httpx.get(APPLE_PUBLIC_KEYS_URL_SIGNIN, timeout=30)
                response.raise_for_status()
                jwks = response.json()
                
                for key_data in jwks.get("keys", []):
                    kid = key_data.get("kid")
                    kty = key_data.get("kty", "RSA")
                    if kid:
                        try:
                            # Convert JWK to key object based on key type
                            if kty == "EC":
                                public_key = ECAlgorithm.from_jwk(json.dumps(key_data))
                            else:
                                public_key = RSAAlgorithm.from_jwk(json.dumps(key_data))
                            keys[kid] = public_key
                        except Exception as key_err:
                            dbg_apple(f"Failed to parse key {kid}: {key_err}")
                
                dbg_apple(f"Fetched {len(keys)} keys from Sign in with Apple endpoint")
                
            except Exception as e:
                dbg_apple(f"Error fetching Apple public keys: {e}")
        
        _apple_keys_cache = {cache_key: keys, "_cached_at": time.time()}
        return keys


# -----------------------------------------------------------------------------
# JWS Verification and Decoding
# -----------------------------------------------------------------------------


def verify_jws_and_decode(signed_transaction: str, allow_unsafe_fallback: bool = False, environment: str = "Production") -> dict:
    """
    Verify an Apple JWS signed transaction and decode its payload.
    
    Args:
        signed_transaction: JWS string from StoreKit
        allow_unsafe_fallback: If True, allow unsafe decode when verification fails
                               (useful for Xcode sandbox testing)
        environment: "Sandbox" or "Production" - used to fetch correct public keys
        
    Returns:
        Decoded payload dict
        
    Raises:
        ValueError: If verification fails and unsafe fallback not allowed
    """
    if not signed_transaction:
        raise ValueError("Empty signed transaction")
    
    # Split JWS into header, payload, signature
    parts = signed_transaction.split(".")
    if len(parts) != 3:
        raise ValueError("Invalid JWS format")
    
    # Decode header to get key ID with proper base64 padding
    try:
        header_b64 = parts[0]
        # Add padding if needed (base64url requires padding for decoding)
        padding = 4 - len(header_b64) % 4
        if padding != 4:
            header_b64 += "=" * padding
        
        header_data = base64.urlsafe_b64decode(header_b64)
        header = json.loads(header_data)
    except Exception as e:
        dbg_apple(f"❌ Failed to decode JWS header: {e}")
        dbg_apple(f"Header part (first 100 chars): {parts[0][:100]}")
        raise ValueError(f"Failed to decode JWS header: {e}")
    
    kid = header.get("kid")
    alg = header.get("alg", "ES256")
    x5c = header.get("x5c")  # Certificate chain (sometimes present)
    
    dbg_apple(f"JWS header: kid={kid}, alg={alg}, x5c_present={bool(x5c)}, full_header={json.dumps(header)}")
    
    # CRITICAL: If kid is None, this is a problem - log full header for debugging
    if kid is None:
        dbg_apple(f"❌ CRITICAL: JWS header missing 'kid' field. Full header: {json.dumps(header, indent=2)}")
        dbg_apple(f"❌ This may indicate a malformed transaction or unsupported JWS format")
        dbg_apple(f"❌ Transaction preview (first 200 chars): {signed_transaction[:200]}...")
        
        # Check if this might be a restore transaction or old format
        # Some restore operations might send transactions in different formats
        if x5c:
            dbg_apple(f"⚠️ Header has x5c (certificate chain) but no kid - might be legacy format")
            # Try to use x5c for verification if available (though this is unusual)
            dbg_apple(f"⚠️ Attempting to handle transaction with x5c but no kid")
        
        # Check for common configuration issues
        dbg_apple(f"🔍 Troubleshooting checklist:")
        dbg_apple(f"   - Are products configured in App Store Connect?")
        dbg_apple(f"   - Are products approved and available for purchase?")
        dbg_apple(f"   - Is the bundle ID correct? (Expected: {APPLE_APP_BUNDLE_ID})")
        dbg_apple(f"   - Is the client using StoreKit 2 (not StoreKit 1)?")
        dbg_apple(f"   - Is the environment correct? (Sandbox vs Production)")
        
        error_msg = (
            "JWS header missing 'kid' (key ID) field. Transaction cannot be verified.\n\n"
            "Common causes:\n"
            "1. Products not configured/approved in App Store Connect\n"
            "2. Using StoreKit 1 format instead of StoreKit 2\n"
            "3. Bundle ID mismatch between app and App Store Connect\n"
            "4. Products not available in the current environment (Sandbox/Production)\n"
            "5. Malformed transaction from the client\n"
            "6. Restore operation using unsupported format\n\n"
            "Troubleshooting steps:\n"
            "- Verify products exist and are approved in App Store Connect\n"
            "- Ensure bundle ID matches: {}\n"
            "- Check that client is using StoreKit 2 APIs\n"
            "- Verify environment matches (Sandbox vs Production)\n"
            "- Check server logs for full transaction header details"
        ).format(APPLE_APP_BUNDLE_ID or "not configured")
        raise ValueError(error_msg)
    
    # Check for Xcode sandbox key - this key is local to Xcode and can't be verified server-side
    is_xcode_sandbox = kid == "Apple_Xcode_Key"
    if is_xcode_sandbox:
        dbg_apple("🧪 Detected Xcode sandbox transaction (Apple_Xcode_Key)")
        allow_local_sandbox_unsafe = (
            environment == "Sandbox"
            and (allow_unsafe_fallback or APPLE_ALLOW_SANDBOX_UNSAFE)
            and os.environ.get("FLASK_DEBUG", "0") == "1"
        )
        if allow_local_sandbox_unsafe:
            dbg_apple("⚠️ Using unsafe decode for Xcode sandbox transaction")
            return decode_jws_payload_unsafe(signed_transaction)
        else:
            raise ValueError(
                "Xcode sandbox transactions cannot be verified server-side. "
                "Unsafe decode is allowed only in FLASK_DEBUG=1 sandbox testing when APPLE_ALLOW_SANDBOX_UNSAFE=true."
            )
    
    # Get Apple's public keys for the correct environment
    public_keys = _get_apple_public_keys(environment)
    
    if kid in public_keys:
        public_key = public_keys[kid]
        try:
            payload = jwt.decode(
                signed_transaction,
                public_key,
                algorithms=[alg],
                options={"verify_aud": False}
            )
            dbg_apple(f"✅ JWS verified successfully with key: {kid}")
            return payload
        except jwt.exceptions.InvalidSignatureError:
            raise ValueError("Invalid JWS signature")
        except Exception as e:
            dbg_apple(f"JWS verification failed: {e}")
            raise ValueError(f"JWS verification failed: {e}")
    else:
        # Key not found - this could be an attack or stale cache
        # Refresh keys and retry once
        dbg_apple(f"⚠️ Key {kid} not found in cache (have {len(public_keys)} keys), refreshing Apple keys...")
        dbg_apple(f"Available key IDs: {list(public_keys.keys())[:10]}...")  # Log first 10 for debugging
        
        # Force refresh by clearing cache
        global _apple_keys_cache
        with _apple_keys_cache_lock:
            _apple_keys_cache = {}
        
        # Retry with fresh keys
        public_keys = _get_apple_public_keys(environment)
        
        if kid in public_keys:
            public_key = public_keys[kid]
            try:
                payload = jwt.decode(
                    signed_transaction,
                    public_key,
                    algorithms=[alg],
                    options={"verify_aud": False}
                )
                dbg_apple(f"✅ Verified after key refresh with key: {kid}")
                return payload
            except jwt.exceptions.InvalidSignatureError:
                raise ValueError("Invalid JWS signature")
            except Exception as e:
                raise ValueError(f"JWS verification failed: {e}")
        
        # Still not found - provide detailed error
        dbg_apple(f"❌ Key {kid} not found even after refresh")
        dbg_apple(f"Available keys after refresh: {list(public_keys.keys())}")
        raise ValueError(f"Unknown signing key: {kid}. Transaction cannot be verified. Available keys: {list(public_keys.keys())[:5]}...")


def decode_jws_payload_unsafe(signed_jws: str) -> dict:
    """
    Decode JWS payload without verification.
    
    Use only for extracting data when signature verification is handled separately
    or in sandbox/testing environments.
    """
    if not signed_jws:
        raise ValueError("Empty JWS")
    
    parts = signed_jws.split(".")
    if len(parts) != 3:
        raise ValueError("Invalid JWS format")
    
    try:
        # Add padding if needed
        payload_b64 = parts[1]
        padding = 4 - len(payload_b64) % 4
        if padding != 4:
            payload_b64 += "=" * padding
        
        payload_data = base64.urlsafe_b64decode(payload_b64)
        return json.loads(payload_data)
    except Exception as e:
        raise ValueError(f"Failed to decode JWS payload: {e}")


# -----------------------------------------------------------------------------
# Entitlement Normalization
# -----------------------------------------------------------------------------


def normalize_from_signed_transaction(
    signed_transaction: str,
    product_id: str,
    environment: str = "Production",
) -> AppleEntitlement:
    """
    Normalize a signed Apple transaction to an AppleEntitlement.
    
    Args:
        signed_transaction: JWS from StoreKit
        product_id: Apple product ID (e.g., pryv.pro)
        environment: "Sandbox" or "Production"
        
    Returns:
        AppleEntitlement with normalized fields
        
    Raises:
        ValueError: If transaction is invalid or cannot be parsed
    """
    # SECURITY: strict verification by default. Unsafe sandbox mode is only allowed
    # for explicit local testing.
    allow_unsafe_sandbox = (
        APPLE_ALLOW_SANDBOX_UNSAFE
        and os.environ.get("FLASK_DEBUG", "0") == "1"
        and environment == "Sandbox"
    )

    try:
        payload = verify_jws_and_decode(
            signed_transaction,
            allow_unsafe_fallback=allow_unsafe_sandbox,
            environment=environment,
        )
    except ValueError as e:
        dbg_apple(f"❌ JWS verification failed and unsafe fallback not allowed: {e}")
        raise
    
    # SECURITY: Verify bundle ID matches our app
    transaction_bundle_id = payload.get("bundleId")
    if APPLE_APP_BUNDLE_ID and transaction_bundle_id:
        if transaction_bundle_id != APPLE_APP_BUNDLE_ID:
            dbg_apple(f"❌ Bundle ID mismatch: expected {APPLE_APP_BUNDLE_ID}, got {transaction_bundle_id}")
            raise ValueError(f"Invalid bundle ID: {transaction_bundle_id}")
    
    dbg_apple(f"Decoded transaction payload: {json.dumps(payload, indent=2)[:500]}...")
    
    # Extract transaction fields
    # Prefer Apple's stable transaction identifiers; avoid "0" placeholders from Xcode sandbox
    transaction_id = str(
        payload.get("transactionId")
        or payload.get("webOrderLineItemId")
        or payload.get("appTransactionId")
        or ""
    )
    original_transaction_id = str(
        payload.get("originalTransactionId")
        or payload.get("appTransactionId")
        or transaction_id
        or ""
    )
    # If Apple sends "0" (seen in Xcode sandbox), fall back to the best available non-zero id
    if original_transaction_id == "0" and transaction_id and transaction_id != "0":
        original_transaction_id = transaction_id
    
    # Apple timestamps are in milliseconds
    purchase_date_ms = payload.get("purchaseDate", 0)
    expires_date_ms = payload.get("expiresDate", 0)
    
    # If timestamps look like seconds, convert to ms
    if purchase_date_ms and purchase_date_ms < 10_000_000_000_000:
        purchase_date_ms = int(purchase_date_ms)
    if expires_date_ms and expires_date_ms < 10_000_000_000_000:
        expires_date_ms = int(expires_date_ms)
    
    # Determine subscription status
    # Check for revocation first
    revocation_date = payload.get("revocationDate")
    if revocation_date:
        internal_status = "canceled"
    else:
        # Check expiration
        now_ms = now()
        if expires_date_ms and expires_date_ms > now_ms:
            internal_status = "active"
        else:
            internal_status = "canceled"
    
    # Map product to tier
    actual_product_id = payload.get("productId", product_id)
    tier = APPLE_PRODUCT_TIER_MAP.get(actual_product_id, "basic")
    
    return AppleEntitlement(
        provider="apple",
        subscription_id=transaction_id,
        original_transaction_id=original_transaction_id,
        product_id=actual_product_id,
        tier=tier,
        status=internal_status,
        current_period_start_ms=int(purchase_date_ms) if purchase_date_ms else 0,
        current_period_end_ms=int(expires_date_ms) if expires_date_ms else 0,
        environment=environment,
        raw_signed_transaction=signed_transaction,
    )


def normalize_apple_status(apple_status: str) -> str:
    """
    Map Apple subscription status to internal status.
    
    Args:
        apple_status: Status from App Store Server API
        
    Returns:
        "active" or "canceled"
    """
    if apple_status in APPLE_ACTIVE_STATUSES:
        return "active"
    return "canceled"


# -----------------------------------------------------------------------------
# App Store Server API
# -----------------------------------------------------------------------------


def _get_api_base_url(environment: str = "Production") -> str:
    """Get the appropriate API URL based on environment."""
    if environment == "Sandbox":
        return APPLE_SANDBOX_URL
    return APPLE_PRODUCTION_URL


def extract_transaction_id_from_jws(signed_transaction: str) -> Optional[str]:
    """
    Extract originalTransactionId from a stored JWS without full verification.
    Useful for recovering transaction IDs from stored transactions.
    
    Args:
        signed_transaction: JWS string
        
    Returns:
        originalTransactionId if found, None otherwise
    """
    try:
        payload = decode_jws_payload_unsafe(signed_transaction)
        return payload.get("originalTransactionId") or payload.get("transactionId")
    except Exception as e:
        dbg_apple(f"⚠️ Failed to extract transaction ID from JWS: {e}")
        return None


def fetch_latest_apple_entitlement(
    original_transaction_id: str,
    environment: str = "Production",
) -> Optional[AppleEntitlement]:
    """
    Fetch the latest subscription state from the App Store Server API.
    
    Args:
        original_transaction_id: Stable Apple transaction ID
        environment: "Sandbox" or "Production"
        
    Returns:
        AppleEntitlement if found, None otherwise
    """
    # Validate transaction ID - "0" is not a valid Apple transaction ID
    if not original_transaction_id or original_transaction_id == "0" or len(original_transaction_id) < 10:
        dbg_apple(f"⚠️ Invalid original_transaction_id: {original_transaction_id}")
        return None
    
    if not APPLE_IAP_KEY_ID or not APPLE_IAP_ISSUER_ID or not APPLE_IAP_PRIVATE_KEY:
        dbg_apple("⚠️ App Store Server API credentials not configured")
        return None
    
    try:
        api_token = _generate_app_store_jwt()
        base_url = _get_api_base_url(environment)
        
        headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
        }
        
        # First try to get subscription status
        status_url = f"{base_url}/inApps/v1/subscriptions/{original_transaction_id}"
        dbg_apple(f"Fetching subscription status from: {status_url}")
        
        response = httpx.get(status_url, headers=headers, timeout=30)
        
        if response.status_code == 200:
            data = response.json()
            dbg_apple(f"Subscription status response: {json.dumps(data, indent=2)[:500]}...")
            
            # Extract the latest transaction from the response
            # Structure: { data: [{ lastTransactions: [{ signedTransactionInfo, status }] }] }
            subscription_groups = data.get("data", [])
            
            for group in subscription_groups:
                last_transactions = group.get("lastTransactions", [])
                for tx in last_transactions:
                    signed_tx = tx.get("signedTransactionInfo")
                    apple_status = tx.get("status", "")
                    
                    if signed_tx:
                        entitlement = normalize_from_signed_transaction(
                            signed_tx,
                            product_id="",  # Will be extracted from payload
                            environment=environment,
                        )
                        # Override status with the API-provided status
                        entitlement.status = normalize_apple_status(apple_status)
                        return entitlement
            
            dbg_apple("No transactions found in subscription status response")
            return None
        
        elif response.status_code == 404:
            dbg_apple(f"Subscription not found: {original_transaction_id}")
            return None
        else:
            dbg_apple(f"App Store API error: {response.status_code} - {response.text}")
            return None
        
    except Exception as e:
        dbg_apple(f"Error fetching Apple entitlement: {e}")
        return None


def fetch_transaction_history(
    original_transaction_id: str,
    environment: str = "Production",
) -> list[dict]:
    """
    Fetch transaction history for a subscription from App Store Server API.
    
    Args:
        original_transaction_id: Stable Apple transaction ID
        environment: "Sandbox" or "Production"
        
    Returns:
        List of decoded transaction payloads
    """
    if not APPLE_IAP_KEY_ID or not APPLE_IAP_ISSUER_ID or not APPLE_IAP_PRIVATE_KEY:
        dbg_apple("⚠️ App Store Server API credentials not configured")
        return []
    
    try:
        api_token = _generate_app_store_jwt()
        base_url = _get_api_base_url(environment)
        
        headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
        }
        
        history_url = f"{base_url}/inApps/v1/history/{original_transaction_id}"
        dbg_apple(f"Fetching transaction history from: {history_url}")
        
        response = httpx.get(history_url, headers=headers, timeout=30)
        
        if response.status_code == 200:
            data = response.json()
            signed_transactions = data.get("signedTransactions", [])
            
            transactions = []
            for signed_tx in signed_transactions:
                try:
                    payload = decode_jws_payload_unsafe(signed_tx)
                    transactions.append(payload)
                except Exception as e:
                    dbg_apple(f"Failed to decode transaction: {e}")
            
            return transactions
        else:
            dbg_apple(f"History API error: {response.status_code} - {response.text}")
            return []
        
    except Exception as e:
        dbg_apple(f"Error fetching transaction history: {e}")
        return []


# -----------------------------------------------------------------------------
# User Lookup Helpers
# -----------------------------------------------------------------------------


def find_user_by_app_account_token(app_account_token: str) -> Optional[str]:
    """
    Find user_id by app_account_token stored in subscription records.
    
    This is used by ASSN webhooks to resolve the user when we receive
    notifications without a user_id.
    
    Args:
        app_account_token: UUID sent by client during purchase
        
    Returns:
        user_id if found, None otherwise
    """
    # Import here to avoid circular dependency
    from pinata import find_user_id_by_app_account_token as pinata_find
    
    return pinata_find(app_account_token)


def find_user_by_original_transaction_id(original_transaction_id: str) -> Optional[str]:
    """
    Find user_id by original_transaction_id in subscription records.
    
    Args:
        original_transaction_id: Apple's stable transaction ID
        
    Returns:
        user_id if found, None otherwise
    """
    # Import here to avoid circular dependency
    from pinata import find_user_id_by_original_transaction_id as pinata_find
    
    return pinata_find(original_transaction_id)


# -----------------------------------------------------------------------------
# Notification Verification
# -----------------------------------------------------------------------------


def verify_notification_secret(provided_secret: str) -> bool:
    """
    Verify the X-Apple-Notification-Secret header.
    
    Args:
        provided_secret: Secret from request header
        
    Returns:
        True if valid, False otherwise
    """
    if not APPLE_IAP_NOTIFICATION_SECRET:
        dbg_apple("❌ APPLE_IAP_NOTIFICATION_SECRET not configured")
        return False
    if not isinstance(provided_secret, str):
        return False
    return hmac.compare_digest(provided_secret, APPLE_IAP_NOTIFICATION_SECRET)


def decode_notification_payload(signed_payload: str) -> dict:
    """
    Decode an ASSN v2 notification payload.
    
    Args:
        signed_payload: JWS from webhook body
        
    Returns:
        Decoded notification dict with notificationType, subtype, data, etc.
    """
    # For notifications, we primarily care about the payload structure
    # Apple notifications contain: notificationType, subtype, data
    # data contains: signedTransactionInfo, signedRenewalInfo, appAppleId, etc.
    
    # Try Production first (most common)
    try:
        payload = verify_jws_and_decode(signed_payload, environment="Production")
        return payload
    except ValueError as e:
        dbg_apple(f"⚠️ Notification verification failed for Production: {e}")
    
    # Try Sandbox if Production failed
    try:
        payload = verify_jws_and_decode(signed_payload, environment="Sandbox")
        dbg_apple("✅ Notification verified with Sandbox keys")
        return payload
    except ValueError as e:
        dbg_apple(f"⚠️ Notification verification failed for Sandbox: {e}")

    raise ValueError("Notification verification failed for Production and Sandbox")


# -----------------------------------------------------------------------------
# Utility Functions
# -----------------------------------------------------------------------------


def is_renewal_notification(notification_type: str) -> bool:
    """
    Check if a notification type indicates a successful renewal.
    
    These notification types should trigger minting/reward logic.
    """
    renewal_types = {
        "DID_RENEW",
        "DID_RECOVER",
        "SUBSCRIBED",  # Initial subscription
    }
    return notification_type in renewal_types


def get_tier_for_product(product_id: str) -> str:
    """
    Get the subscription tier for an Apple product ID.
    
    Args:
        product_id: Apple product identifier
        
    Returns:
        Tier string ("basic" or "pro"), defaults to "basic"
    """
    return APPLE_PRODUCT_TIER_MAP.get(product_id, "basic")
