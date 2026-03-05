# Test Data Directory

This folder documents the test fixtures used for PII redaction tests.
The actual fixture files live in repository-root `test_data/`.

## Files

### Receipt Test Data
- **`test_data/testPII.pdf`** - Receipt PDF containing multiple PII types
  - Names: Alex Carrabre
  - Emails: hi@cursor.com, alexcarrabre@gmail.com
  - Phone: +1 831-425-9504
  - Addresses: 801 West End Avenue, 2 Marina Boulevard
  - Payment: Mastercard 1137
  - EIN: 87-4436547

- **`test_data/testPII.png`** - Same receipt as PNG image format

### Face Detection Test Data
- **`test_data/clueless.jpg`** - Movie poster with 3 visible faces
  - Tests face detection and blurring
  - No text-based PII

## Usage

These files are used by the test suite to verify PII redaction:

```bash
python tests/test_pii_receipt_redaction.py
python tests/test_pii_validation.py
```

## Privacy Note

These test files contain synthetic PII for testing purposes only.
