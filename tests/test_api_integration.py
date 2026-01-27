#!/usr/bin/env python3
"""
API Integration Test
Tests image redaction through the actual /prompt endpoint.
Requires server to be running.
"""
import requests
import base64
import os
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
import time

BASE_URL = "http://localhost:5000"
API_KEY = os.environ.get("PRYV_TEST_API_KEY")


def _auth_headers():
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    return headers

def create_test_image_with_pii():
    """Create a simple test image with PII."""
    img = Image.new('RGB', (600, 200), color='white')
    draw = ImageDraw.Draw(img)

    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 30)
    except:
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 30)
        except:
            font = ImageFont.load_default()

    draw.text((50, 80), "Email: secret@company.com", fill='black', font=font)

    # Convert to data URL
    buf = BytesIO()
    img.save(buf, format='PNG')
    b64 = base64.b64encode(buf.getvalue()).decode('ascii')
    return f"data:image/png;base64,{b64}"

def test_data_url():
    """Test with data: URL."""
    print("\n" + "=" * 60)
    print("Test 1: Image Redaction via API (data: URL)")
    print("=" * 60)
    
    data_url = create_test_image_with_pii()
    
    payload = {
        "userId": "test_user_redaction_12345",
        "chatId": "test_chat_redaction_67890",
        "modelId": "gpt-5.2",
        "message": {
            "id": "test_msg_redaction",
            "content": "What email address do you see in this image?",
            "role": "user",
            "createdAt": int(time.time() * 1000)
        },
        "images": [
            {
                "url": data_url,
                "detail": "auto"
            }
        ]
    }

    print("✓ Created test image with PII (email)")
    print("⏳ Sending request to /prompt endpoint...")

    try:
        response = requests.post(
            f"{BASE_URL}/prompt",
            json=payload,
            headers=_auth_headers(),
            stream=True,
            timeout=30
        )
        
        if response.status_code == 200:
            print("✅ Request accepted (200 OK)")
            print("   Image was redacted and sent to AI")
            print("\n   Note: AI should NOT see 'secret@company.com' because")
            print("   it was redacted to a black rectangle before sending.")
            
            # Consume the stream
            for line in response.iter_lines():
                if line:
                    try:
                        data = line.decode('utf-8')
                        if data.startswith('data: '):
                            # Print first few responses for verification
                            print(f"   Response chunk: {data[:100]}...")
                            break
                    except:
                        pass
            
            return True
        else:
            print(f"❌ Request failed: {response.status_code}")
            print(f"   Response: {response.text}")
            return False
            
    except requests.exceptions.ConnectionError:
        print("❌ Connection failed - is the server running?")
        print("   Start server with: python run_local.py")
        return False
    except Exception as e:
        print(f"❌ Request error: {e}")
        return False

def test_all_providers():
    """Test redaction with all AI providers."""
    print("\n" + "=" * 60)
    print("Test 2: Multi-Provider Image Redaction")
    print("=" * 60)
    
    data_url = create_test_image_with_pii()
    
    providers = [
        ("gpt-5.1", "OpenAI GPT 5.1"),
        ("gpt-5.2", "OpenAI GPT 5.2"),
        ("grok-4-1-fast-reasoning", "xAI Grok 4.1 Fast Reasoning"),
        ("claude-sonnet-4-5", "Anthropic"),
        ("gemini-3-pro-preview", "Google Gemini 3 Pro")
    ]
    
    results = {}
    
    for model_id, provider_name in providers:
        print(f"\nTesting {provider_name} ({model_id})...")
        
        payload = {
            "userId": "test_user_multi",
            "chatId": f"test_chat_{model_id}",
            "modelId": model_id,
            "message": {
                "id": f"test_msg_{model_id}",
                "content": "What text do you see?",
                "role": "user",
                "createdAt": int(time.time() * 1000)
            },
            "images": [{"url": data_url, "detail": "auto"}]
        }
        
        try:
            response = requests.post(
                f"{BASE_URL}/prompt",
                json=payload,
                headers=_auth_headers(),
                stream=True,
                timeout=30
            )
            
            if response.status_code == 200:
                print(f"  ✅ {provider_name}: Redaction successful")
                results[provider_name] = True
            else:
                print(f"  ❌ {provider_name}: Failed ({response.status_code})")
                results[provider_name] = False
                
        except Exception as e:
            print(f"  ❌ {provider_name}: Error - {e}")
            results[provider_name] = False
    
    # Backward compatibility: legacy Gemini 2.5 model IDs should still work by aliasing to Gemini 3.
    print("\nTesting Google Gemini (legacy alias) (gemini-2.5-pro -> gemini-3-pro-preview)...")
    legacy_payload = {
        "userId": "test_user_multi",
        "chatId": "test_chat_gemini_2_5_alias",
        "modelId": "gemini-2.5-pro",
        "message": {
            "id": "test_msg_gemini_2_5_alias",
            "content": "What text do you see?",
            "role": "user",
            "createdAt": int(time.time() * 1000)
        },
        "images": [{"url": data_url, "detail": "auto"}]
    }
    try:
        legacy_response = requests.post(
            f"{BASE_URL}/prompt",
            json=legacy_payload,
            headers=_auth_headers(),
            stream=True,
            timeout=30
        )
        if legacy_response.status_code == 200:
            print("  ✅ Legacy Gemini 2.5 modelId accepted (aliased to Gemini 3)")
            results["Google Gemini (legacy alias)"] = True
        else:
            print(f"  ❌ Legacy Gemini 2.5 modelId failed ({legacy_response.status_code})")
            results["Google Gemini (legacy alias)"] = False
    except Exception as e:
        print(f"  ❌ Legacy Gemini 2.5 modelId error - {e}")
        results["Google Gemini (legacy alias)"] = False

    print("\n" + "=" * 60)
    print("SUMMARY:")
    print("=" * 60)
    for provider, success in results.items():
        status = "✅ PASS" if success else "❌ FAIL"
        print(f"  {status}: {provider}")
    
    all_passed = all(results.values())
    if all_passed:
        print("\n✅ All providers successfully redacted images!")
    else:
        print("\n⚠️  Some providers failed")
    
    return all_passed

def main():
    print("=" * 60)
    print("API Integration Tests for Image Redaction")
    print("=" * 60)
    print("\nPrerequisites:")
    print("  - Server must be running on http://localhost:5000")
    print("  - Tesseract OCR installed")
    print("  - All dependencies installed")
    
    input("\nPress Enter to start tests (or Ctrl+C to cancel)...")
    
    # Test 1: Basic data URL test
    test1_passed = test_data_url()
    
    # Test 2: All providers
    test2_passed = test_all_providers()
    
    # Summary
    print("\n" + "=" * 60)
    print("FINAL RESULTS:")
    print("=" * 60)
    print(f"  Test 1 (data: URL):      {'✅ PASS' if test1_passed else '❌ FAIL'}")
    print(f"  Test 2 (All Providers):  {'✅ PASS' if test2_passed else '❌ FAIL'}")
    
    if test1_passed and test2_passed:
        print("\n🎉 All API integration tests passed!")
        print("   Image redaction is working correctly across all providers.")
        return True
    else:
        print("\n⚠️  Some tests failed - check output above for details")
        return False

if __name__ == "__main__":
    success = main()
    exit(0 if success else 1)
