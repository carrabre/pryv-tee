# Testing Apple IAP Error Handling Locally

You can test the improved JWS error handling **locally** without needing App Store Connect or production setup.

## Quick Test (No Server Required)

Run the test script directly:

```bash
# From project root
python scripts/test/test_apple_iap_error_handling.py
```

This will:
- ✅ Test error handling for missing 'kid' field
- ✅ Test error handling for legacy formats (x5c without kid)
- ✅ Verify improved error messages
- ✅ Show troubleshooting checklist in error output

**No setup required** - works with just the Python code!

---

## Test via API Endpoint (Server Running)

If your server is running locally, test the full API flow:

```bash
# Start your server first
# Then run:
python scripts/test/test_apple_iap_error_handling.py --api
```

This will:
- ✅ Send a mock transaction to `/apple-iap/verify`
- ✅ Verify the API returns improved error messages
- ✅ Test the full request/response cycle

---

## Manual Testing with curl

You can also test manually with curl:

```bash
# Create a mock JWS without 'kid' field
# (Use the test script to generate one, or create manually)

curl -X POST http://localhost:5000/apple-iap/verify \
  -H "Content-Type: application/json" \
  -d '{
    "userId": "test_user_12345678901234567890123456789012",
    "signedTransaction": "YOUR_MOCK_JWS_HERE",
    "productId": "pryv.pro",
    "environment": "Sandbox"
  }'
```

Expected response (400 error with detailed message):
```json
{
  "error": "JWS header missing 'kid' (key ID) field. Transaction cannot be verified.\n\nCommon causes:\n1. Products not configured/approved in App Store Connect\n..."
}
```

---

## What Gets Tested

The test script verifies:

1. **Missing 'kid' field detection**
   - Most common error when products aren't configured
   - Improved error message with troubleshooting steps

2. **Legacy format handling (x5c without kid)**
   - Handles restore transactions or old formats
   - Provides appropriate error message

3. **Invalid JWS format**
   - Catches malformed transactions
   - Provides clear error messages

4. **Error message quality**
   - Includes troubleshooting checklist
   - Mentions App Store Connect configuration
   - Suggests common fixes

---

## Expected Output

When you run the test, you should see:

```
🧪 Testing Apple IAP JWS Error Handling

============================================================

1️⃣ Testing: JWS without 'kid' field (most common error)
------------------------------------------------------------
✅ Correctly raised ValueError

Error message:
JWS header missing 'kid' (key ID) field. Transaction cannot be verified.

Common causes:
1. Products not configured/approved in App Store Connect
2. Using StoreKit 1 format instead of StoreKit 2
3. Bundle ID mismatch between app and App Store Connect
...

✅ Error message includes troubleshooting checklist
✅ Error message mentions App Store Connect configuration

2️⃣ Testing: JWS with x5c but no 'kid' (legacy format)
------------------------------------------------------------
✅ Correctly raised ValueError
...

============================================================
✅ All error handling tests passed!
```

---

## Integration with CI/CD

You can add this to your test suite:

```yaml
# Example GitHub Actions
- name: Test Apple IAP Error Handling
  run: python scripts/test/test_apple_iap_error_handling.py
```

Or in pytest:

```python
# tests/test_apple_iap.py
def test_missing_kid_error():
    from scripts.test.test_apple_iap_error_handling import create_mock_jws_without_kid
    from apple_iap import verify_jws_and_decode
    
    mock_jws = create_mock_jws_without_kid()
    
    with pytest.raises(ValueError) as exc_info:
        verify_jws_and_decode(mock_jws, environment="Sandbox")
    
    assert "kid" in str(exc_info.value).lower()
    assert "App Store Connect" in str(exc_info.value)
```

---

## Troubleshooting Test Script

### Import Error
If you get import errors:
```bash
# Make sure you're in the project root
cd /path/to/pryv-tee
python scripts/test/test_apple_iap_error_handling.py
```

### API Connection Error
If `--api` flag fails:
- Make sure your server is running
- Check the server URL (default: `http://localhost:5000`)
- Set `API_BASE_URL` environment variable if different

---

## Next Steps

After testing locally:

1. ✅ Verify error messages are helpful
2. ✅ Test with real Xcode StoreKit Configuration
3. ✅ Test with Apple Sandbox environment
4. ✅ Deploy to staging/production

The improved error handling will help diagnose issues faster in all environments!
