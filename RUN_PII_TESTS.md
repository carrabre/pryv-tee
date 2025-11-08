# Running PII Redaction Tests

## Quick Test Commands

I've created comprehensive tests for your `testPII.pdf` and `testPII.png` files.

### Run Everything (Recommended)

```bash
python tests/run_all_pii_tests.py
```

### Run Individual Tests

```bash
# Test 1: Basic redaction on receipt images
python tests/test_pii_receipt_redaction.py

# Test 2: Validate that PII is actually removed (OCR-based)
python tests/test_pii_validation.py
```

## What Gets Created

After running the tests, you'll have these files for visual verification:

```
test_png_original.png       # Original receipt (PII visible)
test_png_redacted.png       # Redacted version (PII as black boxes)
test_pii_comparison.png     # Side-by-side comparison
test_pdf_redacted.pdf       # Redacted PDF
```

## Expected Results

### ✅ Success
```
🎉 ALL TESTS PASSED!
   PII redaction is working correctly.

✅ SUCCESS: All PII properly redacted!
   No sensitive information detected in redacted image.
```

### ❌ Failure
```
❌ SECURITY FAILURE: 3 PII items leaked!
   The following PII was found in redacted image:
     • alexcarrabre@gmail.com
     • Alex Carrabre
```

## PII in Test Files

Your test files contain these PII elements:
- **Name**: Alex Carrabre
- **Emails**: alexcarrabre@gmail.com, hi@cursor.com
- **Phone**: +1 831-425-9504
- **Addresses**: 801 West End Avenue (NY), 2 Marina Boulevard (SF)
- **Payment**: Mastercard 1137, Receipt #2355-7172

All should be redacted to black rectangles.

## Files Created

1. **tests/test_pii_receipt_redaction.py** - Main redaction tests
2. **tests/test_pii_validation.py** - OCR-based validation tests
3. **tests/run_all_pii_tests.py** - Master test runner
4. **tests/README.md** - Comprehensive test documentation
5. **tests/QUICKSTART.md** - Quick reference guide

## Next Steps

1. Run the tests: `python tests/run_all_pii_tests.py`
2. Check the output files visually
3. Verify PII is properly redacted (black rectangles)
4. If tests fail, check dependencies (see tests/README.md)

## Need Help?

See detailed documentation in:
- `tests/README.md` - Full test documentation
- `tests/QUICKSTART.md` - Quick reference
- `docs/TESTING_QUICKSTART.md` - General testing guide

