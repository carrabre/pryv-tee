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
3. convert any image that isn't PNG, JPEG, or WebP (a GIF, for example) to a PNG of its first frame, and reject one that can't be decoded with `UNSUPPORTED_IMAGE_TYPE`
4. scrub editable image metadata with `exiftool`
5. OCR the image with Tesseract-backed helpers
6. run Presidio entity detection
7. mask detected text regions
8. optionally apply face blur tuning from `piiConfig.image.faces`
9. re-encode the redacted image before provider dispatch

Main helpers live in `utils.py`.

## Runtime dependency

The image metadata scrub step depends on the `exiftool` CLI. In the repo image this is provided by Debian bullseye's `libimage-exiftool-perl` package.

## Tuning

Important inputs and flags:

- `piiEntities`
- `piiConfig.image`
- `PII_IMAGE_REDACTION`
- `PII_SCORE_THRESHOLD`
- `PII_IMAGE_FAIL_OPEN`

## Failure mode

The intended default is fail-closed. If image redaction fails, the request should error instead of sending the raw image upstream.

That now includes the metadata scrub step: if `exiftool` is unavailable or metadata removal fails, the request returns `METADATA_SCRUB_FAILED`.

When a client skips image redaction, PNG, JPEG, and WebP `data:` images still go through the `exiftool` scrub, which then keeps only the orientation tag so photos display upright. The same `METADATA_SCRUB_FAILED` error applies. Frames extracted from uploaded videos skip the scrub, because ffmpeg does not copy a video's metadata into them.

However, there is still an explicit `PII_IMAGE_FAIL_OPEN=1` escape hatch in current code. Treat that as internal-only and risky.

## Request-level caveat

Callers can still request `skipPiiRedaction.image` in the current shared builder. That is one of the hardening gaps noted by the security review.

Opaque `attachmentIds` are also rejected while PII redaction is active because the current repo does not have an upload interception point that can scrub those bytes before provider dispatch.

## Provider notes

- xAI can require extra image normalization and compression work
- OpenAI, Anthropic, and Gemini all receive already-processed media from the shared preprocessing path
- video uploads use a separate frame-summarization path and are not the same as sending raw still images

## Tests

```bash
python -m pytest tests/test_basic_redaction.py
python -m pytest tests/test_pii_validation.py
python -m pytest tests/test_pii_preview_approval.py
```

## Related docs

- `docs/TEXT_PII_REDACTION_README.md`
- `docs/PDF_PII_REDACTION_README.md`
- `docs/tests/README.md`
- `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md`
