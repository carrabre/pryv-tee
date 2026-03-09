# Test Fixtures

This folder documents the fixtures that support the redaction and media tests. The actual fixture files live in repo-root `test_data/`.

## Main fixtures

### Receipt fixtures

- `test_data/testPII.png`: receipt image used for OCR-driven image redaction checks
- `test_data/testPII.pdf`: PDF version of the same receipt for text-layer and raster-fallback PDF redaction checks

These fixtures contain synthetic but realistic values such as:

- names
- email addresses
- phone numbers
- street addresses
- payment details
- receipt and tax identifiers

### Face fixture

- `test_data/clueless.jpg`: image with visible faces used by the optional face-detection and blur path

## Tests that use these fixtures

- `tests/test_basic_redaction.py`
- `tests/test_pii_receipt_redaction.py`
- `tests/test_pii_validation.py`
- `tests/test_visual_comparison.py`

## Expected usage

```bash
python -m pytest tests/test_pii_receipt_redaction.py
python -m pytest tests/test_pii_validation.py
```

## Output artifacts

Some tests generate local comparison files such as:

- redacted PNGs
- redacted PDFs
- side-by-side comparison images

These are test outputs, not source fixtures.

## Notes

- The redaction suite assumes Tesseract and the required Python imaging/PDF dependencies are available.
- The fixtures are useful for regression testing OCR behavior, PDF metadata scrubbing, and face masking.
- If you add new fixture files, also update `docs/tests/README.md` so the test surface stays discoverable.
