# Quick Start Guide - PII Redaction Tests

## TL;DR

```bash
# Run all PII redaction tests
cd /Users/ac-finc/Documents/GitHub/pryv-tee
python tests/run_all_pii_tests.py
```

## What Gets Tested

These tests verify PII redaction on **real receipt data** containing:
- ✉️ Email addresses (hi@cursor.com, alexcarrabre@gmail.com)
- 📞 Phone numbers (+1 831-425-9504)
- 👤 Personal names (Alex Carrabre)
- 🏠 Street addresses (801 West End Avenue, 2 Marina Boulevard)
- 💳 Payment info (Mastercard 1137, receipt #2355-7172)

## Individual Test Commands

### 1. Basic Receipt Redaction Test
Tests PNG and PDF redaction, generates comparison images:

```bash
python tests/test_pii_receipt_redaction.py
```

**Outputs:**
- `test_png_original.png` - Original receipt image
- `test_png_redacted.png` - Redacted version with black rectangles
- `test_pdf_redacted.pdf` - Redacted PDF
- `test_pii_comparison.png` - Side-by-side comparison

### 2. PII Validation Test
Uses OCR to verify PII is actually removed:

```bash
python tests/test_pii_validation.py
```

**What it does:**
- Redacts images/PDFs
- Runs OCR on redacted outputs
- Searches for original PII in extracted text
- ❌ FAILS if any PII leaks through
- ✅ PASSES if all PII properly redacted

### 3. All Tests Together

```bash
python tests/run_all_pii_tests.py
```

## Quick Verification

After running tests, open the generated files to verify visually:

```bash
# macOS
open test_pii_comparison.png
open test_pdf_redacted.pdf

# Linux
xdg-open test_pii_comparison.png
xdg-open test_pdf_redacted.pdf

# Or just navigate to them in Finder/File Explorer
```

## What Success Looks Like

### ✅ Passing Tests

```
🎉 ALL TESTS PASSED!
   PII redaction is working correctly.
```

**Visual verification:**
- Names → Black rectangles
- Emails → Black rectangles
- Phones → Black rectangles
- Addresses → Black rectangles
- Payment info → Black rectangles
- Generic text → Still visible

### ❌ Failing Tests

```
❌ SECURITY FAILURE: 3 PII items leaked!
   The following PII was found in redacted image:
     • alexcarrabre@gmail.com
     • Alex Carrabre
     • 831-425-9504
```

**This means:**
- PII redaction is not working
- Security issue detected
- Fix required before processing sensitive data

## Troubleshooting

### Missing Tesseract

```
❌ CRITICAL ERROR: Core PII redaction dependencies missing: No module named 'pytesseract'
```

**Fix:**
```bash
# macOS
brew install tesseract
pip install pytesseract

# Ubuntu/Debian
sudo apt-get install tesseract-ocr
pip install pytesseract
```

### Missing Presidio

```
❌ CRITICAL ERROR: Core PII redaction dependencies missing: No module named 'presidio_image_redactor'
```

**Fix:**
```bash
pip install presidio-analyzer presidio-image-redactor
python -m spacy download en_core_web_lg
```

### Missing PyMuPDF

```
❌ PDF redaction libraries not available
```

**Fix:**
```bash
pip install PyMuPDF
```

## Test Data Files

- **`../testPII.png`** - Receipt image (1000x1000 PNG)
- **`../testPII.pdf`** - Same receipt as PDF

Both files contain identical PII for consistent testing across formats.

## Non-Interactive Mode

For CI/CD or automated testing:

```bash
# Skip interactive prompts
yes "" | python tests/test_pii_receipt_redaction.py
yes "" | python tests/test_pii_validation.py

# Or redirect stdin
python tests/test_pii_receipt_redaction.py < /dev/null
```

## Expected Test Duration

- **PNG Redaction**: ~2-5 seconds (OCR + Presidio)
- **PDF Redaction**: ~3-8 seconds (text extraction + analysis)
- **OCR Validation**: ~2-4 seconds per image
- **Total Suite**: ~15-30 seconds

## Security Notes

⚠️ **PII redaction is always enforced server-side**

These tests verify that:
1. PII is detected with high accuracy
2. PII is irreversibly removed (black rectangles, not blur)
3. Redaction cannot be bypassed
4. Metadata is scrubbed from PDFs
5. No PII leaks through redacted outputs

If ANY test fails, treat as a CRITICAL SECURITY ISSUE.

## Questions?

See main documentation:
- [docs/IMAGE_PII_REDACTION_README.md](../docs/IMAGE_PII_REDACTION_README.md)
- [docs/PDF_PII_REDACTION_README.md](../docs/PDF_PII_REDACTION_README.md)
- [docs/TESTING_QUICKSTART.md](../docs/TESTING_QUICKSTART.md)

