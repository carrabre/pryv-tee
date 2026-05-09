# Text PII Redaction

Text redaction is on by default in the shared payload builder used by:

- `POST /prompt`
- `POST /pii/preview`
- `POST /v1/chat/completions`
- `POST /v1/pii/preview`
- `POST /v1/pii/redact`

## Current behavior

The server reads the user text, runs Presidio-based detection, and replaces matched values with placeholders such as `<EMAIL_ADDRESS_1>`.

The resulting artifacts include:

- `clean_prompt`
- `pii_parameters`
- provider-ready `content_for_model`

For app chat flows, placeholder maps can later be used to reinsert values into assistant output.

## Optional model-backed engine

The default text engine is still Presidio. A GLiNER-backed engine can be enabled per request without changing the default path:

```json
{
  "piiConfig": {
    "text": {
      "engine": "model",
      "scoreThreshold": 0.5
    }
  }
}
```

If you also send `piiEntities`, the model label set is narrowed to labels related to those entity names. Omit `piiEntities` when you want the full model taxonomy.

Server-wide opt-in is also available with:

```bash
PII_TEXT_REDACTION_ENGINE=model
PII_MODEL_NAME=gretelai/gretel-gliner-bi-large-v1.0
```

Install optional model dependencies separately:

```bash
pip install -r requirements-pii-model.txt
```

