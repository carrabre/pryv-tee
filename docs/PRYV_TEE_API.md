# Pryv TEE API Documentation
- Base URL(s): Not specified in input. Examples in repo: http://localhost:8000 (run_local.py), http://localhost:5000 (Docker), https://pryv.xyz (CORS allowlist)
- API Version: Not specified in input
- Last updated: 2025-12-21
- Contact/Owner (if provided): Not specified in input
- Notes / Conventions:
  - Date formats: Unix epoch milliseconds for most timestamps (for example, createdAt/created_at and timeUntilReset). Stripe payloads may use seconds; not specified in input.
  - Pagination conventions: Not specified in input
  - Id formats: userId is a SHA-256 hex hash of a wallet address (server will hash 0x... inputs); walletAddress is 0x + 40 hex characters; chatId/messageId/draftId/requestId are UUID-like strings with min length 10.
  - Error envelope conventions: Most endpoints return { "error": string } with optional code/details/hint; /prompt streams NDJSON and includes error events; planned OpenAI-compatible endpoints use { "error": { "message": string, "type": string, "code": string } }.
  - Casing: JSON request bodies accept camelCase and are normalized to snake_case internally. Responses are mostly camelCase for @proper_casings endpoints, but chat objects, subscription status responses, and streamed assistantMessage use snake_case (for example, created_at, model_id).

