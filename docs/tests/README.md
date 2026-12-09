# Test Suite Overview

This directory is no longer just the PII test area. It now covers auth, streaming, model catalog, public API billing math, mobile billing security, webhook security, chat pinning, and media redaction.

## High-signal tests

### Auth and access control

- `test_auth_guards.py`: asserts that protected app routes reject missing auth.
- `test_wallet_auth_replay.py`: wallet-auth replay protection coverage.
- `test_apple_iap_verify_auth.py`: Apple verification auth behavior.
- `test_apple_iap_notifications_security.py`: Apple notification security checks.
- `test_webhook_security.py`: Stripe webhook handling and validation expectations.
- `test_redirect_validation.py`: redirect allowlist behavior for billing and mobile flows.

### Prompting, jobs, and streaming

- `test_prompt_stream_resilience.py`: async prompt acceptance, cancel idempotency, partial persistence, and job metadata behavior.
- `test_streaming_smoothness.py`: eager first chunk behavior and provider fallback behavior when deltas are missing.
- `test_api_integration.py`: broader API-level integration coverage.

### PII flows

- `test_pii_preview_approval.py`: preview, draft digest, approval token, and prompt handoff.
- `test_basic_redaction.py`: baseline image redaction.
- `test_pii_receipt_redaction.py`: receipt fixture coverage for image and PDF redaction.
- `test_pii_validation.py`: OCR-based leak detection for redacted outputs.
- `test_visual_comparison.py`: before/after visual artifact generation.

### Catalog, billing, and product behavior

- `test_models_catalog.py`: verifies the current model catalog, including removal of `gpt-5.2`.
- `test_public_api_billing_math.py`: prepaid credit math and public API billing paths.
- `test_chat_pinning.py`: pin and unpin behavior in chat-history persistence.
- `test_performance.py`: performance-oriented redaction checks.

## Current model expectations

The tests reflect the current catalog in `models.py`:

- `gpt-5.5`
- `gpt-5.4`
- `grok-4-1-fast-reasoning`
- `claude-sonnet-4-6`
- `claude-opus-4-7`
- `gemini-3.1-pro-preview`

Deprecated compatibility note: tests still cover `gpt-5.4-pro` as an accepted alias
that normalizes to `gpt-5.4` with `reasoning.effort = "high"`.

## Recommended commands

Run targeted tests while changing a subsystem:

```bash
python -m pytest tests/test_auth_guards.py
python -m pytest tests/test_pii_preview_approval.py
python -m pytest tests/test_prompt_stream_resilience.py
python -m pytest tests/test_streaming_smoothness.py
python -m pytest tests/test_models_catalog.py
```

For the media-redaction path:

```bash
python -m pytest tests/test_basic_redaction.py
python -m pytest tests/test_pii_receipt_redaction.py
python -m pytest tests/test_pii_validation.py
```

For server-backed integration:

```bash
python -m pytest tests/test_api_integration.py
```

## Environment notes

Many unit-style tests set their own lightweight env defaults, but media tests still depend on local tooling:

- `en_core_web_lg`
- Tesseract OCR
- Pillow
- pypdf and pypdfium2
- Presidio packages

Optional for better face handling:

```bash
pip install opencv-python face_recognition
```

## Fixtures

Receipt and image fixtures are documented in `docs/test_data/README.md`. The main redaction fixture pair is:

- `test_data/testPII.png`
- `test_data/testPII.pdf`

## What these tests are trying to protect

- auth should be required for user-bound routes
- stream first-token latency should stay low
- cancellation should be safe and idempotent
- draft-based PII preview/approval should stay compatible
- model docs should stay aligned with the live catalog
- redacted media should not leak obvious OCR-visible PII

## Important caveat

Some tests describe the intended hardening target rather than the fully matched current runtime. In particular, the security review and auth tests call out gaps around `GET /prompt/metadata` and `GET /api/mobile/subscription-status`.

When a test and docs disagree with runtime behavior, treat the test as the desired contract and the security review as the current-state warning.
