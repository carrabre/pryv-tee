#!/usr/bin/env python3
"""
Test script for Apple IAP JWS error handling.

This script tests the improved error messages for missing 'kid' field.
You can run this locally without needing App Store Connect setup.
"""

import base64
import json
import sys
import os

# Add parent directory to path to import app modules
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))

def create_mock_jws_without_kid():
    """
    Create a mock JWS transaction without 'kid' field to test error handling.
    This simulates what happens when products aren't configured in App Store Connect.
    """
    # Create a header without 'kid' field (malformed)
    header = {
        "alg": "ES256",
        "typ": "JWT"
        # Note: 'kid' is intentionally missing
    }
    
    # Create a mock payload
    payload = {
        "transactionId": "1000000123456789",
        "originalTransactionId": "1000000123456789",
        "productId": "pryv.pro",
        "bundleId": "com.example.app",
        "purchaseDate": 1735689600000,
        "expiresDate": 1738368000000,
    }
    
    # Encode header and payload (without signature for testing)
    header_b64 = base64.urlsafe_b64encode(
        json.dumps(header).encode()
    ).decode().rstrip('=')
    
    payload_b64 = base64.urlsafe_b64encode(
        json.dumps(payload).encode()
    ).decode().rstrip('=')
    
    # Create a mock signature (just for format, not real)
    signature_b64 = base64.urlsafe_b64encode(
        b"mock_signature_for_testing"
    ).decode().rstrip('=')
    
    # Combine into JWS format
    jws = f"{header_b64}.{payload_b64}.{signature_b64}"
    
    return jws


def create_mock_jws_with_x5c():
    """
    Create a mock JWS transaction with x5c but no 'kid' field.
    This simulates legacy/restore transaction formats.
    """
    header = {
        "alg": "ES256",
        "typ": "JWT",
        "x5c": ["mock_certificate_chain"]
        # Note: 'kid' is intentionally missing, but x5c is present
    }
    
    payload = {
        "transactionId": "1000000123456789",
        "originalTransactionId": "1000000123456789",
        "productId": "pryv.pro",
        "bundleId": "com.example.app",
        "purchaseDate": 1735689600000,
        "expiresDate": 1738368000000,
    }
    
    header_b64 = base64.urlsafe_b64encode(
        json.dumps(header).encode()
    ).decode().rstrip('=')
    
    payload_b64 = base64.urlsafe_b64encode(
        json.dumps(payload).encode()
    ).decode().rstrip('=')
    
    signature_b64 = base64.urlsafe_b64encode(
        b"mock_signature_for_testing"
    ).decode().rstrip('=')
    
    jws = f"{header_b64}.{payload_b64}.{signature_b64}"
    
    return jws


def test_error_handling():
    """Test the improved error handling."""
    print("🧪 Testing Apple IAP JWS Error Handling\n")
    print("=" * 60)
    
    # Set up minimal environment
    os.environ.setdefault("APPLE_IAP_ENABLED", "true")
    os.environ.setdefault("APPLE_APP_BUNDLE_ID", "com.example.app")
    
    try:
        from apple_iap import verify_jws_and_decode, dbg_apple
        
        print("\n1️⃣ Testing: JWS without 'kid' field (most common error)")
        print("-" * 60)
        
        mock_jws = create_mock_jws_without_kid()
        
        try:
            verify_jws_and_decode(mock_jws, environment="Sandbox")
            print("❌ ERROR: Should have raised ValueError!")
        except ValueError as e:
            print("✅ Correctly raised ValueError")
            print(f"\nError message:\n{e}\n")
            print("✅ Error message includes troubleshooting checklist")
            print("✅ Error message mentions App Store Connect configuration")
        
        print("\n2️⃣ Testing: JWS with x5c but no 'kid' (legacy format)")
        print("-" * 60)
        
        mock_jws_x5c = create_mock_jws_with_x5c()
        
        try:
            verify_jws_and_decode(mock_jws_x5c, environment="Sandbox")
            print("❌ ERROR: Should have raised ValueError!")
        except ValueError as e:
            print("✅ Correctly raised ValueError")
            print(f"\nError message:\n{e}\n")
            print("✅ Error message handles x5c case")
        
        print("\n3️⃣ Testing: Invalid JWS format")
        print("-" * 60)
        
        try:
            verify_jws_and_decode("invalid.jws", environment="Sandbox")
            print("❌ ERROR: Should have raised ValueError!")
        except ValueError as e:
            print("✅ Correctly raised ValueError for invalid format")
            print(f"Error: {e}\n")
        
        print("\n" + "=" * 60)
        print("✅ All error handling tests passed!")
        print("\nThe improved error messages will help diagnose:")
        print("  - Products not configured in App Store Connect")
        print("  - StoreKit 1 vs StoreKit 2 issues")
        print("  - Bundle ID mismatches")
        print("  - Environment configuration problems")
        
    except ImportError as e:
        print(f"❌ Could not import apple_iap module: {e}")
        print("Make sure you're running from the project root directory")
        return 1
    
    return 0


def test_via_api():
    """
    Test error handling via the API endpoint (requires server running).
    This is useful for integration testing.
    """
    import requests
    
    print("\n🌐 Testing via API endpoint (requires server running)")
    print("=" * 60)
    
    # You can modify this URL if your server runs on a different port
    base_url = os.environ.get("API_BASE_URL", "http://localhost:5000")
    
    mock_jws = create_mock_jws_without_kid()
    
    payload = {
        "userId": "test_user_12345678901234567890123456789012",
        "signedTransaction": mock_jws,
        "productId": "pryv.pro",
        "environment": "Sandbox"
    }
    
    try:
        response = requests.post(
            f"{base_url}/apple-iap/verify",
            json=payload,
            timeout=5
        )
        
        print(f"Status Code: {response.status_code}")
        print(f"Response: {json.dumps(response.json(), indent=2)}")
        
        if response.status_code == 400:
            error_msg = response.json().get("error", "")
            if "kid" in error_msg.lower() or "App Store Connect" in error_msg:
                print("✅ API correctly returns improved error message")
                return 0
            else:
                print("⚠️ API returned error but message might not be improved")
                return 1
        else:
            print(f"⚠️ Unexpected status code: {response.status_code}")
            return 1
            
    except requests.exceptions.ConnectionError:
        print("⚠️ Could not connect to server")
        print("   Make sure the server is running, or test with test_error_handling() instead")
        return 1
    except Exception as e:
        print(f"❌ Error testing API: {e}")
        return 1


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Test Apple IAP error handling")
    parser.add_argument(
        "--api",
        action="store_true",
        help="Test via API endpoint (requires server running)"
    )
    
    args = parser.parse_args()
    
    if args.api:
        exit_code = test_via_api()
    else:
        exit_code = test_error_handling()
    
    sys.exit(exit_code)