## Contents
- [Authentication](#authentication)
- [Common Headers](#common-headers)
- [Error Handling](#error-handling)
- [Rate Limits (if present)](#rate-limits-if-present)
- [Pagination (if present)](#pagination-if-present)
- [Data Models](#data-models)
- [Endpoints](#endpoints)
- [Root](#root)
- [GET /](#get-)
- [network-hardening-playbook.md](#network-hardening-playbookmd)
- [GET /network-hardening-playbook.md](#get-network-hardening-playbookmd)
- [health](#health)
- [GET /health/presidio](#get-healthpresidio)
- [user-hash](#user-hash)
- [GET /user-hash](#get-user-hash)
- [user](#user)
- [GET /user](#get-user)
- [account](#account)
- [DELETE /account](#delete-account)
- [pii](#pii)
- [OPTIONS /pii/preview](#options-piipreview)
- [OPTIONS /pii/approve](#options-piiapprove)
- [POST /pii/preview](#post-piipreview)
- [POST /pii/approve](#post-piiapprove)
- [prompt](#prompt)
- [OPTIONS /prompt](#options-prompt)
- [POST /prompt](#post-prompt)
- [GET /prompt/metadata](#get-promptmetadata)
- [POST /prompt/structured](#post-promptstructured)
- [chat](#chat)
- [GET /chat](#get-chat)
- [DELETE /chat](#delete-chat)
- [chat-history](#chat-history)
- [GET /chat-history](#get-chat-history)
- [DELETE /chat-history](#delete-chat-history)
- [stripe](#stripe)
- [GET /stripe/prices](#get-stripeprices)
- [GET /stripe/price-details](#get-stripeprice-details)
- [POST /stripe/create-checkout-session](#post-stripecreate-checkout-session)
- [POST /stripe/create-portal-session](#post-stripecreate-portal-session)
- [POST /stripe/webhook](#post-stripewebhook)
- [POST /stripe/webhook/test](#post-stripewebhooktest)
- [GET /stripe/user-data/<user_id>](#get-stripeuser-datauser_id)
- [subscription-status](#subscription-status)
- [GET /subscription-status](#get-subscription-status)
- [subscription-details](#subscription-details)
- [GET /subscription-details](#get-subscription-details)
- [apple-iap](#apple-iap)
- [POST /apple-iap/verify](#post-apple-iapverify)
- [POST /apple-iap/notifications](#post-apple-iapnotifications)
- [mint](#mint)
- [GET /mint/simulate](#get-mintsimulate)
- [GET /mint/award-status/<wallet_address>](#get-mintaward-statuswallet_address)
- [api](#api)
- [POST /api/subscribe](#post-apisubscribe)
- [GET /api/mobile/subscription-status](#get-apimobilesubscription-status)
- [POST /api/mobile/subscribe-simple](#post-apimobilesubscribe-simple)
- [POST /api/mobile/create-portal-session](#post-apimobilecreate-portal-session)
- [POST /api/v1/keys](#post-apiv1keys)
- [GET /api/v1/keys](#get-apiv1keys)
- [DELETE /api/v1/keys/{key_id}](#delete-apiv1keyskey_id)
- [GET /api/v1/keys/{key_id}/usage](#get-apiv1keyskey_idusage)
- [success](#success)
- [GET /success](#get-success)
- [mobile](#mobile)
- [GET /mobile/success-close](#get-mobilesuccess-close)
- [cancel](#cancel)
- [GET /cancel](#get-cancel)
- [stripe-test](#stripe-test)
- [GET /stripe-test](#get-stripe-test)
- [temp](#temp)
- [GET /temp](#get-temp)
- [files](#files)
- [POST /files/upload](#post-filesupload)
- [GET /files](#get-files)
- [DELETE /files/<file_id>](#delete-filesfile_id)
- [images](#images)
- [POST /images/generate](#post-imagesgenerate)
- [GET /images/history](#get-imageshistory)
- [v1](#v1)
- [POST /v1/chat/completions](#post-v1chatcompletions)
- [GET /v1/models](#get-v1models)
- [GET /v1/models/{model_id}](#get-v1modelsmodel_id)

## Authentication
- Supported auth mechanisms: None globally. Some endpoints require wallet signatures or webhook secrets; planned /v1 endpoints use Bearer API keys.
- How to pass credentials: Query parameters for wallet signature (for example, /user-hash), request body for wallet signature (planned /api/v1/keys), Authorization header for planned /v1 endpoints, Stripe-Signature header for /stripe/webhook, X-Apple-Notification-Secret header for /apple-iap/notifications.
- Token scopes/permissions: Not specified in input.
- Example auth usage:
  - Bearer (planned): Authorization: Bearer pryv_... (see /v1/chat/completions)
  - Wallet signature (existing): /user-hash?walletAddress=0x...&message=...&signature=...
  - Stripe webhook: Stripe-Signature: t=...,v1=...

## Common Headers
- Required headers:
  - Content-Type: application/json (for JSON POST/DELETE endpoints)
  - Stripe-Signature (for /stripe/webhook)
  - X-Apple-Notification-Secret (for /apple-iap/notifications)
- Optional headers:
  - X-Request-Id (for /prompt; used as requestId correlation id)
  - Authorization: Bearer <api_key> (planned /v1 endpoints)
- Idempotency headers (if any): Not specified in input

## Error Handling
- Standard error format: Not fully standardized. Common patterns:
  - { "error": string, "code"?: string, "details"?: object, "hint"?: string }
  - /prompt streaming errors: { "error": { "code": string, "message": string }, "requestId": string }
  - Planned OpenAI-compatible endpoints: { "error": { "message": string, "type": string, "code": string } }
- Common error codes and meanings:
  - INVALID_CONTENT_TYPE, MISSING_PARAMETERS, MISSING_MESSAGE_FIELDS, INVALID_PARAMETERS
  - DRAFT_NOT_FOUND, DRAFT_EXPIRED, DRAFT_INVALID, DRAFT_DIGEST_MISMATCH, DRAFT_MESSAGE_ID_MISMATCH
  - MODEL_NOT_VISION_CAPABLE, MODEL_NOT_PDF_CAPABLE, TOO_MANY_IMAGES, TOO_MANY_PDFS
  - PDF_TOO_LARGE, PDFS_TOO_LARGE, PDF_TOO_MANY_PAGES, IMAGE_TOO_LARGE, IMAGE_URL_TOO_LONG
- Retry guidance / rate limit behavior: Not specified in input; planned /v1 endpoints mention 429 Retry-After for API key rate limits.

## Rate Limits (if present)
- Not specified in input for the current Flask endpoints.
- Planned API key endpoints describe RPM/TPM limits with 429 and Retry-After headers.

## Pagination (if present)
- Not specified in input.

## Data Models
### ErrorResponse
- Description: Standard error envelope used by most JSON endpoints.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  error | string | required | Human-readable error message | Not specified in input
  code | string | optional | Machine-readable error code | Not specified in input
  details | object | optional | Extra error context | Not specified in input
  hint | string | optional | Optional guidance | Not specified in input
- Example JSON:
```json
{
  "error": "Missing parameters.",
  "code": "MISSING_PARAMETERS",
  "details": {"requires": ["message", "modelId", "userId", "chatId"]}
}
```

### UserHashResponse
- Description: Response from GET /user-hash.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  userHash | string | required | SHA-256 hex hash of the wallet address | 64 hex chars; derived with server salt
- Example JSON:
```json
{
  "userHash": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
}
```

### PublicUser
- Description: Public user summary returned by GET /user.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  tier | string | required | Current plan tier | one of: free, basic, pro
  requestsLeft | object | required | Map of modelId to remaining request count | Only includes models with at least one request
  usdSpentInPeriod | number | required | USD spent in current billing period | >= 0
  maxUsdSpent | number | required | Plan limit in USD for the period | >= 0
  usdLeftInPeriod | number | required | Remaining spend in USD | >= 0
  timeUntilReset | number | required | Milliseconds until period reset | >= 0
  daysUntilReset | number | required | Days until period reset | >= 0
- Example JSON:
```json
{
  "tier": "basic",
  "requestsLeft": {"gpt-5.2": 14},
  "usdSpentInPeriod": 3.2,
  "maxUsdSpent": 20,
  "usdLeftInPeriod": 16.8,
  "timeUntilReset": 1209600000,
  "daysUntilReset": 14
}
```

### UserResponse
- Description: Wrapper returned by GET /user.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  user | PublicUser | required | User summary | See PublicUser
- Example JSON:
```json
{
  "user": {
    "tier": "basic",
    "requestsLeft": {"gpt-5.2": 14},
    "usdSpentInPeriod": 3.2,
    "maxUsdSpent": 20,
    "usdLeftInPeriod": 16.8,
    "timeUntilReset": 1209600000,
    "daysUntilReset": 14
  }
}
```

### DeleteAccountRequest
- Description: Request body for DELETE /account.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  userId | string | required | Hashed user ID (or raw wallet address) | min length 10; 0x... wallet accepted and hashed
  confirm | string | optional | Safety confirmation string | must be "DELETE" when provided
- Example JSON:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "confirm": "DELETE"
}
```

### DeleteAccountResponse
- Description: Success or partial success response for DELETE /account.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  success | boolean | required | Indicates whether deletion completed without errors | Not specified in input
  message | string | required | Human-readable summary | Not specified in input
  deleted | object | required | Deletion counts/flags | See fields below
  errors | array | optional | List of error strings (partial failure) | Not specified in input
- Example JSON:
```json
{
  "success": true,
  "message": "Account and all associated data have been deleted",
  "deleted": {
    "chats": 12,
    "chatHistory": true,
    "subscription": true,
    "user": true
  }
}
```

### PromptMessage
- Description: Message object sent in PromptRequest and PiiPreviewRequest (camelCase).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  id | string | required | Client-generated message id | min length 10
  content | string | required | User or assistant message content | 1..4000 chars
  role | string | required | Message role | user or assistant
  createdAt | number | required | Unix epoch ms timestamp | >= 1753700000000
- Example JSON:
```json
{
  "id": "b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9",
  "content": "Summarize this document.",
  "role": "user",
  "createdAt": 1766282400000
}
```

### AssistantMessage
- Description: Assistant message object returned in /prompt streaming responses (snake_case).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  id | string | required | Server-generated message id | Not specified in input
  content | string | required | Assistant reply (PII reinserted) | Not specified in input
  summary | string | required | Short summary of the assistant reply | Not specified in input
  model_id | string | required | Model ID used for generation | see PromptRequest.modelId
  role | string | required | Role of message | "assistant"
  created_at | number | required | Unix epoch ms timestamp | Not specified in input
- Example JSON:
```json
{
  "id": "8b0a8f55-2f27-4f0a-93c4-9d7b2b8f4b1e",
  "content": "Here is a summary...",
  "summary": "Previously, we talked about...",
  "model_id": "gpt-5.2",
  "role": "assistant",
  "created_at": 1766282405000
}
```

### PromptTool
- Description: Tool descriptor for /prompt and /pii/preview.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  type | string | required | Tool type identifier | Not specified in input (examples: web_search)
- Example JSON:
```json
{
  "type": "web_search"
}
```

### ImageInput
- Description: Image input object for /prompt and /pii/preview (camelCase).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  url | string | required | Image URL or data URL | must be https:// or data:; data size <= 1,500,000 bytes; https URL length <= 8192
  detail | string | optional | Detail level hint | one of: low, high, auto
- Example JSON:
```json
{
  "url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg...",
  "detail": "auto"
}
```

### PdfInput
- Description: PDF input object for /prompt and /pii/preview (camelCase).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  base64 | string | required | Base64-encoded PDF bytes | Max 3 PDFs; combined <= 35 MB; Anthropic per file <= 32 MB and <= 100 pages; Gemini per file <= 15 MB
  fileName | string | optional | Original filename | Not specified in input
- Example JSON:
```json
{
  "base64": "JVBERi0xLjcKJc...",
  "fileName": "document.pdf"
}
```

### FaceConfig
- Description: Face detection and blur configuration for image redaction (PiiConfig.image.faces).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  blur | boolean | optional | Toggle face blurring | default true
  detectionStrength | number | optional | High-level detection sensitivity | 0.0..1.0
  blurStrength | number | optional | High-level blur intensity | 0.0..1.0
  method | string | optional | Detection method | auto, opencv, face_recognition
  facePaddingPx | number | optional | Padding around detected faces | >= 0
  minFaceSizePx | number | optional | Minimum face size in pixels | >= 0
  upsample | number | optional | face_recognition upsample | 0..5
  model | string | optional | face_recognition model | hog, cnn
  scaleFactor | number | optional | OpenCV scale factor | 1.01..2.0
  minNeighbors | number | optional | OpenCV min neighbors | 0..50
  confidenceThreshold | number | optional | OpenCV confidence threshold | >= 0
- Example JSON:
```json
{
  "blur": true,
  "detectionStrength": 0.7,
  "blurStrength": 0.6,
  "method": "auto",
  "facePaddingPx": 4,
  "minFaceSizePx": 40
}
```

### PiiConfig
- Description: Per-request PII redaction configuration.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  jsonMode | object | optional | JSON-mode text redaction config | { enabled?: boolean, scoreThreshold?: number }
  image | object | optional | Image redaction config | { scoreThreshold?: number, faces?: FaceConfig }
  pdf | object | optional | PDF redaction config | { scoreThreshold?: number, maxPages?: number }
  preview | object | optional | Preview config | { includeRedactedMedia?: boolean }
- Example JSON:
```json
{
  "jsonMode": {"enabled": true, "scoreThreshold": 0.35},
  "image": {"scoreThreshold": 0.4, "faces": {"blur": true}},
  "pdf": {"scoreThreshold": 0.35, "maxPages": 20},
  "preview": {"includeRedactedMedia": false}
}
```

### PiiPreviewRequest
- Description: Request body for POST /pii/preview (camelCase).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  userId | string | required | Hashed user ID or wallet address | min length 10
  chatId | string | required | Chat identifier | min length 10
  modelId | string | required | Model identifier | gpt-5.1, gpt-5.2, grok-4-1-fast-reasoning, claude-sonnet-4-5, claude-opus-4-5, gemini-3-pro-preview; legacy: gemini-2.5-pro, gemini-2.5-flash (mapped to gemini-3-pro-preview)
  message | PromptMessage | required | Message to send | See PromptMessage
  context | string | optional | Prior context string | Not specified in input
  tools | array | optional | Tool list (strings or PromptTool objects) | Not specified in input
  images | array | optional | Image inputs | Max 5
  pdfs | array | optional | PDF inputs | Max 3; total <= 35 MB
  urls | array | optional | URL context list (Gemini) | Not specified in input
  attachmentIds | array | optional | Attachment ids (OpenAI) | Not specified in input
  skipPiiRedaction | boolean|object | optional | Toggle PII redaction | true/false or { text?: boolean, pdf?: boolean, image?: boolean }
  piiEntities | array | optional | PII entity types to redact | Uppercase strings; see notes in /prompt
  piiConfig | PiiConfig | optional | Redaction configuration | See PiiConfig
  noPiiRedaction | boolean | optional | Legacy toggle (skip text PII) | Not specified in input
- Example JSON:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "chatId": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85",
  "modelId": "gpt-5.2",
  "message": {
    "id": "b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9",
    "content": "My email is john@example.com",
    "role": "user",
    "createdAt": 1766282400000
  },
  "skipPiiRedaction": {"text": false, "pdf": false, "image": false},
  "piiEntities": ["EMAIL_ADDRESS"],
  "piiConfig": {"preview": {"includeRedactedMedia": false}}
}
```

### PromptRequest
- Description: Request body for POST /prompt (camelCase).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  userId | string | required | Hashed user ID or wallet address | min length 10
  chatId | string | required | Chat identifier | min length 10
  modelId | string | required | Model identifier | gpt-5.1, gpt-5.2, grok-4-1-fast-reasoning, claude-sonnet-4-5, claude-opus-4-5, gemini-3-pro-preview; legacy: gemini-2.5-pro, gemini-2.5-flash
  message | PromptMessage | required | Message to send | See PromptMessage
  context | string | optional | Prior context string | Not specified in input
  tools | array | optional | Tool list (strings or PromptTool objects) | Not specified in input
  images | array | optional | Image inputs | Max 5
  pdfs | array | optional | PDF inputs | Max 3; total <= 35 MB
  urls | array | optional | URL context list (Gemini) | Not specified in input
  attachmentIds | array | optional | Attachment ids (OpenAI) | Not specified in input
  skipPiiRedaction | boolean|object | optional | Toggle PII redaction | true/false or { text?: boolean, pdf?: boolean, image?: boolean }
  piiEntities | array | optional | PII entity types to redact | Uppercase strings; see notes in /prompt
  piiConfig | PiiConfig | optional | Redaction configuration | See PiiConfig
  noPiiRedaction | boolean | optional | Legacy toggle (skip text PII) | Not specified in input
  noSave | boolean | optional | Skip chat persistence | Not specified in input
  piiDraftId | string | optional | Draft id from /pii/preview | Not specified in input
  piiApprovalToken | string | optional | Approval token from /pii/approve | Not specified in input
- Example JSON:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "chatId": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85",
  "modelId": "gpt-5.2",
  "message": {
    "id": "b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9",
    "content": "Summarize this.",
    "role": "user",
    "createdAt": 1766282400000
  },
  "piiDraftId": "5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99",
  "piiApprovalToken": "v1.5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99.1766283000000.abcdef..."
}
```

### PiiPreviewResponse
- Description: Response from POST /pii/preview.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  draftId | string | required | Draft id (server-generated UUID) | Not specified in input
  expiresAt | number | required | Draft expiration time (ms) | Not specified in input
  draftDigest | string | required | Digest of send-ready payload | Not specified in input
  preview | object | required | Preview of upstream payload | See fields below
  piiParameters | object | required | Placeholder map for PII | Key=placeholder, value=original text
- Example JSON:
```json
{
  "draftId": "5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99",
  "expiresAt": 1766283000000,
  "draftDigest": "e3b0c44298fc1c149afbf4c8996fb924...",
  "preview": {
    "provider": "openai",
    "modelId": "gpt-5.2",
    "cleanPrompt": "My email is <EMAIL_ADDRESS_1>",
    "contentForModel": [{"type": "input_text", "text": "My email is <EMAIL_ADDRESS_1>"}],
    "normalizedTools": [{"type": "web_search"}]
  },
  "piiParameters": {"<EMAIL_ADDRESS_1>": "john@example.com"}
}
```

### PiiApproveRequest
- Description: Request body for POST /pii/approve.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  draftId | string | required | Draft id returned by /pii/preview | Not specified in input
  clientDigest | string | optional | Client-side digest for mismatch checking | Not specified in input
- Example JSON:
```json
{
  "draftId": "5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99",
  "clientDigest": "e3b0c44298fc1c149afbf4c8996fb924..."
}
```

### PiiApproveResponse
- Description: Response from POST /pii/approve.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  draftId | string | required | Draft id | Not specified in input
  expiresAt | number | required | Draft expiration time (ms) | Not specified in input
  approvalToken | string | required | Approval token (HMAC) | Not specified in input
- Example JSON:
```json
{
  "draftId": "5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99",
  "expiresAt": 1766283000000,
  "approvalToken": "v1.5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99.1766283000000.abcdef..."
}
```

### PromptLimitReachedResponse
- Description: Non-stream response from POST /prompt when spend cap is reached before streaming begins.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  limitReached | boolean | required | Indicates spend limit reached | true
  timeUntilReset | number | required | Milliseconds until reset | >= 0
  daysUntilReset | number | required | Days until reset | >= 0
- Example JSON:
```json
{
  "limitReached": true,
  "timeUntilReset": 1209600000,
  "daysUntilReset": 14
}
```

### PromptStreamStartEvent
- Description: First NDJSON line from /prompt stream.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  piiParameters | object | required | Placeholder map | Key=placeholder, value=original text
  assistantMessageId | string | required | Server-generated assistant message id | Not specified in input
  requestId | string | required | Correlation id | UUID-like
- Example JSON:
```json
{
  "piiParameters": {"<EMAIL_ADDRESS_1>": "john@example.com"},
  "assistantMessageId": "8b0a8f55-2f27-4f0a-93c4-9d7b2b8f4b1e",
  "requestId": "d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"
}
```

### PromptStreamChunkEvent
- Description: Word-chunk NDJSON line from /prompt stream.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  w | array | required | Array of word tokens | Array of strings
  requestId | string | required | Correlation id | UUID-like
- Example JSON:
```json
{
  "w": ["Hello", "world"],
  "requestId": "d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"
}
```

### PromptStreamStatusEvent
- Description: Optional status NDJSON line from /prompt stream (slow first token).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  status | string | required | Status string | "stillWorking"
  ttftMs | number | required | Time-to-first-token ms | Not specified in input
  requestId | string | required | Correlation id | UUID-like
- Example JSON:
```json
{
  "status": "stillWorking",
  "ttftMs": 10234,
  "requestId": "d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"
}
```

### PromptStreamErrorEvent
- Description: Error NDJSON line from /prompt stream.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  error | object | required | Error object | { code: string, message: string }
  requestId | string | required | Correlation id | UUID-like
- Example JSON:
```json
{
  "error": {"code": "OPENAI_RATE_LIMIT", "message": "Rate limit"},
  "requestId": "d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"
}
```

### PromptStreamFinalEvent
- Description: Final NDJSON line from /prompt stream.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  complete | boolean | required | Completion indicator | true
  assistantMessage | AssistantMessage | required | Final assistant message | See AssistantMessage
  limitReached | boolean | optional | True if midstream cap hit | Not specified in input
  requestId | string | required | Correlation id | UUID-like
  persistence | object | optional | Persistence status | { status: pending|saved|skipped }
  geminiMetadata | object | optional | Gemini metadata | See GeminiMetadata
- Example JSON:
```json
{
  "complete": true,
  "assistantMessage": {
    "id": "8b0a8f55-2f27-4f0a-93c4-9d7b2b8f4b1e",
    "content": "Here is a summary...",
    "summary": "Previously, we talked about...",
    "model_id": "gpt-5.2",
    "role": "assistant",
    "created_at": 1766282405000
  },
  "limitReached": false,
  "requestId": "d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6",
  "persistence": {"status": "pending"}
}
```

### ChatMessage
- Description: Stored chat message object (snake_case) returned by /chat.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  id | string | required | Message id | Not specified in input
  content | string | required | Message content | Not specified in input
  role | string | required | Message role | user or assistant
  created_at | number | required | Unix epoch ms | Not specified in input
  summary | string | optional | Summary (assistant only) | Not specified in input
  model_id | string | optional | Model ID (assistant only) | See PromptRequest.modelId
- Example JSON:
```json
{
  "id": "b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9",
  "content": "Hello",
  "role": "user",
  "created_at": 1766282400000
}
```

### Chat
- Description: Chat document returned by GET /chat.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  messages | array | required | List of chat messages | Array of ChatMessage
  pii_parameters | object | required | Placeholder map for PII | Key=placeholder, value=original text
- Example JSON:
```json
{
  "messages": [
    {"id": "1", "content": "Hi", "role": "user", "created_at": 1766282400000}
  ],
  "pii_parameters": {"<EMAIL_ADDRESS_1>": "john@example.com"}
}
```

### ChatHistoryItem
- Description: Entry returned by GET /chat-history.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  id | string | required | Chat id | Not specified in input
  title | string | required | Generated title | Not specified in input
  created_at | number | required | Unix epoch ms | Not specified in input
  updated_at | number | required | Unix epoch ms | Not specified in input
- Example JSON:
```json
{
  "id": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85",
  "title": "Document summary",
  "created_at": 1766282400000,
  "updated_at": 1766282460000
}
```

### SubscriptionStatus
- Description: Subscription status returned by /subscription-status and /api/mobile/subscription-status (snake_case).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  has_subscription | boolean | required | Whether subscription is active | Not specified in input
  status | string | optional | Stripe/Apple status | Not specified in input
  subscription_id | string | optional | Provider subscription id | Not specified in input
  expires_at | number | optional | Expiration (ms) | Not specified in input
  plan_id | string | optional | Stripe price id | Not specified in input
  tier | string | required | Derived tier | free, basic, pro
  cancel_at_period_end | boolean | required | Cancel at period end | Not specified in input
  cancel_at | number | optional | Cancel timestamp (ms) | Not specified in input
  has_pending_update | boolean | required | Pending update flag | Not specified in input
  ui_state | string | required | UI state string | Not specified in input
  previous_plan_id | string | optional | Previous plan id | Not specified in input
  previous_tier | string | optional | Previous tier | Not specified in input
  plan_change | string | optional | upgrade or downgrade | Not specified in input
  plan_changed_at | number | optional | Plan change time (ms) | Not specified in input
  current_period_end | number | optional | Period end (ms) | Not specified in input
  current_period_start | number | optional | Period start (ms) | Not specified in input
  provider | string | required | stripe or apple | Not specified in input
  updated_at | number | optional | Last updated time (ms) | Not specified in input
  apple | object | optional | Apple metadata | { environment, original_transaction_id }
- Example JSON:
```json
{
  "has_subscription": true,
  "status": "active",
  "subscription_id": "sub_123",
  "expires_at": 1768888000000,
  "plan_id": "price_abc",
  "tier": "pro",
  "cancel_at_period_end": false,
  "cancel_at": null,
  "has_pending_update": false,
  "ui_state": "subscribed_pro",
  "previous_plan_id": null,
  "previous_tier": null,
  "plan_change": null,
  "plan_changed_at": null,
  "current_period_end": 1768888000000,
  "current_period_start": 1766296000000,
  "provider": "stripe",
  "updated_at": 1766296005000
}
```

### StripePriceListResponse
- Description: Response from GET /stripe/prices.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  prices | object | required | Map of tier to price id | Includes configured tiers; free usually omitted
- Example JSON:
```json
{
  "prices": {"basic": "price_basic", "pro": "price_pro"}
}
```

### StripePriceDetailsResponse
- Description: Response from GET /stripe/price-details.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  prices | object | required | Map of tier to price details | Not specified in input
- Example JSON:
```json
{
  "prices": {
    "basic": {
      "id": "price_basic",
      "unit_amount": 999,
      "currency": "usd",
      "recurring": {"interval": "month", "interval_count": 1},
      "nickname": "Basic",
      "product": "prod_123"
    }
  }
}
```

### StripeCheckoutSessionRequest
- Description: Request body for POST /stripe/create-checkout-session and POST /api/subscribe.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  userId | string | required | Hashed user id | min length 10
  priceId | string | optional | Stripe price id | Must match configured tiers
  tier | string | optional | Tier to resolve to priceId | basic or pro
  walletAddress | string | optional | Wallet address for minting | 0x + 40 hex
  successRedirect | string | optional | Custom success URL | Must pass redirect allowlist
  cancelRedirect | string | optional | Custom cancel URL | Must pass redirect allowlist
- Example JSON:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "tier": "basic",
  "walletAddress": "0x817312E75736A5301e44BbD1A5d5377729890a18",
  "successRedirect": "https://pryv.xyz/success",
  "cancelRedirect": "https://pryv.xyz/chat?payment=cancelled"
}
```

### StripeCheckoutSessionResponse
- Description: Response from POST /stripe/create-checkout-session.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  sessionId | string | required | Stripe checkout session id | Not specified in input
  url | string | required | Hosted checkout URL | Not specified in input
- Example JSON:
```json
{
  "sessionId": "cs_test_123",
  "url": "https://checkout.stripe.com/c/pay/cs_test_123"
}
```

### StripePortalSessionRequest
- Description: Request body for POST /stripe/create-portal-session.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  userId | string | optional | Hashed user id | Required if subscriptionId not provided
  subscriptionId | string | optional | Stripe subscription id | Required if userId not provided
  returnUrl | string | optional | Return URL after portal | Must pass redirect allowlist
- Example JSON:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "returnUrl": "https://pryv.xyz/manage"
}
```

### StripePortalSessionResponse
- Description: Response from POST /stripe/create-portal-session.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  url | string | required | Stripe billing portal URL | Not specified in input
- Example JSON:
```json
{
  "url": "https://billing.stripe.com/session/abc"
}
```

### StripeUserDataResponse
- Description: Response from GET /stripe/user-data/<user_id> (snake_case).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  user_id | string | required | Hashed user id | Not specified in input
  subscription | object | optional | Stored subscription record | Stripe or Apple JSON; not specified in input
  has_active_subscription | boolean | required | Active subscription flag | Not specified in input
- Example JSON:
```json
{
  "user_id": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "subscription": {"status": "active"},
  "has_active_subscription": true
}
```

### AppleIapVerifyRequest
- Description: Request body for POST /apple-iap/verify.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  userId | string | required | Hashed user id | min length 10
  signedTransaction | string | required | StoreKit signed transaction (JWS) | Not specified in input
  productId | string | required | Apple product id | Not specified in input
  walletAddress | string | optional | Wallet for minting | 0x + 40 hex
  environment | string | optional | Sandbox or Production | Default Production
  appAccountToken | string | optional | App account token UUID | Not specified in input
- Example JSON:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "signedTransaction": "eyJhbGciOi...",
  "productId": "pryv.pro",
  "environment": "Production"
}
```

### AppleIapNotificationRequest
- Description: Request body for POST /apple-iap/notifications.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  signedPayload | string | required | App Store Server Notification v2 signed payload | Not specified in input
- Example JSON:
```json
{
  "signedPayload": "eyJhbGciOi..."
}
```

### AppleIapNotificationResponse
- Description: Response from POST /apple-iap/notifications.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  ok | boolean | required | Always true on successful receipt | Not specified in input
  warning | string | optional | Warning string | Not specified in input
  error | string | optional | Error string (still 200) | Not specified in input
- Example JSON:
```json
{
  "ok": true,
  "warning": "user not found"
}
```

### MintSimulateResponse
- Description: Response from GET /mint/simulate.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  configured | boolean | required | Minting configuration status | Not specified in input
  target_address | string | optional | Target wallet | Not specified in input
  nft_basic | object | optional | Basic NFT config | Not specified in input
  nft_pro | object | optional | Pro NFT config | Not specified in input
  pryv_token | string | optional | Token address | Not specified in input
  pryv_amounts | object | optional | Token amounts | Not specified in input
  chain_id | number | required | Chain id | Not specified in input
  rpc_url | string | optional | Masked RPC URL | Not specified in input
  minting_enabled | boolean | required | Minting enabled flag | Not specified in input
- Example JSON:
```json
{
  "configured": true,
  "target_address": "0x817312E75736A5301e44BbD1A5d5377729890a18",
  "nft_basic": {"address": "0x...", "token_id": 1},
  "nft_pro": {"address": "0x...", "token_id": 2},
  "pryv_token": "0x...",
  "pryv_amounts": {"basic": "100", "pro": "200"},
  "chain_id": 466,
  "rpc_url": "https://rpc.example/...",
  "minting_enabled": true
}
```

### MintAwardStatusResponse
- Description: Response from GET /mint/award-status/<wallet_address>.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  wallet_address | string | required | Wallet address | 0x + 40 hex
  awards | array | required | Award records | Not specified in input
  count | number | required | Number of awards | Not specified in input
- Example JSON:
```json
{
  "wallet_address": "0x817312E75736A5301e44BbD1A5d5377729890a18",
  "awards": [],
  "count": 0
}
```

### GeminiMetadata
- Description: Metadata returned by GET /prompt/metadata or attached to /prompt final stream line.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  unknown | object | optional | Not specified in input | Not specified in input
- Example JSON:
```json
{}
```

### FileUploadResponse
- Description: Planned response from POST /files/upload (docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  fileId | string | required | Uploaded file id | Not specified in input
  filename | string | required | Original filename | Not specified in input
  sizeBytes | number | required | File size in bytes | Not specified in input
  uploadTime | number | required | Upload time (ms) | Not specified in input
- Example JSON:
```json
{
  "fileId": "file-abc123",
  "filename": "document.pdf",
  "sizeBytes": 12345,
  "uploadTime": 1234567890
}
```

### FileListResponse
- Description: Planned response from GET /files.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  files | array | required | List of file metadata | Not specified in input
  totalSizeBytes | number | required | Total size of files | Not specified in input
- Example JSON:
```json
{
  "files": [
    {
      "fileId": "file-abc123",
      "filename": "document.pdf",
      "uploadTime": 1234567890,
      "sizeBytes": 12345,
      "purpose": "file_search",
      "mimeType": "application/pdf"
    }
  ],
  "totalSizeBytes": 12345
}
```

### ImageGenerateRequest
- Description: Planned request body for POST /images/generate.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  prompt | string | required | Image prompt | Not specified in input
  userId | string | required | Hashed user id | Not specified in input
  size | string | required | Image size | Example: 1024x1024
  model | string | required | Image model id | Example: gpt-image-1
- Example JSON:
```json
{
  "prompt": "A cozy reading nook",
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "size": "1024x1024",
  "model": "gpt-image-1"
}
```

### ImageGenerateResponse
- Description: Planned response from POST /images/generate.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  imageUrl | string | required | Generated image URL | Not specified in input
  cost | number | required | Cost in USD | Not specified in input
  createdAt | number | required | Creation time (ms) | Not specified in input
- Example JSON:
```json
{
  "imageUrl": "https://example.com/image.png",
  "cost": 0.04,
  "createdAt": 1234567890
}
```

### ImageHistoryResponse
- Description: Planned response from GET /images/history.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  images | array | required | Image history records | Not specified in input
- Example JSON:
```json
{
  "images": [
    {
      "imageUrl": "https://example.com/image.png",
      "prompt": "A cozy reading nook",
      "size": "1024x1024",
      "cost": 0.04,
      "createdAt": 1234567890
    }
  ]
}
```

### PromptStructuredRequest
- Description: Planned request body for POST /prompt/structured.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  prompt | string | required | Prompt string | Not specified in input
  userId | string | required | Hashed user id | Not specified in input
  modelId | string | required | Model id | See PromptRequest.modelId
  schema | object | required | JSON schema descriptor | Not specified in input
- Example JSON:
```json
{
  "prompt": "Extract key information from this text",
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "modelId": "gpt-5.2",
  "schema": {
    "name": "DataExtraction",
    "schema": {
      "type": "object",
      "properties": {
        "entities": {"type": "array"},
        "summary": {"type": "string"}
      },
      "required": ["entities", "summary"]
    }
  }
}
```

### PromptStructuredResponse
- Description: Planned response from POST /prompt/structured.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  result | object | required | Structured output | Not specified in input
  cost | number | required | Cost in USD | Not specified in input
- Example JSON:
```json
{
  "result": {"entities": [], "summary": "..."},
  "cost": 0.002
}
```

### OpenAIChatCompletionRequest
- Description: Planned request body for POST /v1/chat/completions.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  model | string | required | Model id | See PromptRequest.modelId
  messages | array | required | OpenAI message list | Not specified in input
  stream | boolean | optional | Stream response with SSE | Not specified in input
  temperature | number | optional | Sampling temperature | Not specified in input
  max_tokens | number | optional | Output token cap | Not specified in input
  tools | array | optional | Tool list | Not specified in input
  urls | array | optional | URL context list | Not specified in input
  pdfs | array | optional | PDF list | Not specified in input
  skip_pii_redaction | boolean|object | optional | PII redaction toggle | Not specified in input
  pii_entities | array | optional | PII entity list | Not specified in input
- Example JSON:
```json
{
  "model": "gpt-5.2",
  "messages": [{"role": "user", "content": "Hello"}],
  "stream": false,
  "temperature": 0.7,
  "max_tokens": 1000
}
```

### OpenAIChatCompletionResponse
- Description: Planned response from POST /v1/chat/completions.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  id | string | required | Completion id | Not specified in input
  object | string | required | Object type | chat.completion
  created | number | required | Unix timestamp (seconds) | Not specified in input
  model | string | required | Model id | Not specified in input
  choices | array | required | Completion choices | Not specified in input
  usage | object | required | Token usage | Not specified in input
- Example JSON:
```json
{
  "id": "chatcmpl-123",
  "object": "chat.completion",
  "created": 1677652288,
  "model": "gpt-5.2",
  "choices": [{
    "index": 0,
    "message": {"role": "assistant", "content": "Hello!"},
    "finish_reason": "stop"
  }],
  "usage": {"prompt_tokens": 9, "completion_tokens": 12, "total_tokens": 21}
}
```

### OpenAIModelListResponse
- Description: Planned response from GET /v1/models.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  object | string | required | Object type | list
  data | array | required | Model list | Not specified in input
- Example JSON:
```json
{
  "object": "list",
  "data": [
    {"id": "gpt-5.1", "object": "model", "created": 1677610602, "owned_by": "pryv"}
  ]
}
```

### ApiKeyCreateRequest
- Description: Planned request body for POST /api/v1/keys.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  walletAddress | string | required | Wallet address for signature auth | 0x + 40 hex
  message | string | required | Signed message with nonce and timestamp | Must be recent; anti-replay required
  signature | string | required | Wallet signature | EIP-191 personal sign
  name | string | required | API key name | Not specified in input
  rate_limit_rpm | number | optional | Requests per minute | Not specified in input
  rate_limit_tpm | number | optional | Tokens per minute | Not specified in input
  daily_spend_limit_usd | number | optional | Daily spend cap | Not specified in input
- Example JSON:
```json
{
  "walletAddress": "0x817312E75736A5301e44BbD1A5d5377729890a18",
  "message": "Pryv API key mgmt | action=create | keyId= | nonce=... | ts=...",
  "signature": "0x...",
  "name": "My API Key",
  "rate_limit_rpm": 100,
  "rate_limit_tpm": 200000
}
```

### ApiKeyCreateResponse
- Description: Planned response from POST /api/v1/keys.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  api_key | string | required | Newly created API key (shown once) | Prefix pryv_
  key_id | string | required | Key identifier | Not specified in input
  created_at | number | required | Creation time (ms) | Not specified in input
- Example JSON:
```json
{
  "api_key": "pryv_abc123...",
  "key_id": "key_xyz789",
  "created_at": 1677652288000
}
```

### ApiKeyListResponse
- Description: Planned response from GET /api/v1/keys.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  keys | array | required | API key metadata list | Not specified in input
- Example JSON:
```json
{
  "keys": [
    {
      "key_id": "key_xyz789",
      "name": "My API Key",
      "created_at": 1677652288000,
      "last_used_at": 1677652400000,
      "rate_limit_rpm": 100,
      "rate_limit_tpm": 200000,
      "is_active": true
    }
  ]
}
```

### ApiKeyUsageResponse
- Description: Planned response from GET /api/v1/keys/{key_id}/usage.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  usage | array | required | Usage records | Not specified in input
  total_cost | number | required | Total cost in USD | Not specified in input
  total_requests | number | required | Total requests | Not specified in input
- Example JSON:
```json
{
  "usage": [
    {
      "key_id": "key_xyz789",
      "timestamp": 1677652288000,
      "model_id": "gpt-5.2",
      "input_tokens": 10,
      "output_tokens": 20,
      "cost_usd": 0.00025
    }
  ],
  "total_cost": 1.25,
  "total_requests": 50
}
```
## Endpoints

### Root

#### GET /
**Summary:** Serve the main HTML page.
**Description:** Renders templates/index.html with a debug flag.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - HTML page
  - Content-Type(s): text/html
  - Schema: Not specified in input
  - Example response body: Not specified in input

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i https://<host>/
```

### network-hardening-playbook.md

#### GET /network-hardening-playbook.md
**Summary:** Serve the network hardening playbook markdown.
**Description:** Returns the server's network-hardening-playbook.md file.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Markdown file
  - Content-Type(s): text/markdown
  - Schema: Not specified in input
  - Example response body: Not specified in input

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i https://<host>/network-hardening-playbook.md
```

### health

#### GET /health/presidio
**Summary:** Report Presidio dependency availability.
**Description:** Returns whether spaCy model and Tesseract OCR are available.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Dependency status
  - Content-Type(s): application/json
  - Schema: { spacyModel: boolean, tesseract: boolean }
  - Example response body:
```json
{
  "spacyModel": true,
  "tesseract": true
}
```

**Errors**
- Not specified in input (endpoint always returns 200 with boolean flags)

**Examples**
- cURL example:
```bash
curl -i https://<host>/health/presidio
```

### user-hash

#### GET /user-hash
**Summary:** Verify a wallet signature and return a user hash.
**Description:** Verifies an EIP-191 personal-sign signature and returns a salted SHA-256 hash of the wallet address.
**Auth required:** Yes - wallet signature in query parameters
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `walletAddress` (string) - required - Wallet address (0x...) - No explicit validation in endpoint
  - `message` (string) - required - Signed message - Not specified in input
  - `signature` (string) - required - Signature of message - Not specified in input
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - User hash
  - Content-Type(s): application/json
  - Schema: UserHashResponse
  - Example response body:
```json
{
  "userHash": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
}
```
- **400** - Missing or invalid parameters
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Missing or invalid parameters."}
```
- **403** - Signature verification failed
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Failed to verify."}
```

**Errors**
- 400 Missing or invalid parameters
- 403 Failed to verify signature

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/user-hash?walletAddress=0x817312E75736A5301e44BbD1A5d5377729890a18&message=Sign%20in%20to%20Pryv&signature=0x..."
```

### user

#### GET /user
**Summary:** Get public user summary and spend limits.
**Description:** Returns tier, spend usage, and computed requestsLeft for models used by the user.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `userHash` (string) - required - Hashed user id (or raw wallet address) - If 0x... wallet is provided, the server hashes it
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - User summary
  - Content-Type(s): application/json
  - Schema: UserResponse
  - Example response body:
```json
{
  "user": {
    "tier": "basic",
    "requestsLeft": {"gpt-5.2": 14},
    "usdSpentInPeriod": 3.2,
    "maxUsdSpent": 20,
    "usdLeftInPeriod": 16.8,
    "timeUntilReset": 1209600000,
    "daysUntilReset": 14
  }
}
```

**Errors**
- Not specified in input (invalid userHash may raise server error)

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/user?userHash=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
```

### account

#### DELETE /account
**Summary:** Permanently delete a user account and related data.
**Description:** Deletes chats, chat history, subscription records, and user profile.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: DeleteAccountRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | DeleteAccountRequest | required | Account deletion payload | See DeleteAccountRequest
  - Example JSON body:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "confirm": "DELETE"
}
```

**Responses**
- **200** - Deletion result (success or partial success)
  - Content-Type(s): application/json
  - Schema: DeleteAccountResponse
  - Example response body:
```json
{
  "success": true,
  "message": "Account and all associated data have been deleted",
  "deleted": {
    "chats": 12,
    "chatHistory": true,
    "subscription": true,
    "user": true
  }
}
```
- **400** - Validation error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "userId is required and must be a valid user ID"}
```
- **500** - Server error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "An error occurred while deleting the account"}
```

**Errors**
- 400 Missing or invalid userId
- 400 Invalid confirmation value
- 500 Unexpected server error

**Examples**
- cURL example:
```bash
curl -i -X DELETE https://<host>/account \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","confirm":"DELETE"}'
```

### pii

#### OPTIONS /pii/preview
**Summary:** CORS preflight for /pii/preview.
**Description:** Returns Access-Control-* headers for browsers.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Access-Control-Request-Headers (optional)
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **204** - No content
  - Content-Type(s): Not specified in input
  - Schema: Not specified in input
  - Example response body: Not applicable

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i -X OPTIONS https://<host>/pii/preview \
  -H "Origin: https://pryv.xyz" \
  -H "Access-Control-Request-Headers: Content-Type, Authorization, X-Request-Id"
```

#### OPTIONS /pii/approve
**Summary:** CORS preflight for /pii/approve.
**Description:** Returns Access-Control-* headers for browsers.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Access-Control-Request-Headers (optional)
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **204** - No content
  - Content-Type(s): Not specified in input
  - Schema: Not specified in input
  - Example response body: Not applicable

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i -X OPTIONS https://<host>/pii/approve \
  -H "Origin: https://pryv.xyz" \
  -H "Access-Control-Request-Headers: Content-Type, Authorization, X-Request-Id"
```

#### POST /pii/preview
**Summary:** Preview redacted payload without sending to providers.
**Description:** Builds a send-ready payload, returns a draftId/digest, and a preview; nothing is persisted.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: PiiPreviewRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | PiiPreviewRequest | required | Preview payload | See PiiPreviewRequest
  - Example JSON body:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "chatId": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85",
  "modelId": "gpt-5.2",
  "message": {
    "id": "b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9",
    "content": "My email is john@example.com",
    "role": "user",
    "createdAt": 1766282400000
  },
  "piiEntities": ["EMAIL_ADDRESS"],
  "piiConfig": {"preview": {"includeRedactedMedia": false}}
}
```

**Responses**
- **200** - Preview created
  - Content-Type(s): application/json
  - Schema: PiiPreviewResponse
  - Example response body:
```json
{
  "draftId": "5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99",
  "expiresAt": 1766283000000,
  "draftDigest": "e3b0c44298fc1c149afbf4c8996fb924...",
  "preview": {
    "provider": "openai",
    "modelId": "gpt-5.2",
    "cleanPrompt": "My email is <EMAIL_ADDRESS_1>",
    "contentForModel": [{"type": "input_text", "text": "My email is <EMAIL_ADDRESS_1>"}],
    "normalizedTools": [{"type": "web_search"}]
  },
  "piiParameters": {"<EMAIL_ADDRESS_1>": "john@example.com"}
}
```
- **400** - Validation error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Missing parameters.", "code": "MISSING_PARAMETERS"}
```
- **404** - Draft not found (not applicable here)
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body: Not applicable

**Errors**
- INVALID_CONTENT_TYPE
- MISSING_PARAMETERS
- INVALID_MESSAGE
- INVALID_PARAMETERS
- MODEL_NOT_VISION_CAPABLE
- TOO_MANY_IMAGES
- INVALID_IMAGE_ITEM
- MISSING_IMAGE_URL
- INVALID_IMAGE_DETAIL
- IMAGE_TOO_LARGE
- IMAGE_URL_TOO_LONG
- UNSUPPORTED_IMAGE_URL_SCHEME
- MODEL_NOT_PDF_CAPABLE
- PDFS_NOT_ARRAY
- TOO_MANY_PDFS
- INVALID_PDF_ITEM
- PDF_TOO_LARGE
- PDF_TOO_MANY_PAGES
- PDFS_TOO_LARGE
- PDF_REDACTION_FAILED

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/pii/preview \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","chatId":"0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85","modelId":"gpt-5.2","message":{"id":"b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9","content":"My email is john@example.com","role":"user","createdAt":1766282400000}}'
```

**Changelog / Notes**
- Drafts are stored in-memory per process; /pii/preview -> /pii/approve -> /prompt must hit the same instance.

#### POST /pii/approve
**Summary:** Approve a PII preview draft.
**Description:** Validates a draftId and returns an approval token.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: PiiApproveRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | PiiApproveRequest | required | Draft approval payload | See PiiApproveRequest
  - Example JSON body:
```json
{
  "draftId": "5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99",
  "clientDigest": "e3b0c44298fc1c149afbf4c8996fb924..."
}
```

**Responses**
- **200** - Approval token
  - Content-Type(s): application/json
  - Schema: PiiApproveResponse
  - Example response body:
```json
{
  "draftId": "5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99",
  "expiresAt": 1766283000000,
  "approvalToken": "v1.5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99.1766283000000.abcdef..."
}
```
- **400** - Missing draftId or content type
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "draftId is required", "code": "MISSING_DRAFT_ID"}
```
- **404** - Draft not found
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "draft not found", "code": "DRAFT_NOT_FOUND"}
```
- **410** - Draft expired
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "draft expired", "code": "DRAFT_EXPIRED"}
```
- **409** - Draft digest mismatch
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "draft digest mismatch", "code": "DRAFT_DIGEST_MISMATCH"}
```

**Errors**
- INVALID_CONTENT_TYPE
- MISSING_DRAFT_ID
- DRAFT_NOT_FOUND
- DRAFT_EXPIRED
- DRAFT_INVALID
- DRAFT_DIGEST_MISMATCH

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/pii/approve \
  -H "Content-Type: application/json" \
  -d '{"draftId":"5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99"}'
```

### prompt

#### OPTIONS /prompt
**Summary:** CORS preflight for /prompt.
**Description:** Returns Access-Control-* headers for browsers.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Access-Control-Request-Headers (optional)
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **204** - No content
  - Content-Type(s): Not specified in input
  - Schema: Not specified in input
  - Example response body: Not applicable

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i -X OPTIONS https://<host>/prompt \
  -H "Origin: https://pryv.xyz" \
  -H "Access-Control-Request-Headers: Content-Type, Authorization, X-Request-Id"
```

#### POST /prompt
**Summary:** Stream AI chat responses with PII redaction and spend limits.
**Description:** Validates request, redacts PII, enforces spend caps, and streams NDJSON events.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input (spend caps enforced)

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
  - X-Request-Id: optional correlation id
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: PromptRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | PromptRequest | required | Prompt payload | See PromptRequest
  - Example JSON body:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "chatId": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85",
  "modelId": "gpt-5.2",
  "message": {
    "id": "b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9",
    "content": "Summarize this.",
    "role": "user",
    "createdAt": 1766282400000
  },
  "skipPiiRedaction": {"text": false, "pdf": false, "image": false},
  "piiEntities": ["EMAIL_ADDRESS"],
  "piiConfig": {"image": {"scoreThreshold": 0.4}}
}
```

**Responses**
- **200** - NDJSON stream of events
  - Content-Type(s): application/x-ndjson
  - Schema (concise): PromptStreamStartEvent | PromptStreamChunkEvent | PromptStreamStatusEvent | PromptStreamErrorEvent | PromptStreamFinalEvent
  - Example response body:
```json
{"piiParameters":{"<EMAIL_ADDRESS_1>":"john@example.com"},"assistantMessageId":"8b0a8f55-2f27-4f0a-93c4-9d7b2b8f4b1e","requestId":"d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"}
{"w":["Here","is","your","summary"],"requestId":"d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"}
{"complete":true,"assistantMessage":{"id":"8b0a8f55-2f27-4f0a-93c4-9d7b2b8f4b1e","content":"Here is your summary","summary":"Previously, we talked about...","model_id":"gpt-5.2","role":"assistant","created_at":1766282405000},"limitReached":false,"requestId":"d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"}
```
- **200** - Spend cap reached before streaming
  - Content-Type(s): application/json
  - Schema: PromptLimitReachedResponse
  - Example response body:
```json
{"limitReached": true, "timeUntilReset": 1209600000, "daysUntilReset": 14}
```
- **400** - Validation error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Invalid parameters.", "code": "INVALID_PARAMETERS"}
```
- **404** - PII draft not found (when using piiDraftId)
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "draft not found", "code": "DRAFT_NOT_FOUND"}
```
- **410** - PII draft expired
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "draft expired", "code": "DRAFT_EXPIRED"}
```

**Errors**
- INVALID_CONTENT_TYPE
- MISSING_PARAMETERS
- MISSING_MESSAGE_FIELDS
- INVALID_PARAMETERS
- DRAFT_NOT_FOUND
- DRAFT_EXPIRED
- DRAFT_INVALID
- DRAFT_BINDING_MISMATCH
- DRAFT_MESSAGE_ID_MISMATCH
- DRAFT_MESSAGE_MISMATCH
- TOKEN_MISSING
- TOKEN_FORMAT_INVALID
- TOKEN_VERSION_UNSUPPORTED
- TOKEN_EXPIRES_INVALID
- TOKEN_EXPIRED
- TOKEN_SIGNATURE_INVALID
- TOKEN_VERIFY_ERROR
- MODEL_NOT_VISION_CAPABLE
- TOO_MANY_IMAGES
- INVALID_IMAGE_ITEM
- MISSING_IMAGE_URL
- INVALID_IMAGE_DETAIL
- IMAGE_TOO_LARGE
- IMAGE_URL_TOO_LONG
- UNSUPPORTED_IMAGE_URL_SCHEME
- MODEL_NOT_PDF_CAPABLE
- PDFS_NOT_ARRAY
- TOO_MANY_PDFS
- INVALID_PDF_ITEM
- PDF_TOO_LARGE
- PDF_TOO_MANY_PAGES
- PDFS_TOO_LARGE
- PDF_REDACTION_FAILED

**Examples**
- cURL example (streaming):
```bash
curl -N -X POST https://<host>/prompt \
  -H "Content-Type: application/json" \
  -H "X-Request-Id: d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","chatId":"0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85","modelId":"gpt-5.2","message":{"id":"b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9","content":"Summarize this.","role":"user","createdAt":1766282400000}}'
```

**Changelog / Notes**
- Legacy model ids gemini-2.5-pro and gemini-2.5-flash are accepted and mapped to gemini-3-pro-preview.
- Default piiEntities list conflicts across docs. Code (ai_functions.py) enables 24 entities by default; docs/api/FRONTEND_API_GUIDE.md lists 16. Use piiEntities to be explicit if this matters.
- docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md describes additional NDJSON event types (toolCall, fileSearch) not present in app.py.

#### GET /prompt/metadata
**Summary:** Fetch cached Gemini metadata for a request.
**Description:** Returns metadata stored for recent Gemini requests (ephemeral cache).
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `requestId` (string) - required - Request id from /prompt stream - Not specified in input
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Gemini metadata
  - Content-Type(s): application/json
  - Schema: GeminiMetadata
  - Example response body:
```json
{}
```
- **400** - Missing requestId
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "requestId is required"}
```
- **404** - Metadata not found
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "not found"}
```

**Errors**
- 400 requestId is required
- 404 not found

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/prompt/metadata?requestId=d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"
```

#### POST /prompt/structured
**Summary:** Planned structured-output prompt endpoint.
**Description:** Described in docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md; not present in app.py.
**Auth required:** Not specified in input
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: PromptStructuredRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | PromptStructuredRequest | required | Structured prompt payload | See PromptStructuredRequest
  - Example JSON body:
```json
{
  "prompt": "Extract key information from this text",
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "modelId": "gpt-5.2",
  "schema": {"name": "DataExtraction", "schema": {"type": "object"}}
}
```

**Responses**
- **200** - Structured response
  - Content-Type(s): application/json
  - Schema: PromptStructuredResponse
  - Example response body:
```json
{"result": {"entities": [], "summary": "..."}, "cost": 0.002}
```

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/prompt/structured \
  -H "Content-Type: application/json" \
  -d '{"prompt":"Extract key information","userId":"b3364e1...","modelId":"gpt-5.2","schema":{"name":"DataExtraction","schema":{"type":"object"}}}'
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.
### chat

#### GET /chat
**Summary:** Fetch a chat document for a user.
**Description:** Returns stored chat messages and pii_parameters for the given userId and chatId.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `userId` (string) - required - Hashed user id or wallet address - min length 10
  - `chatId` (string) - required - Chat id - min length 10
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Chat document
  - Content-Type(s): application/json
  - Schema: Chat
  - Example response body:
```json
{
  "messages": [
    {"id": "1", "content": "Hi", "role": "user", "created_at": 1766282400000}
  ],
  "pii_parameters": {"<EMAIL_ADDRESS_1>": "john@example.com"}
}
```

**Errors**
- Not specified in input (invalid ids may raise server error)

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/chat?userId=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac&chatId=0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85"
```

#### DELETE /chat
**Summary:** Delete a chat and remove it from history.
**Description:** Deletes chat data in Pinata/IPFS and removes it from chat-history.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: { userId: string, chatId: string }
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    userId | string | required | Hashed user id | min length 10
    chatId | string | required | Chat id | min length 10
  - Example JSON body:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "chatId": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85"
}
```

**Responses**
- **204** - Deleted
  - Content-Type(s): Not specified in input
  - Schema: Not applicable
  - Example response body: Not applicable
- **400** - Missing or invalid parameters
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Missing or invalid parameters."}
```

**Errors**
- 400 Missing or invalid parameters

**Examples**
- cURL example:
```bash
curl -i -X DELETE https://<host>/chat \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","chatId":"0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85"}'
```

### chat-history

#### GET /chat-history
**Summary:** List chat history for a user.
**Description:** Returns a list of chats (id, title, created_at, updated_at).
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `userId` (string) - required - Hashed user id or wallet address - min length 10
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Chat history
  - Content-Type(s): application/json
  - Schema: array of ChatHistoryItem
  - Example response body:
```json
[
  {
    "id": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85",
    "title": "Document summary",
    "created_at": 1766282400000,
    "updated_at": 1766282460000
  }
]
```

**Errors**
- Not specified in input (invalid userId may raise server error)

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/chat-history?userId=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
```

#### DELETE /chat-history
**Summary:** Delete all chat history for a user.
**Description:** Removes the chat history file from Pinata/IPFS.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: { userId: string }
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    userId | string | required | Hashed user id | min length 10
  - Example JSON body:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
}
```

**Responses**
- **204** - Deleted
  - Content-Type(s): Not specified in input
  - Schema: Not applicable
  - Example response body: Not applicable
- **400** - Missing or invalid parameters
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Missing or invalid parameters."}
```

**Errors**
- 400 Missing or invalid parameters

**Examples**
- cURL example:
```bash
curl -i -X DELETE https://<host>/chat-history \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"}'
```
### stripe

#### GET /stripe/prices
**Summary:** List configured Stripe price ids.
**Description:** Returns tier-to-priceId mapping from server configuration.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Price list
  - Content-Type(s): application/json
  - Schema: StripePriceListResponse
  - Example response body:
```json
{"prices": {"basic": "price_basic", "pro": "price_pro"}}
```
- **400** - Error fetching price ids
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "..."}
```

**Errors**
- 400 Price lookup error

**Examples**
- cURL example:
```bash
curl -i https://<host>/stripe/prices
```

#### GET /stripe/price-details
**Summary:** Fetch Stripe price details for configured tiers.
**Description:** Returns amount, currency, interval, and product metadata for each tier.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Price details
  - Content-Type(s): application/json
  - Schema: StripePriceDetailsResponse
  - Example response body:
```json
{
  "prices": {
    "basic": {
      "id": "price_basic",
      "unit_amount": 999,
      "currency": "usd",
      "recurring": {"interval": "month", "interval_count": 1},
      "nickname": "Basic",
      "product": "prod_123"
    }
  }
}
```
- **400** - Error fetching price details
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Failed to fetch price details"}
```

**Errors**
- 400 Stripe API error

**Examples**
- cURL example:
```bash
curl -i https://<host>/stripe/price-details
```

#### POST /stripe/create-checkout-session
**Summary:** Create a Stripe checkout session for subscriptions.
**Description:** Validates tier/priceId and creates a Stripe Checkout session with metadata.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: StripeCheckoutSessionRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | StripeCheckoutSessionRequest | required | Checkout session payload | See StripeCheckoutSessionRequest
  - Example JSON body:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "tier": "basic",
  "walletAddress": "0x817312E75736A5301e44BbD1A5d5377729890a18"
}
```

**Responses**
- **200** - Checkout session created
  - Content-Type(s): application/json
  - Schema: StripeCheckoutSessionResponse
  - Example response body:
```json
{"sessionId": "cs_test_123", "url": "https://checkout.stripe.com/c/pay/cs_test_123"}
```
- **400** - Validation or Stripe error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Invalid priceId"}
```

**Errors**
- 400 Missing userId or priceId/tier
- 400 Invalid walletAddress format
- 400 Invalid priceId or tier
- 400 Invalid successRedirect/cancelRedirect

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/stripe/create-checkout-session \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","tier":"basic"}'
```

#### POST /stripe/create-portal-session
**Summary:** Create a Stripe billing portal session.
**Description:** Generates a billing portal link for an existing Stripe customer.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: StripePortalSessionRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | StripePortalSessionRequest | required | Portal session payload | See StripePortalSessionRequest
  - Example JSON body:
```json
{"userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"}
```

**Responses**
- **200** - Portal session created
  - Content-Type(s): application/json
  - Schema: StripePortalSessionResponse
  - Example response body:
```json
{"url": "https://billing.stripe.com/session/abc"}
```
- **400** - Validation or Stripe error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Invalid returnUrl"}
```
- **404** - Subscription not found
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "No subscription found for user."}
```

**Errors**
- 400 Invalid returnUrl
- 400 Missing userId or subscriptionId
- 404 No subscription found

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/stripe/create-portal-session \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"}'
```

#### POST /stripe/webhook
**Summary:** Stripe webhook receiver.
**Description:** Verifies Stripe signatures (when not DEBUG) and stores subscription events.
**Auth required:** Yes - Stripe-Signature header
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Stripe-Signature (string) - required - Stripe webhook signature header - Not specified in input
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: Stripe event object
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | object | required | Stripe webhook event | Not specified in input
  - Example JSON body:
```json
{"type": "checkout.session.completed", "data": {"object": {"id": "cs_123"}}}
```

**Responses**
- **200** - Webhook processed
  - Content-Type(s): application/json
  - Schema: { status: string, event_type: string }
  - Example response body:
```json
{"status": "success", "event_type": "checkout.session.completed"}
```
- **400** - Missing or invalid signature / invalid payload
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Missing Stripe signature."}
```
- **500** - Internal error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "..."}
```

**Errors**
- 400 Missing Stripe signature
- 400 Invalid signature
- 400 Invalid JSON payload
- 500 Processing error

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/stripe/webhook \
  -H "Stripe-Signature: t=...,v1=..." \
  -H "Content-Type: application/json" \
  -d '{"type":"checkout.session.completed","data":{"object":{"id":"cs_123"}}}'
```

#### POST /stripe/webhook/test
**Summary:** Create a mock subscription (DEBUG only).
**Description:** Test endpoint that seeds a mock active subscription.
**Auth required:** No (DEBUG only)
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: { userId?: string }
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    userId | string | optional | User id to use for mock subscription | Not specified in input
  - Example JSON body:
```json
{"userId": "test-user-12345678"}
```

**Responses**
- **200** - Test subscription created
  - Content-Type(s): application/json
  - Schema: { status: string, message: string, user_id: string, subscription_id: string }
  - Example response body:
```json
{"status": "success", "message": "Test subscription created and saved to IPFS", "user_id": "test-user-12345678", "subscription_id": "sub_test_123"}
```
- **403** - Not available in production
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Test webhook only available in debug mode"}
```

**Errors**
- 403 DEBUG only
- 500 Unexpected error

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/stripe/webhook/test \
  -H "Content-Type: application/json" \
  -d '{"userId":"test-user-12345678"}'
```

#### GET /stripe/user-data/<user_id>
**Summary:** Fetch stored subscription data for a user.
**Description:** Returns the stored subscription record and active flag.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - `user_id` (string) - required - Hashed user id or wallet address - min length 10
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - User subscription snapshot
  - Content-Type(s): application/json
  - Schema: StripeUserDataResponse
  - Example response body:
```json
{"user_id": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac", "subscription": {"status": "active"}, "has_active_subscription": true}
```
- **400** - Error fetching data
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "..."}
```

**Errors**
- 400 Invalid user_id or fetch error

**Examples**
- cURL example:
```bash
curl -i https://<host>/stripe/user-data/b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac
```

### subscription-status

#### GET /subscription-status
**Summary:** Check subscription status for a user.
**Description:** Returns status derived from Stripe or Apple subscriptions.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `userId` (string) - required - Hashed user id or wallet address - min length 10
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Subscription status
  - Content-Type(s): application/json
  - Schema: SubscriptionStatus
  - Example response body:
```json
{"has_subscription": true, "status": "active", "tier": "pro", "ui_state": "subscribed_pro", "provider": "stripe"}
```
- **400** - Missing userId or lookup error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "userId is required."}
```

**Errors**
- 400 Missing userId or lookup error

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/subscription-status?userId=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
```

### subscription-details

#### GET /subscription-details
**Summary:** Fetch full Stripe subscription payload.
**Description:** Returns the Stripe subscription object for the user's stored subscription.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `userId` (string) - required - Hashed user id or wallet address - min length 10
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Stripe subscription object
  - Content-Type(s): application/json
  - Schema: Stripe subscription JSON (Not specified in input)
  - Example response body: Not specified in input
- **400** - Missing userId or lookup error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "userId is required."}
```
- **404** - No subscription found
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "No subscription found."}
```

**Errors**
- 400 Missing userId or Stripe error
- 404 No subscription found

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/subscription-details?userId=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
```
### apple-iap

#### POST /apple-iap/verify
**Summary:** Verify an Apple IAP transaction.
**Description:** Validates signedTransaction, stores subscription, and returns subscription status.
**Auth required:** No (but Apple IAP must be enabled)
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: AppleIapVerifyRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | AppleIapVerifyRequest | required | Apple IAP verification payload | See AppleIapVerifyRequest
  - Example JSON body:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "signedTransaction": "eyJhbGciOi...",
  "productId": "pryv.pro",
  "environment": "Production"
}
```

**Responses**
- **200** - Subscription status
  - Content-Type(s): application/json
  - Schema: SubscriptionStatus
  - Example response body:
```json
{"has_subscription": true, "status": "active", "tier": "pro", "provider": "apple"}
```
- **400** - Missing fields or validation error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "userId, signedTransaction, and productId are required"}
```
- **409** - Conflicting active Stripe subscription
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "You already have an active subscription.", "existing_provider": "stripe", "existing_status": "active"}
```
- **503** - Apple IAP disabled
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Apple IAP not enabled"}
```
- **500** - Server error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "..."}
```

**Errors**
- 400 Missing required fields
- 400 Invalid walletAddress format
- 409 Active Stripe subscription exists
- 503 Apple IAP not enabled
- 500 Verification error

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/apple-iap/verify \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","signedTransaction":"eyJhbGciOi...","productId":"pryv.pro"}'
```

#### POST /apple-iap/notifications
**Summary:** Receive App Store Server Notifications v2.
**Description:** Validates notification secret and updates Apple subscription records.
**Auth required:** Yes - X-Apple-Notification-Secret header
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - X-Apple-Notification-Secret (string) - required - Shared secret header - Not specified in input
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: AppleIapNotificationRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | AppleIapNotificationRequest | required | Notification payload | See AppleIapNotificationRequest
  - Example JSON body:
```json
{"signedPayload": "eyJhbGciOi..."}
```

**Responses**
- **200** - Notification accepted
  - Content-Type(s): application/json
  - Schema: AppleIapNotificationResponse
  - Example response body:
```json
{"ok": true}
```
- **400** - Missing signedPayload
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "signedPayload is required"}
```
- **401** - Invalid secret
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Invalid notification secret"}
```

**Errors**
- 400 signedPayload is required
- 401 Invalid notification secret

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/apple-iap/notifications \
  -H "Content-Type: application/json" \
  -H "X-Apple-Notification-Secret: <secret>" \
  -d '{"signedPayload":"eyJhbGciOi..."}'
```

### mint

#### GET /mint/simulate
**Summary:** Simulate minting configuration.
**Description:** Returns blockchain config validation without executing transactions.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `to` (string) - optional - Target wallet address - 0x + 40 hex
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Simulation details
  - Content-Type(s): application/json
  - Schema: MintSimulateResponse
  - Example response body:
```json
{"configured": true, "target_address": "0x817312E75736A5301e44BbD1A5d5377729890a18", "chain_id": 466, "minting_enabled": true}
```
- **500** - Simulation error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "...", "configured": false}
```

**Errors**
- 500 Simulation error

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/mint/simulate?to=0x817312E75736A5301e44BbD1A5d5377729890a18"
```

#### GET /mint/award-status/<wallet_address>
**Summary:** Fetch minting award history for a wallet.
**Description:** Returns all award records stored for the given wallet address.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - `wallet_address` (string) - required - Target wallet address - 0x + 40 hex
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Award status
  - Content-Type(s): application/json
  - Schema: MintAwardStatusResponse
  - Example response body:
```json
{"wallet_address": "0x817312E75736A5301e44BbD1A5d5377729890a18", "awards": [], "count": 0}
```
- **500** - Server error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "...", "wallet_address": "0x..."}
```

**Errors**
- 500 Award lookup error

**Examples**
- cURL example:
```bash
curl -i https://<host>/mint/award-status/0x817312E75736A5301e44BbD1A5d5377729890a18
```
### api

#### POST /api/subscribe
**Summary:** Alias for creating a Stripe checkout session.
**Description:** Calls /stripe/create-checkout-session with the same payload.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: StripeCheckoutSessionRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | StripeCheckoutSessionRequest | required | Checkout session payload | See StripeCheckoutSessionRequest
  - Example JSON body:
```json
{"userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac", "tier": "basic"}
```

**Responses**
- **200** - Checkout session created
  - Content-Type(s): application/json
  - Schema: StripeCheckoutSessionResponse
  - Example response body:
```json
{"sessionId": "cs_test_123", "url": "https://checkout.stripe.com/c/pay/cs_test_123"}
```
- **400** - Validation error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "userId and (priceId or tier) are required."}
```

**Errors**
- Same as /stripe/create-checkout-session

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/api/subscribe \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","tier":"basic"}'
```

#### GET /api/mobile/subscription-status
**Summary:** Subscription status by wallet address (mobile helper).
**Description:** Accepts walletAddress, hashes it, and returns subscription status.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `walletAddress` (string) - required - Wallet address - 0x + 40 hex
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Subscription status
  - Content-Type(s): application/json
  - Schema: SubscriptionStatus
  - Example response body:
```json
{"has_subscription": false, "status": null, "tier": "free", "provider": null}
```
- **400** - Missing walletAddress or lookup error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "walletAddress is required."}
```

**Errors**
- 400 Missing walletAddress

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/api/mobile/subscription-status?walletAddress=0x817312E75736A5301e44BbD1A5d5377729890a18"
```

#### POST /api/mobile/subscribe-simple
**Summary:** Create a Stripe checkout session from a wallet address.
**Description:** Mobile helper that converts walletAddress to userId and forwards to /stripe/create-checkout-session.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: { walletAddress: string, tier?: string, priceId?: string, successRedirect?: string, cancelRedirect?: string }
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    walletAddress | string | required | Wallet address | 0x + 40 hex
    tier | string | optional | Tier name | basic or pro; defaults to basic
    priceId | string | optional | Stripe price id | Must match configured tiers
    successRedirect | string | optional | Custom success URL | Must pass redirect allowlist
    cancelRedirect | string | optional | Custom cancel URL | Must pass redirect allowlist
  - Example JSON body:
```json
{
  "walletAddress": "0x817312E75736A5301e44BbD1A5d5377729890a18",
  "tier": "basic",
  "successRedirect": "pryvapp://payment/success?session_id={CHECKOUT_SESSION_ID}",
  "cancelRedirect": "pryvapp://chat"
}
```

**Responses**
- **200** - Checkout session created
  - Content-Type(s): application/json
  - Schema: StripeCheckoutSessionResponse
  - Example response body:
```json
{"sessionId": "cs_test_123", "url": "https://checkout.stripe.com/c/pay/cs_test_123"}
```
- **400** - Validation error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Invalid walletAddress format. Must be 0x followed by 40 hex characters."}
```

**Errors**
- 400 Invalid walletAddress
- 400 Invalid priceId/tier/redirects

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/api/mobile/subscribe-simple \
  -H "Content-Type: application/json" \
  -d '{"walletAddress":"0x817312E75736A5301e44BbD1A5d5377729890a18","tier":"basic"}'
```

#### POST /api/mobile/create-portal-session
**Summary:** Create a Stripe billing portal session from a wallet address.
**Description:** Mobile helper that converts walletAddress to userId and forwards to /stripe/create-portal-session.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: { walletAddress: string, returnUrl?: string }
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    walletAddress | string | required | Wallet address | 0x + 40 hex
    returnUrl | string | optional | Return URL after portal | Must pass redirect allowlist
  - Example JSON body:
```json
{"walletAddress": "0x817312E75736A5301e44BbD1A5d5377729890a18", "returnUrl": "pryvapp://settings"}
```

**Responses**
- **200** - Portal session created
  - Content-Type(s): application/json
  - Schema: StripePortalSessionResponse
  - Example response body:
```json
{"url": "https://billing.stripe.com/session/abc"}
```
- **400** - Validation error
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body:
```json
{"error": "Invalid walletAddress format. Must be 0x followed by 40 hex characters."}
```

**Errors**
- 400 Invalid walletAddress
- 400 Invalid returnUrl

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/api/mobile/create-portal-session \
  -H "Content-Type: application/json" \
  -d '{"walletAddress":"0x817312E75736A5301e44BbD1A5d5377729890a18"}'
```

#### POST /api/v1/keys
**Summary:** Planned API key creation endpoint.
**Description:** Described in docs/API_KEY_AUTHENTICATION_PLAN.md; not present in app.py.
**Auth required:** Yes - wallet signature in request body
**Scopes/Permissions:** Not specified in input
**Rate limit:** Planned (RPM/TPM) but not implemented

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: ApiKeyCreateRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | ApiKeyCreateRequest | required | API key creation payload | See ApiKeyCreateRequest
  - Example JSON body:
```json
{"walletAddress":"0x817312E75736A5301e44BbD1A5d5377729890a18","message":"Pryv API key mgmt | action=create | keyId= | nonce=... | ts=...","signature":"0x...","name":"My API Key"}
```

**Responses**
- **200** - API key created
  - Content-Type(s): application/json
  - Schema: ApiKeyCreateResponse
  - Example response body:
```json
{"api_key": "pryv_abc123...", "key_id": "key_xyz789", "created_at": 1677652288000}
```

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/api/v1/keys \
  -H "Content-Type: application/json" \
  -d '{"walletAddress":"0x8173...","message":"Pryv API key mgmt | action=create | keyId= | nonce=... | ts=...","signature":"0x...","name":"My API Key"}'
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

#### GET /api/v1/keys
**Summary:** Planned API key list endpoint.
**Description:** Described in docs/API_KEY_AUTHENTICATION_PLAN.md; not present in app.py.
**Auth required:** Yes - wallet signature in query parameters
**Scopes/Permissions:** Not specified in input
**Rate limit:** Planned (RPM/TPM) but not implemented

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `walletAddress` (string) - required - Wallet address - 0x + 40 hex
  - `message` (string) - required - Signed message with nonce/timestamp - Not specified in input
  - `signature` (string) - required - Signature of message - Not specified in input
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - API key list
  - Content-Type(s): application/json
  - Schema: ApiKeyListResponse
  - Example response body:
```json
{"keys": [{"key_id": "key_xyz789", "name": "My API Key", "created_at": 1677652288000, "last_used_at": 1677652400000, "rate_limit_rpm": 100, "rate_limit_tpm": 200000, "is_active": true}]}
```

**Errors**
- Not specified in input

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/api/v1/keys?walletAddress=0x8173...&message=Pryv%20API%20key%20mgmt%20%7C%20action%3Dlist%20%7C%20keyId%3D%20%7C%20nonce%3D...%20%7C%20ts%3D...&signature=0x..."
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

#### DELETE /api/v1/keys/{key_id}
**Summary:** Planned API key revocation endpoint.
**Description:** Described in docs/API_KEY_AUTHENTICATION_PLAN.md; not present in app.py.
**Auth required:** Yes - wallet signature in request body
**Scopes/Permissions:** Not specified in input
**Rate limit:** Planned (RPM/TPM) but not implemented

**Request**
- **Path parameters**
  - `key_id` (string) - required - API key id - Not specified in input
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: { walletAddress: string, message: string, signature: string }
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    walletAddress | string | required | Wallet address | 0x + 40 hex
    message | string | required | Signed message with nonce/timestamp | Not specified in input
    signature | string | required | Signature of message | Not specified in input
  - Example JSON body:
```json
{"walletAddress":"0x8173...","message":"Pryv API key mgmt | action=revoke | keyId=key_xyz789 | nonce=... | ts=...","signature":"0x..."}
```

**Responses**
- **200** - Revoked
  - Content-Type(s): application/json
  - Schema: { success: boolean }
  - Example response body:
```json
{"success": true}
```

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i -X DELETE https://<host>/api/v1/keys/key_xyz789 \
  -H "Content-Type: application/json" \
  -d '{"walletAddress":"0x8173...","message":"Pryv API key mgmt | action=revoke | keyId=key_xyz789 | nonce=... | ts=...","signature":"0x..."}'
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

#### GET /api/v1/keys/{key_id}/usage
**Summary:** Planned API key usage endpoint.
**Description:** Described in docs/API_KEY_AUTHENTICATION_PLAN.md; not present in app.py.
**Auth required:** Yes - wallet signature in query parameters
**Scopes/Permissions:** Not specified in input
**Rate limit:** Planned (RPM/TPM) but not implemented

**Request**
- **Path parameters**
  - `key_id` (string) - required - API key id - Not specified in input
- **Query parameters**
  - `walletAddress` (string) - required - Wallet address - 0x + 40 hex
  - `message` (string) - required - Signed message with nonce/timestamp - Not specified in input
  - `signature` (string) - required - Signature of message - Not specified in input
  - `start_time` (number) - optional - Start timestamp (ms) - Not specified in input
  - `end_time` (number) - optional - End timestamp (ms) - Not specified in input
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Usage records
  - Content-Type(s): application/json
  - Schema: ApiKeyUsageResponse
  - Example response body:
```json
{"usage": [{"key_id": "key_xyz789", "timestamp": 1677652288000, "model_id": "gpt-5.2", "input_tokens": 10, "output_tokens": 20, "cost_usd": 0.00025}], "total_cost": 1.25, "total_requests": 50}
```

**Errors**
- Not specified in input

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/api/v1/keys/key_xyz789/usage?walletAddress=0x8173...&message=Pryv%20API%20key%20mgmt%20%7C%20action%3Dusage%20%7C%20keyId%3Dkey_xyz789%20%7C%20nonce%3D...%20%7C%20ts%3D...&signature=0x...&start_time=1677652288000&end_time=1677738688000"
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.
### success

#### GET /success
**Summary:** Stripe checkout success page.
**Description:** Renders success.html and attempts to store the subscription using session_id.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `session_id` (string) - optional - Stripe checkout session id - Not specified in input
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - HTML success page
  - Content-Type(s): text/html
  - Schema: Not specified in input
  - Example response body: Not specified in input

**Errors**
- Not specified in input

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/success?session_id=cs_test_123"
```

### mobile

#### GET /mobile/success-close
**Summary:** Mobile success handler for Stripe checkout.
**Description:** Stores subscription and returns an HTML page that closes or deep-links back to the app.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `session_id` (string) - optional - Stripe checkout session id - Used to store subscription
  - `redirect` (string) - optional - Custom redirect URI - Must pass redirect allowlist
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - HTML page (stored)
  - Content-Type(s): text/html
  - Schema: Not specified in input
  - Example response body: Not specified in input
- **202** - HTML page (store pending/failed)
  - Content-Type(s): text/html
  - Schema: Not specified in input
  - Example response body: Not specified in input
- **400** - Missing session_id
  - Content-Type(s): text/html
  - Schema: Not specified in input
  - Example response body: Not specified in input

**Errors**
- Not specified in input

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/mobile/success-close?session_id=cs_test_123&redirect=pryvapp://close"
```

### cancel

#### GET /cancel
**Summary:** Stripe checkout cancel page.
**Description:** Returns an HTML page that redirects back to pryv.xyz.
**Auth required:** No
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - HTML cancel page
  - Content-Type(s): text/html
  - Schema: Not specified in input
  - Example response body: Not specified in input

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i https://<host>/cancel
```

### stripe-test

#### GET /stripe-test
**Summary:** Serve Stripe test UI (DEBUG only).
**Description:** Returns templates/stripe_test.html in debug mode; redirects otherwise.
**Auth required:** No (DEBUG only)
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - HTML page (DEBUG)
  - Content-Type(s): text/html
  - Schema: Not specified in input
  - Example response body: Not specified in input
- **302** - Redirect when not DEBUG
  - Content-Type(s): Not specified in input
  - Schema: Not specified in input
  - Example response body: Not specified in input

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i https://<host>/stripe-test
```

### temp

#### GET /temp
**Summary:** Debug-only temporary endpoint.
**Description:** Returns an empty JSON object in debug mode; redirects otherwise.
**Auth required:** No (DEBUG only)
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Empty JSON (DEBUG)
  - Content-Type(s): application/json
  - Schema: { }
  - Example response body:
```json
{}
```
- **302** - Redirect when not DEBUG
  - Content-Type(s): Not specified in input
  - Schema: Not specified in input
  - Example response body: Not specified in input

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i https://<host>/temp
```
### files

#### POST /files/upload
**Summary:** Planned file upload endpoint.
**Description:** Described in docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md; not present in app.py.
**Auth required:** Not specified in input
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: multipart/form-data
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): multipart/form-data
  - Schema: { file: binary, userId: string, purpose: string }
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    file | binary | required | File to upload | Not specified in input
    userId | string | required | Hashed user id | min length 10
    purpose | string | optional | File purpose | file_search (default)
  - Example JSON body: Not applicable (multipart/form-data)

**Responses**
- **200** - File uploaded
  - Content-Type(s): application/json
  - Schema: FileUploadResponse
  - Example response body:
```json
{"fileId": "file-abc123", "filename": "document.pdf", "sizeBytes": 12345, "uploadTime": 1234567890}
```

**Errors**
- Not specified in input

**Examples**
- cURL example (multipart):
```bash
curl -i -X POST https://<host>/files/upload \
  -F "file=@document.pdf" \
  -F "userId=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac" \
  -F "purpose=file_search"
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

#### GET /files
**Summary:** Planned file list endpoint.
**Description:** Described in docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md; not present in app.py.
**Auth required:** Not specified in input
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `userId` (string) - required - Hashed user id - Not specified in input
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - File list
  - Content-Type(s): application/json
  - Schema: FileListResponse
  - Example response body:
```json
{"files": [{"fileId": "file-abc123", "filename": "document.pdf", "uploadTime": 1234567890, "sizeBytes": 12345, "purpose": "file_search", "mimeType": "application/pdf"}], "totalSizeBytes": 12345}
```

**Errors**
- Not specified in input

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/files?userId=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

#### DELETE /files/<file_id>
**Summary:** Planned file delete endpoint.
**Description:** Described in docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md; not present in app.py.
**Auth required:** Not specified in input
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - `file_id` (string) - required - File id - Not specified in input
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: { userId: string }
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    userId | string | required | Hashed user id | min length 10
  - Example JSON body:
```json
{"userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"}
```

**Responses**
- **204** - Deleted
  - Content-Type(s): Not specified in input
  - Schema: Not applicable
  - Example response body: Not applicable

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i -X DELETE https://<host>/files/file-abc123 \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"}'
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

### images

#### POST /images/generate
**Summary:** Planned image generation endpoint.
**Description:** Described in docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md; not present in app.py.
**Auth required:** Not specified in input
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: ImageGenerateRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | ImageGenerateRequest | required | Image generation payload | See ImageGenerateRequest
  - Example JSON body:
```json
{"prompt": "A cozy reading nook", "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac", "size": "1024x1024", "model": "gpt-image-1"}
```

**Responses**
- **200** - Image generated
  - Content-Type(s): application/json
  - Schema: ImageGenerateResponse
  - Example response body:
```json
{"imageUrl": "https://example.com/image.png", "cost": 0.04, "createdAt": 1234567890}
```

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/images/generate \
  -H "Content-Type: application/json" \
  -d '{"prompt":"A cozy reading nook","userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","size":"1024x1024","model":"gpt-image-1"}'
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

#### GET /images/history
**Summary:** Planned image history endpoint.
**Description:** Described in docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md; not present in app.py.
**Auth required:** Not specified in input
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `userId` (string) - required - Hashed user id - Not specified in input
- **Header parameters**
  - None
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Image history
  - Content-Type(s): application/json
  - Schema: ImageHistoryResponse
  - Example response body:
```json
{"images": [{"imageUrl": "https://example.com/image.png", "prompt": "A cozy reading nook", "size": "1024x1024", "cost": 0.04, "createdAt": 1234567890}]}
```

**Errors**
- Not specified in input

**Examples**
- cURL example (query params):
```bash
curl -i "https://<host>/images/history?userId=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

### v1

#### POST /v1/chat/completions
**Summary:** Planned OpenAI-compatible chat completions endpoint.
**Description:** Described in docs/API_KEY_AUTHENTICATION_PLAN.md; not present in app.py.
**Auth required:** Yes - Authorization: Bearer <api_key>
**Scopes/Permissions:** Not specified in input
**Rate limit:** Planned (RPM/TPM) but not implemented

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Authorization: Bearer <api_key>
  - Content-Type: application/json
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: OpenAIChatCompletionRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | OpenAIChatCompletionRequest | required | OpenAI-compatible request payload | See OpenAIChatCompletionRequest
  - Example JSON body:
```json
{"model": "gpt-5.2", "messages": [{"role": "user", "content": "Hello!"}], "stream": false}
```

**Responses**
- **200** - Completion response
  - Content-Type(s): application/json (stream=false) or text/event-stream (stream=true)
  - Schema: OpenAIChatCompletionResponse (stream=false); SSE chunks when stream=true
  - Example response body:
```json
{"id": "chatcmpl-123", "object": "chat.completion", "created": 1677652288, "model": "gpt-5.2", "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hello!"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 9, "completion_tokens": 12, "total_tokens": 21}}
```

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/v1/chat/completions \
  -H "Authorization: Bearer pryv_..." \
  -H "Content-Type: application/json" \
  -d '{"model":"gpt-5.2","messages":[{"role":"user","content":"Hello!"}],"stream":false}'
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

#### GET /v1/models
**Summary:** Planned OpenAI-compatible model list endpoint.
**Description:** Described in docs/API_KEY_AUTHENTICATION_PLAN.md; not present in app.py.
**Auth required:** Yes - Authorization: Bearer <api_key>
**Scopes/Permissions:** Not specified in input
**Rate limit:** Planned (RPM/TPM) but not implemented

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Authorization: Bearer <api_key>
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Model list
  - Content-Type(s): application/json
  - Schema: OpenAIModelListResponse
  - Example response body:
```json
{"object": "list", "data": [{"id": "gpt-5.1", "object": "model", "created": 1677610602, "owned_by": "pryv"}]}
```

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i https://<host>/v1/models \
  -H "Authorization: Bearer pryv_..."
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.

#### GET /v1/models/{model_id}
**Summary:** Planned OpenAI-compatible model detail endpoint.
**Description:** Described in docs/API_KEY_AUTHENTICATION_PLAN.md; not present in app.py.
**Auth required:** Yes - Authorization: Bearer <api_key>
**Scopes/Permissions:** Not specified in input
**Rate limit:** Planned (RPM/TPM) but not implemented

**Request**
- **Path parameters**
  - `model_id` (string) - required - Model id - See PromptRequest.modelId
- **Query parameters**
  - None
- **Header parameters**
  - Authorization: Bearer <api_key>
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): Not applicable
  - Schema: Not applicable
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    n/a | n/a | n/a | Not applicable | n/a
  - Example JSON body: Not applicable

**Responses**
- **200** - Model details
  - Content-Type(s): application/json
  - Schema: Model object (Not specified in input)
  - Example response body:
```json
{"id": "gpt-5.2", "object": "model", "created": 1677610602, "owned_by": "pryv"}
```
- **404** - Model not found
  - Content-Type(s): application/json
  - Schema: ErrorResponse
  - Example response body: Not specified in input

**Errors**
- Not specified in input

**Examples**
- cURL example:
```bash
curl -i https://<host>/v1/models/gpt-5.2 \
  -H "Authorization: Bearer pryv_..."
```

**Changelog / Notes**
- Planned endpoint only; not implemented in app.py.
