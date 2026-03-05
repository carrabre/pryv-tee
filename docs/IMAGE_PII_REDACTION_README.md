# Image PII Redaction

This backend redacts image PII server-side before provider calls (by default).

## Supported model providers

Image inputs are accepted for providers:

- OpenAI
- xAI
- Anthropic
- Google Gemini

## Accepted image input formats

Per image item:

- `data:` URL (decoded payload must be <= ~1.5 MiB)
- `https://` URL (max length 8192)
- Optional `detail`: `low | high | auto`

Request max: `5` images.

## Pipeline

1. Input validation (count, scheme, size).
2. Server-side fetch/normalize for `https://` URLs.
3. OCR-based PII detection (Presidio Image Redactor + Tesseract).
4. Pixel redaction for detected text entities.
5. Optional face blur pipeline (OpenCV / face_recognition controls).
6. Re-encode redacted output (PNG by default; xAI path may re-encode/compress to JPEG).

Core helpers live in `utils.py` (`redact_base64_image`, `redact_image_with_style`, `apply_face_blur`).

## Default detection behavior

- Uses aggressive entity list (aligned with text/PDF defaults unless overridden).
- Default OCR settings include `--psm 6 --oem 3`.
- Default threshold falls back to `PII_SCORE_THRESHOLD` (default `0.35`).

## Request-level controls

- `piiEntities: string[]`
  - Restrict entities for this request.
- `skipPiiRedaction.image`
  - Skip image redaction for trusted flows.
- `piiConfig.image`
  - Supports score threshold and face-detection tuning (`faces.method`, `faces.model`, `faces.detectionStrength`, `faces.blurStrength`, etc.).

## Environment controls

- `PII_IMAGE_REDACTION`
  - `1` (default): image redaction enabled.
  - `0`: skip image redaction globally.
- `PII_SCORE_THRESHOLD`
  - Default detection threshold when request override is absent.
- `PII_IMAGE_FAIL_OPEN`
  - `0` (default): fail-closed on image redaction errors.
  - `1`: allow pass-through image bytes if redaction fails (trusted/internal only).

## Failure behavior

- Default: request returns `IMAGE_REDACTION_FAILED` when image redaction cannot be completed.
- With `PII_IMAGE_FAIL_OPEN=1`: image redaction helper may pass through original image bytes.

## Provider-specific notes

- xAI path enforces provider image size compatibility by validating/compressing data URLs.
- Anthropic/Gemini/OpenAI receive redacted media from the same shared preprocessing path.

## Quick checks

```bash
python tests/test_basic_redaction.py
python tests/test_api_integration.py
python tests/test_pii_validation.py
```

Related docs:

- `docs/TEXT_PII_REDACTION_README.md`
- `docs/PDF_PII_REDACTION_README.md`
- `docs/tests/README.md`
