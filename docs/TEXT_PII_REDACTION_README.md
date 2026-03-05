# Text PII Redaction

This backend redacts text PII before model calls by default.

## How it works

For `POST /prompt` and `/v1/*` request builders:

1. The server reads `message.content`.
2. It runs Presidio-based anonymization.
3. Detected values are replaced with deterministic placeholders like `<EMAIL_ADDRESS_1>`.
4. A placeholder map (`pii_parameters`) is carried with the chat so assistant output can be reinserted for the app response path.

Core function: `anonymize_prompt(...)` in `ai_functions.py`.

## Default entity coverage

Default text redaction uses an aggressive list, including:

- Contact: `EMAIL_ADDRESS`, `PHONE_NUMBER`, `ADDRESS`, `LOCATION`, `IP_ADDRESS`, `URL`, `PERSON`
- Financial/government IDs: `CREDIT_CARD`, `CREDIT_CARD_LAST4`, `US_SSN`, `US_EIN`, `US_BANK_NUMBER`, `IBAN_CODE`, `US_DRIVER_LICENSE`, `US_PASSPORT`, `US_ITIN`, `UK_NHS`, `UK_NINO`
- Other sensitive values: `DATE`, `DATE_TIME`, `CRYPTO`, `RECEIPT_NUMBER`, `MEDICAL_LICENSE`, `NRP`

## Request-level controls

- `piiEntities: string[]`
  - Overrides the default entity list for the request.
- `skipPiiRedaction`
  - Boolean: skip text/pdf/image redaction.
  - Object: `{ text?: boolean, pdf?: boolean, image?: boolean }`.
- `noPiiRedaction` (legacy)
  - Still accepted. Prefer `skipPiiRedaction`.

Use these only in trusted/internal flows.

## JSON mode

If `PII_JSON_MODE=1` (or request config enables JSON mode), the server tries to parse prompt text as JSON and anonymizes only string leaves while preserving object structure.

Optional per-request tuning is supported through `piiConfig.jsonMode`.

## Placeholder behavior

- Placeholders are deterministic per request/chat merge context.
- Repeated values map to the same placeholder.
- Existing chat placeholders are reused when possible to keep history consistent.

## Environment knobs

- `PII_ENTITIES`
  - Comma-separated default entity allowlist.
- `PII_JSON_MODE`
  - `1` enables JSON-structure-preserving mode.
- `PII_SCORE_THRESHOLD`
  - Used by JSON-mode helper paths and other media redaction helpers.

## Important notes

- Text redaction is server-side default behavior, not client-enforced behavior.
- Legacy bypass flags still exist for compatibility; keep them off for untrusted clients.
- Prompt persistence and provider dispatch are separate concerns: chat history can keep app messages, while provider input uses the redacted prompt.

## Quick checks

```bash
python tests/test_pii_validation.py
python tests/test_pii_preview_approval.py
```

Related docs:

- `docs/IMAGE_PII_REDACTION_README.md`
- `docs/PDF_PII_REDACTION_README.md`
- `docs/OPENAI_INFERENCE_PII_README.md`