The selected starting point is [`gretelai/gretel-gliner-bi-large-v1.0`](https://huggingface.co/gretelai/gretel-gliner-bi-large-v1.0), a PII/PHI GLiNER bi-encoder fine-tune. The bi-encoder family is a better fit for the 1000+ PII-label goal because [`knowledgator/gliner-bi-base-v2.0`](https://huggingface.co/knowledgator/gliner-bi-base-v2.0) and the related [GLiNER bi-encoder paper](https://huggingface.co/papers/2602.18487) describe large dynamic label-set support. The local taxonomy in `pii_model_redaction.py` currently exposes more than 1000 labels, including `home ip address history`, `device serial number`, legal-name parts, previous legal names, and maiden names.

Research notes checked on `2026-05-01`:

- Gretel's model card describes the recommended model as a GLiNER PII/PHI detector fine-tuned from `knowledgator/gliner-bi-large-v1.0`, with Apache-2.0 licensing and span-level labels such as names, email, IP, device identifier, API key, password, and financial identifiers.
- The model card reports the large Gretel GLiNER model at `0.99` precision, `0.93` recall, and `0.95` F1 on its PII/PHI test split.
- The GLiNER bi-encoder paper page describes the architecture as designed for thousands of entity types through decoupled label/context encoding, which is why the optional path uses dynamic labels instead of a fixed Presidio entity enum.
- Microsoft Presidio remains the default because its analyzer/anonymizer stack is already integrated here and its docs describe extensible recognizers plus replace/redact operators.

If model loading or inference fails, `PII_MODEL_FALLBACK_TO_PRESIDIO=1` keeps the current Presidio engine as the fallback. Set it to `0` only when you want model-engine failures to fail the request path.

For local evaluation and a repeat-until-pass training loop:

```bash
python scripts/dev/pii_model_redaction_workbench.py taxonomy
python scripts/dev/pii_model_redaction_workbench.py build-dataset --output data/pii_model_training/data.json
python scripts/dev/pii_model_redaction_workbench.py eval
python scripts/dev/pii_model_redaction_workbench.py train-loop --train-command "python path/to/gliner/train.py --config path/to/config.yaml"
```

The default generated evaluation set contains one case per model taxonomy label plus mixed seed cases. As of `2026-04-30`, that is 1000+ generated PII examples/types. Each evaluation case fails if the original PII remains in the redacted prompt or if placeholder reinsertion does not exactly restore the original text.

## Model test coverage

Automated tests cover:

- 1000+ generated PII examples/types from the model taxonomy
- IP addresses, home IP address history, device serial numbers, and legal-name fields
- stable placeholder generation
- exact reinsertion for every generated value
- mixed PII in one request
- repeated values sharing a placeholder
- multiple values of the same PII type
- formatting/casing variations using distinct placeholders so exact reinsertion remains possible

The focused test command is:

```bash
.venv/bin/python -m pytest tests/test_pii_model_redaction.py tests/test_pii_preview.py
```

The CI-safe tests stub GLiNER inference so they do not download multi-GB model artifacts. Use the workbench `eval` command with optional dependencies installed when calibrating a local or fine-tuned model checkpoint.

## Adding PII types

Add new first-class labels in `pii_model_redaction.py`:

1. Add the plain-language label to `_CORE_PII_LABELS`.
2. If it is part of a repeatable family, add reusable words to `_CONTEXT_PREFIXES` or `_IDENTIFIER_NOUNS` instead.
3. Add a representative value generator branch in `sample_value_for_pii_label()` when the default `PII-00000000` shape is not realistic enough.
4. Add or update tests in `tests/test_pii_model_redaction.py`.
5. Run `.venv/bin/python -m pytest tests/test_pii_model_redaction.py tests/test_pii_preview.py`.

For API callers, you can test a new label before adding it globally by passing it through `piiEntities`, for example `["device serial number"]`. If that works well and should be part of the default model taxonomy, add it to the server-side labels.

## Client usage

Web app:

```typescript
const piiTextEngine = process.env.NEXT_PUBLIC_PII_TEXT_REDACTION_ENGINE;
const piiConfig = piiTextEngine === "model"
  ? { text: { engine: "model", scoreThreshold: 0.5 } }
  : undefined;

await fetch("/pii/preview", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    userId,
    chatId,
    modelId,
    message,
    ...(piiConfig ? { piiConfig } : {})
  })
});
```

Expo/mobile app:

```typescript
const piiTextEngine = process.env.EXPO_PUBLIC_PII_TEXT_REDACTION_ENGINE;
const piiConfig = piiTextEngine === "model"
  ? { text: { engine: "model", scoreThreshold: 0.5 } }
  : undefined;

await fetch(`${apiBaseUrl}/prompt`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    userId,
    chatId,
    modelId,
    message,
    ...(piiConfig ? { piiConfig } : {})
  })
});
```

OpenAI-compatible API:

```bash
curl -sS https://<host>/v1/chat/completions \
  -H "Authorization: Bearer $PRYV_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-5.5",
    "messages": [{"role": "user", "content": "My device serial number is SN-0000ABCD-PRYV"}],
    "piiConfig": {"text": {"engine": "model", "scoreThreshold": 0.5}}
  }'
```

Public redact-only API:

```bash
curl -sS https://<host>/v1/pii/redact \
  -H "Authorization: Bearer $PRYV_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "text": "Email ada@example.com",
    "piiConfig": {"text": {"engine": "model", "scoreThreshold": 0.5}},
    "includePiiParameters": true
  }'
```

`/v1/pii/redact` returns redacted text/media inline and charges the same fixed `50,000` microusd fee as `/v1/pii/preview` after successful redaction. It does not call a model provider, create PII drafts, or accept `skipPiiRedaction` / `noPiiRedaction`.

Preview first, then approve/send, when a UI needs to show users what will be redacted:

```bash
curl -sS https://<host>/pii/preview \
  -H "Content-Type: application/json" \
  -d '{
    "userId": "<user>",
    "chatId": "<chat>",
    "modelId": "gpt-5.5",
    "message": {"id": "<message>", "role": "user", "content": "Email ada@example.com"},
    "piiConfig": {"text": {"engine": "model"}}
  }'
```

## Rollback

The rollback path is intentionally boring:

1. Remove `piiConfig.text.engine = "model"` from frontend requests, or set `NEXT_PUBLIC_PII_TEXT_REDACTION_ENGINE=presidio`.
2. Set `PII_TEXT_REDACTION_ENGINE=presidio` on the server.
3. Keep `PII_MODEL_FALLBACK_TO_PRESIDIO=1` while testing any model rollout.
4. Redeploy. The existing Presidio path remains the default and does not require model dependencies.

## Model limitations

Known false-negative risks:

- short ambiguous values such as a bare suffix (`Jr.`) or a standalone first name can be missed without nearby context
- arbitrary account, device, or serial formats may require examples from production-like data before the model generalizes
- 1000+ dynamic labels can include semantically similar labels, so a model may detect the span but assign a neighboring label
- very long prompts may need chunking to stay within the model context window

Known false-positive risks:

- common capitalized words may be labeled as names when context is weak
- ordinary URLs, public company names, dates, or locations may be redacted when the caller wanted only direct identifiers
- broad labels such as `location history`, `account code`, or `reference number` can over-redact operational text

Operational limitations:

- `requirements-pii-model.txt` is optional and not installed by the base app requirements
- live model evaluation requires `gliner`, `torch`, and transformer dependencies
- full live evaluation over all generated labels can be CPU-heavy; keep the fast test suite as the required regression gate and run live eval during model calibration
- model-backed text redaction only affects text prompts; PDF and image redaction continue through the existing Presidio/OCR paths
- the model engine is a privacy control, not a mathematical guarantee; use the preview/approval flow for high-risk requests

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

`skipPiiRedaction` and `noPiiRedaction` still exist in current shared chat and preview code, but they should not be treated as safe for arbitrary callers. `/v1/pii/redact` rejects both bypass flags and always runs redaction.

## Known caveats

The current security review calls out two important gaps:

- text redaction can fail open on some shared chat/preview exception paths
- bypass flags are still accepted from callers on shared chat/preview routes

The public redact-only route is stricter for those two cases: text redaction errors fail closed and bypass flags are rejected. Redaction is still best described as a default privacy control, not a perfect hard guarantee.

## Persistence note

Redacted provider input and persisted chat history are not the same thing.

- provider dispatch uses the cleaned prompt
- legacy chat persistence can still store chats and `pii_parameters` in Pinata-backed JSON
- encrypted chat v2 stores opaque encrypted envelopes and is documented in `docs/ENCRYPTED_CHAT_V2.md`

See `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md` for the historical plaintext-persistence finding and `docs/ENCRYPTED_CHAT_V2.md` for the current v2 mitigation.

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
