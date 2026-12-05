# Image PII Redaction

Image redaction is a server-side preprocessing step for model requests that include images.

## Supported providers

Current image-capable routing exists for:

- OpenAI
- xAI
- Anthropic
- Gemini

## Accepted input

Per image:

- `data:` URL
- `https://` URL
- optional `detail` of `low`, `high`, or `auto`

Current request cap: 5 images.

## Pipeline

1. validate count, scheme, and size
2. fetch and normalize remote `https://` images server-side
3. scrub editable image metadata with `exiftool`
4. OCR the image with Tesseract-backed helpers
5. run Presidio entity detection
6. mask detected text regions
7. optionally apply face blur tuning from `piiConfig.image.faces`
8. re-encode the redacted image before provider dispatch

Main helpers live in `utils.py`.

## Runtime dependency

The image metadata scrub step depends on the `exiftool` CLI. In the repo image this is provided by Debian bullseye's `libimage-exiftool-perl` package.

## Tuning

Important inputs and flags:

- `piiEntities`
- `piiConfig.image`
- `PII_SCORE_THRESHOLD`

## Failure mode

Image redaction fails closed. If redaction fails, the request errors instead of sending the raw image upstream.

That now includes the metadata scrub step: if `exiftool` is unavailable or metadata removal fails, the request returns `METADATA_SCRUB_FAILED`.

## Request-level caveat

Client requests cannot disable image redaction. Opaque `attachmentIds` are
rejected while PII redaction is active because the service cannot scrub bytes
it cannot inspect.

## Provider notes

- xAI can require extra image normalization and compression work
- OpenAI, Anthropic, and Gemini all receive already-processed media from the shared preprocessing path
- video uploads use a separate frame-summarization path and are not the same as sending raw still images

## Tests

```bash
python -m pytest tests/test_pii_preview.py
python -m pytest tests/test_pii_preview_image_timing.py
python -m pytest tests/test_pii_redaction.py
```

## Related docs

- `docs/TEXT_PII_REDACTION_README.md`
- `docs/PDF_PII_REDACTION_README.md`
- `docs/tests/README.md`
- `SECURITY.md`
