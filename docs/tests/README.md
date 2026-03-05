# PII Redaction Tests

This directory contains comprehensive tests for PII (Personally Identifiable Information) redaction functionality.

## Test Files

### Core Functionality Tests

- **`test_basic_redaction.py`** - Basic image redaction with synthetic PII
- **`test_api_integration.py`** - API endpoint tests (requires server running)
- **`test_performance.py`** - Performance benchmarks
- **`test_visual_comparison.py`** - Visual comparison generation

### Receipt Redaction Tests (Real PII Data)

- **`test_pii_receipt_redaction.py`** - Tests redaction on `testPII.png` and `testPII.pdf`
  - Redacts real receipt containing names, emails, addresses, phone numbers, payment info
  - Generates before/after comparison images
  - Outputs test_png_original.png, test_png_redacted.png, test_pdf_redacted.pdf

- **`test_pii_validation.py`** - Advanced validation using OCR
  - Extracts text from redacted images/PDFs using OCR
  - Verifies that PII is actually removed (not just processed)
  - Checks for PII leaks in redacted outputs
  - Validates metadata scrubbing

### Master Test Runner

- **`run_all_pii_tests.py`** - Runs all PII tests in sequence
  - Comprehensive test suite
  - Summary report at the end

## Running Tests

### Individual Tests

```bash
# Basic redaction test
python tests/test_basic_redaction.py

# Receipt redaction test
python tests/test_pii_receipt_redaction.py

# PII validation test (OCR-based verification)
python tests/test_pii_validation.py

# API integration test (requires server running)
python tests/test_api_integration.py
```

### Run All Tests

```bash
# Run the complete test suite
python tests/run_all_pii_tests.py
```

## Prerequisites

### Required Dependencies

```bash
# Core redaction libraries
pip install presidio-analyzer presidio-image-redactor
pip install spacy pytesseract pillow PyMuPDF

# Download spaCy language model
python -m spacy download en_core_web_lg

# Install Tesseract OCR
# macOS:
brew install tesseract

# Ubuntu/Debian:
sudo apt-get install tesseract-ocr

# Windows:
# Download from: https://github.com/UB-Mannheim/tesseract/wiki
```

### Optional (Enhanced Features)

```bash
# Face detection and blurring
pip install opencv-python face_recognition
```

## Test Data

The tests use real receipt data from:
- **`testPII.png`** - Receipt image containing multiple PII types
- **`testPII.pdf`** - Same receipt in PDF format

### PII Contained in Test Files

- **Names**: Alex Carrabre
- **Emails**: hi@cursor.com, alexcarrabre@gmail.com
- **Phone**: +1 831-425-9504
- **Addresses**: 
  - 801 West End Avenue, New York, NY 10025
  - 2 Marina Boulevard, San Francisco, CA 94123
- **Payment**: Mastercard ending in 1137
- **Receipt Number**: 2355-7172

## Expected Behavior

### Image Redaction (`redact_base64_image`)

1. **OCR Text Extraction**: Tesseract extracts all visible text
2. **PII Detection**: Presidio identifies PII entities
3. **Black Rectangle Masking**: PII replaced with black rectangles
4. **Face Blurring** (if opencv installed): Faces detected and blurred
5. **Output**: PNG with irreversibly redacted PII

### PDF Redaction (`redact_pdf_base64`)

1. **Text Layer Analysis**: Extracts text with bounding boxes
2. **PII Detection**: Presidio analyzes each line
3. **Redaction Annotations**: Adds redaction marks to PDF
4. **Content Removal**: Applies redactions (truly removes text)
5. **Security Scrubbing**: Removes metadata, embedded files, JavaScript
6. **Output**: Secure PDF with redacted content

## Validation Tests

The `test_pii_validation.py` script uses OCR to verify redaction quality:

1. Redacts the test images/PDFs
2. Runs OCR on the redacted outputs
3. Searches for original PII in the extracted text
4. **PASSES** if no PII is found
5. **FAILS** if any PII leaks through

This ensures that redaction actually removes PII, not just processes it.

## Manual Verification

After running tests, manually inspect the generated files:

```
test_png_original.png      # Original receipt (PII visible)
test_png_redacted.png      # Redacted receipt (PII as black rectangles)
test_pii_comparison.png    # Side-by-side comparison
test_pdf_redacted.pdf      # Redacted PDF
```

Open these files and verify:
- ✅ Names are black rectangles
- ✅ Email addresses are black rectangles
- ✅ Phone numbers are black rectangles
- ✅ Street addresses are black rectangles
- ✅ Payment info is black rectangles
- ✅ Non-PII text remains visible

## Security Notes

⚠️ **PII redaction is server-side by default** on `/prompt` and `/v1/*` flows.

- Request-level overrides exist for trusted callers (`skipPiiRedaction` and legacy `noPiiRedaction`)
- Image preprocessing can be toggled with `PII_IMAGE_REDACTION` and fail-open fallback `PII_IMAGE_FAIL_OPEN=1`
- If core redaction libraries are missing, requests fail closed by default
- Black rectangles provide irreversible pixel-level removal
- Metadata and hidden content are scrubbed from PDFs

## Troubleshooting

### "Tesseract not found"
Install Tesseract OCR for your platform (see Prerequisites above)

### "SpaCy model not found"
Download the English model: `python -m spacy download en_core_web_lg`

### "presidio-image-redactor not found"
Install: `pip install presidio-image-redactor presidio-analyzer`

### "PyMuPDF not available"
Install: `pip install PyMuPDF`

### "OCR validation skipped"
Install pytesseract: `pip install pytesseract`

### Tests pass but PII still visible
This is a CRITICAL SECURITY ISSUE. Check:
1. Score threshold (default `0.35` for images, `0.45` for PDFs unless overridden)
2. Entity types being checked
3. OCR configuration
4. Presidio model accuracy

## CI/CD Integration

To run tests in CI/CD:

```bash
# Install system dependencies
apt-get update
apt-get install -y tesseract-ocr

# Install Python dependencies
pip install -r requirements.txt
python -m spacy download en_core_web_lg

# Run test suite (non-interactive mode)
yes "" | python tests/run_all_pii_tests.py || true
python tests/test_pii_receipt_redaction.py < /dev/null
python tests/test_pii_validation.py < /dev/null
```

## Exit Codes

- `0` - All tests passed
- `1` - One or more tests failed or security issue detected

## Contributing

When adding new PII test cases:

1. Add test data files to project root (or tests/data/)
2. Create corresponding test in tests/
3. Update this README with test description
4. Document expected PII entities
5. Ensure tests verify actual PII removal (not just processing)
