# Text PII Redaction

Text redaction is on by default in the shared payload builder used by:

- `POST /prompt`
- `POST /pii/preview`
- `POST /v1/chat/completions`
- `POST /v1/pii/preview`

## Current behavior

The server reads the user text, runs Presidio-based detection, and replaces matched values with placeholders such as `<EMAIL_ADDRESS_1>`.

The resulting artifacts include:

- `clean_prompt`
- `pii_parameters`
- provider-ready `content_for_model`

For app chat flows, placeholder maps can later be used to reinsert values into assistant output.

## Entity coverage

The active aggressive list includes common classes such as:

- names and contact data
- addresses and locations
- URLs and IP addresses
- dates and timestamps
- payment and bank identifiers
- SSN, EIN, passport, driver-license, and other government identifiers
- crypto and receipt-related identifiers

Custom recognizers in `pii_recognizers.py` extend the stock Presidio set.

## JSON mode

If `PII_JSON_MODE=1`, the server attempts JSON-aware anonymization so object structure can survive while string leaves are sanitized.

This is useful for prompts that embed structured payloads.

## Request controls

- `piiEntities`
- `skipPiiRedaction`
- `noPiiRedaction`
- `piiConfig`

These flags still exist in current code, but they should not be treated as safe for arbitrary callers.

## Known caveats

The current security review calls out two important gaps:

- text redaction can fail open on some exception paths
- bypass flags are still accepted from callers on both app and public API routes

That means this feature is best described as a default privacy control, not a perfect hard guarantee.

## Persistence note

Redacted provider input and persisted chat history are not the same thing.

- provider dispatch uses the cleaned prompt
- app persistence still stores chats and `pii_parameters` in Pinata-backed JSON

See `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md` for the plaintext-persistence caveat.

## Good uses

- default user chat prompts
- prompts that may contain addresses, phone numbers, or emails
- prompts where the frontend wants a preview-and-approve step before inference

## Quick checks

```bash
python -m pytest tests/test_pii_preview_approval.py
python -m pytest tests/test_pii_validation.py
```

## Related docs

- `docs/IMAGE_PII_REDACTION_README.md`
- `docs/PDF_PII_REDACTION_README.md`
- `docs/OPENAI_INFERENCE_PII_README.md`
- `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md`
