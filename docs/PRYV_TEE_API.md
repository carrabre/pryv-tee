# Pryv TEE API Documentation
- Base URL(s): Same origin as the deployed service (for example, https://api.example.com)
- API Version: Internal/UI API (non-versioned)
- Last updated: 2026-05-09
- Contact/Owner (if provided): Not specified in input
- Notes / Conventions:
  - Date formats: Unix epoch milliseconds for most timestamps (for example, createdAt/created_at and timeUntilReset). Stripe payloads may use seconds; not specified in input.
  - Pagination conventions: Not specified in input
  - Id formats: userId is a SHA-256 hex hash of a wallet address (server will hash 0x... inputs); walletAddress is 0x + 40 hex characters; chatId/messageId/draftId/requestId are UUID-like strings with min length 10.
- Error envelope conventions: Most endpoints return { "error": string } with optional code/details/hint; /prompt streams NDJSON and includes error events.
  - Casing: JSON request bodies accept camelCase and are normalized to snake_case internally. Responses are mostly camelCase for @proper_casings endpoints, but chat objects and subscription status responses use snake_case (for example, created_at, model_id).

## Contents
- [Authentication](#authentication)
- [Common Headers](#common-headers)
- [Error Handling](#error-handling)
- [Rate Limits (if present)](#rate-limits-if-present)
- [Pagination (if present)](#pagination-if-present)
- [Data Models](#data-models)
- [End-to-End Integration Guide](#end-to-end-integration-guide)
- [Public Exposure Plan](#public-exposure-plan)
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
- [v1](#v1)
- [POST /v1/pii/redact](#post-v1piiredact)
- [POST /pii/approve](#post-piiapprove)
- [prompt](#prompt)
- [OPTIONS /prompt](#options-prompt)
- [POST /prompt](#post-prompt)
- [GET /prompt/metadata](#get-promptmetadata)
- [jobs](#jobs)
- [GET /jobs](#get-jobs)
- [GET /jobs/<job_id>](#get-jobsjob_id)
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

## Authentication
- Supported auth mechanisms: Wallet signature auth for user-specific endpoints; API key auth (Bearer) can be used in place of wallet auth for most user endpoints; webhook secrets for Stripe and Apple IAP.
- How to pass credentials: Body/query parameters for wallet signature (`walletAddress`, `message`, `signature`), Authorization: Bearer `<api_key>` for API keys, Stripe-Signature header for /stripe/webhook, X-Apple-Notification-Secret header for /apple-iap/notifications.
- Token scopes/permissions: Not specified in input.
- Example auth usage:
  - Wallet signature (existing): /user-hash?walletAddress=0x...&message=...&signature=...
  - Stripe webhook: Stripe-Signature: t=...,v1=...

## Common Headers
- Required headers:
  - Content-Type: application/json (for JSON POST/DELETE endpoints)
  - Stripe-Signature (for /stripe/webhook)
  - X-Apple-Notification-Secret (for /apple-iap/notifications)
- Optional headers:
  - X-Request-Id (for /prompt; used as requestId correlation id)
  - Prefer: respond-async (for /prompt async accept)
- Idempotency headers (if any): Not specified in input

## Environment Variables (Security/Hardening)
- `PNT_GATEWAY_HOST`, `PNT_JWT` (required): Pinata/IPFS gateway and auth.
- `OPENAI_API_KEY`, `XAI_API_KEY`, `CLAUDE_API_KEY`, `GOOGLE_API_KEY` (required): Provider keys.
- `PLAN_MAX_USD_SPENT_FREE`, `PLAN_MAX_USD_SPENT_BASIC`, `PLAN_MAX_USD_SPENT_PRO` (required): Spend caps.
- `WALLET_HASH_SALT` (required): Salt used to hash wallet addresses into userIds.
- `PII_APPROVAL_HMAC_SECRET` (required): HMAC secret for PII approval tokens.
- `MAX_IMAGES_PER_REQUEST` (optional): Max images per request (default 5).
- `MAX_CONTEXT_LENGTH` (optional): Max context string length (default 1000000).
- `RATE_LIMIT_DB_PATH` (optional): SQLite file path for shared rate limiting.
- `CHAT_RETENTION_DAYS` (optional): Retention window for chats (default 365).
- `RETENTION_DRY_RUN` (optional): When "1", retention cleanup is dry-run (default 1).

## Error Handling
- Standard error format: Not fully standardized. Common patterns:
  - { "error": string, "code"?: string, "details"?: object, "hint"?: string }
  - /prompt streaming errors: { "error": { "code": string, "message": string }, "requestId": string }
- Common error codes and meanings:
  - INVALID_CONTENT_TYPE, MISSING_PARAMETERS, MISSING_MESSAGE_FIELDS, INVALID_PARAMETERS
  - DRAFT_NOT_FOUND, DRAFT_EXPIRED, DRAFT_INVALID, DRAFT_DIGEST_MISMATCH, DRAFT_MESSAGE_ID_MISMATCH
  - MODEL_NOT_VISION_CAPABLE, MODEL_NOT_PDF_CAPABLE, TOO_MANY_IMAGES, TOO_MANY_PDFS
  - PDF_TOO_LARGE, PDFS_TOO_LARGE, PDF_TOO_MANY_PAGES, IMAGE_TOO_LARGE, IMAGE_URL_TOO_LONG
- Retry guidance / rate limit behavior: Not specified in input.

## Rate Limits (if present)
- Not specified in input for the current Flask endpoints.
- /prompt enforces spend caps per plan using limitReached responses (not a request rate limit).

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
  "requestsLeft": {"gpt-5.5": 14},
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
    "requestsLeft": {"gpt-5.5": 14},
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
  "model_id": "gpt-5.5",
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
- Description: Image input object for /prompt, /pii/preview, and /v1/pii/redact (camelCase; public redact also accepts snake_case).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  url | string | required | Image URL or data URL | must be https:// or data:; data size <= 1,500,000 bytes; https URL length <= 8192
  detail | string | optional | Detail level hint | one of: low, high, auto
  fileName | string | optional | Original filename | Public redact returns this as metadata when supplied
- Example JSON:
```json
{
  "url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg...",
  "detail": "auto"
}
```

### PdfInput
- Description: PDF input object for /prompt, /pii/preview, and /v1/pii/redact (camelCase; public redact also accepts snake_case).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  base64 | string | required | Base64-encoded PDF bytes | `base_64` alias is accepted on /v1/pii/redact; max 3 PDFs; combined <= 35 MB; Anthropic per file <= 32 MB and <= 100 pages; Gemini per file <= 15 MB
  fileName | string | optional | Original filename | Not specified in input
- Example JSON:
```json
{
  "base64": "JVBERi0xLjcKJc...",
  "fileName": "document.pdf"
}
```

### CsvInput
- Description: CSV input object for /pii/preview and /v1/pii/redact.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  text | string | required | Inline CSV text | Parsed with Python csv reader
  fileName | string | optional | Original filename | Public redact returns this as metadata when supplied
  rowCount | number | optional | Caller-provided row count metadata | Defaults to parsed row count
  columnCount | number | optional | Caller-provided column count metadata | Defaults to parsed max column count
- Example JSON:
```json
{
  "fileName": "contacts.csv",
  "text": "name,email\nAda,ada@example.com",
  "rowCount": 2,
  "columnCount": 2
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
  modelId | string | required | Model identifier | gpt-5.5, gpt-5.4, grok-4-1-fast-reasoning, claude-sonnet-4-6, claude-opus-4-7, gemini-3.1-pro-preview
  reasoning | object | optional | GPT thinking configuration | { effort: "none" | "low" | "medium" | "high" | "xhigh" }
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
  "modelId": "gpt-5.5",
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
  modelId | string | required | Model identifier | gpt-5.5, gpt-5.4, grok-4-1-fast-reasoning, claude-sonnet-4-6, claude-opus-4-7, gemini-3.1-pro-preview
  reasoning | object | optional | GPT thinking configuration | { effort: "none" | "low" | "medium" | "high" | "xhigh" }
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
  "modelId": "gpt-5.5",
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
    "modelId": "gpt-5.5",
    "cleanPrompt": "My email is <EMAIL_ADDRESS_1>",
    "contentForModel": [{"type": "input_text", "text": "My email is <EMAIL_ADDRESS_1>"}],
    "normalizedTools": [{"type": "web_search"}]
  },
  "piiParameters": {"<EMAIL_ADDRESS_1>": "john@example.com"}
}
```

### PiiRedactRequest
- Description: Public redact-only request body for POST /v1/pii/redact. Accepts camelCase and snake_case.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  text | string | optional | Text to redact | At least one of text, images, pdfs, or csvs is required
  images | array | optional | Image inputs | Items are ImageInput; max 5
  pdfs | array | optional | PDF inputs | Items are PdfInput; `base64` and `base_64` accepted
  csvs | array | optional | CSV inputs | Items are CsvInput; max 5
  piiEntities | array | optional | PII entity types to redact | String list
  piiConfig | PiiConfig | optional | Redaction configuration | Supports text, jsonMode, image, pdf, and csv sections
  includePiiParameters | boolean | optional | Return placeholder-to-original map | Default false
- Rejected fields:
  - `skipPiiRedaction`
  - `noPiiRedaction`
- Example JSON:
```json
{
  "text": "Email ada@example.com",
  "csvs": [{"fileName": "contacts.csv", "text": "name,email\nAda,ada@example.com"}],
  "piiEntities": ["EMAIL_ADDRESS"],
  "includePiiParameters": true
}
```

### PiiRedactResponse
- Description: Response from POST /v1/pii/redact.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  object | string | required | Object type | Always `pii.redaction`
  id | string | required | Server-generated redaction id | Prefix `piiredact-`
  requestId | string | required | Correlation id | Uses X-Request-Id when supplied
  created | number | required | Unix epoch seconds | Not specified in input
  redacted | object | required | Inline redacted artifacts | Has text, images, pdfs, csvs
  piiParameters | object | optional | Placeholder map | Only present when includePiiParameters is true
  usage | object | required | Fixed operation charge | `{ "amountMicrousd": 50000 }`
- Example JSON:
```json
{
  "object": "pii.redaction",
  "id": "piiredact-5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99",
  "requestId": "redact_req_1",
  "created": 1778352000,
  "redacted": {
    "text": "Email <EMAIL_ADDRESS_1>",
    "images": [],
    "pdfs": [],
    "csvs": []
  },
  "piiParameters": {"<EMAIL_ADDRESS_1>": "ada@example.com"},
  "usage": {"amountMicrousd": 50000}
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
  jobId | string | required | Server-generated job id | UUID-like
  requestId | string | required | Correlation id | UUID-like
- Example JSON:
```json
{
  "piiParameters": {"<EMAIL_ADDRESS_1>": "john@example.com"},
  "assistantMessageId": "8b0a8f55-2f27-4f0a-93c4-9d7b2b8f4b1e",
  "jobId": "4cc8f7e7-4bc1-4e9c-a7aa-5b3a58a6a5cd",
  "requestId": "d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"
}
```

### PromptStreamChunkEvent
- Description: Word-chunk NDJSON line from /prompt stream.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  w | array | required | Array of word tokens | Array of strings
- Example JSON:
```json
{
  "w": ["Hello", "world"]
}
```

### PromptStreamStatusEvent
- Description: Optional status NDJSON line from /prompt stream (slow first token).
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  status | string | required | Status string | "stillWorking"
  ttftMs | number | required | Time-to-first-token ms | Not specified in input
- Example JSON:
```json
{
  "status": "stillWorking",
  "ttftMs": 10234
}
```

### PromptStreamErrorEvent
- Description: Error NDJSON line from /prompt stream.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  error | object | required | Error object | { code: string, message: string }
- Example JSON:
```json
{
  "error": {"code": "OPENAI_RATE_LIMIT", "message": "Rate limit"}
}
```

### PromptStreamFinalEvent
- Description: Final NDJSON line from /prompt stream.
  - Note: The assistant message is persisted to chat storage; clients can reconstruct from streamed chunks or fetch via `GET /chat`.
- Fields table:
  name | type | required | description | constraints
  ---|---|---|---|---
  complete | boolean | required | Completion indicator | true
  limitReached | boolean | optional | True if midstream cap hit | Not specified in input
  geminiMetadata | object | optional | Gemini metadata | See GeminiMetadata
- Example JSON:
```json
{
  "complete": true,
  "limitReached": false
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
- Notes:
  - Each tier keeps Stripe's raw `unit_amount` in minor units and also includes `unit_amount_major`, `unit_amount_decimal`, `display_amount`, `display_price`, and `plan_max_usd_spent` for UI rendering.
- Example JSON:
```json
{
  "prices": {
    "basic": {
      "id": "price_basic",
      "unit_amount": 999,
      "unit_amount_major": 9.99,
      "unit_amount_decimal": "9.99",
      "display_amount": "$9.99",
      "display_price": "$9.99/month",
      "currency": "usd",
      "recurring": {"interval": "month", "interval_count": 1},
      "nickname": "Basic",
      "product": "prod_123",
      "plan_max_usd_spent": 6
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
 
## End-to-End Integration Guide
 
This section describes how users move through the system and how a frontend should call the implemented endpoints. All steps below use routes that exist in app.py.
 
### User Journey (Web)
1) Sign-in with wallet
   - User signs a message in the client wallet.
   - Client calls GET /user-hash to convert walletAddress -> userHash.
2) Start or continue a chat
   - Client calls POST /prompt with userId, chatId, modelId, message.
   - Client streams NDJSON and renders chunks as they arrive.
3) Optional privacy review
   - If the user wants to preview redaction: POST /pii/preview -> POST /pii/approve -> POST /prompt with piiDraftId + piiApprovalToken.
4) Read past chats
   - Client calls GET /chat-history for a list, then GET /chat for a single chat.
5) Manage subscription
   - Client calls GET /subscription-status to show entitlement and UI state.
6) Billing management
   - Client calls GET /stripe/prices or /stripe/price-details for tiers.
   - Client calls POST /stripe/create-checkout-session and redirects to Stripe.
   - Client calls POST /stripe/create-portal-session for billing management.
7) Account deletion (optional)
   - Client calls DELETE /account with confirm: "DELETE".
 
### User Journey (Mobile)
1) Purchase subscription
   - Client calls POST /api/mobile/subscribe-simple with walletAddress and optional deep links.
   - Stripe redirects to GET /mobile/success-close to store the subscription and close the browser.
2) Check subscription
   - Client calls GET /api/mobile/subscription-status with walletAddress.
3) Manage billing
   - Client calls POST /api/mobile/create-portal-session with walletAddress.
 
### Frontend Integration: Identity and Chat
**Step 1: Wallet signature -> userId**
```bash
curl -i "https://<host>/user-hash?walletAddress=0x817312E75736A5301e44BbD1A5d5377729890a18&message=Sign%20in%20to%20Pryv&signature=0x..."
```
 
**Step 2: Start streaming chat**
```bash
curl -N -X POST https://<host>/prompt \
  -H "Content-Type: application/json" \
  -H "X-Request-Id: <uuid>" \
  -d '{"userId":"<userHash>","chatId":"<chatId>","modelId":"gpt-5.5","message":{"id":"<msgId>","content":"Hello","role":"user","createdAt":1766282400000}}'
```
 
**Step 3: Fetch history and chat**
```bash
curl -i "https://<host>/chat-history?userId=<userHash>"
curl -i "https://<host>/chat?userId=<userHash>&chatId=<chatId>"
```

### Frontend Integration: Video Upload (Optional)
Use `/prompt` with `multipart/form-data` to attach a video. The server samples 10-100 frames (based on length), summarizes them with the chosen vision-capable model, and appends the summary to `context` before running the normal prompt flow.

**Rules**
- Content type must be `multipart/form-data`.
- JSON payload goes in `payload` (or `json`) as a string.
- The video file goes in `file` (or `video`).
- Preferred auth is the standard wallet auth headers; clients may also duplicate the auth fields inside `payload` for compatibility with older integrations.
- Vision-capable models only: `openai`, `xai`, `anthropic`.
- Default max size is 100MB (`VIDEO_MAX_MB`). You can raise it by increasing `VIDEO_MAX_MB` on the server.
- The Flask request cap is kept slightly above `VIDEO_MAX_MB` so multipart overhead does not reject valid uploads before the video-size check runs.
- Accepted file types: any upload with a `video/*` MIME type. Actual decoding support depends on the server's FFmpeg build, so use widely supported formats (e.g. MP4) for best compatibility.
- To see the exact formats supported on a given server, run `ffmpeg -formats` (look for `D` demuxers) or `ffmpeg -demuxers`.
- Tradeoffs of larger limits: longer uploads, higher bandwidth and disk usage, longer ffmpeg processing time, increased CPU/RAM load, and higher risk of request timeouts from proxies/load balancers.

**Example (browser fetch)**
```js
const form = new FormData();
form.append("payload", JSON.stringify({
  userId: "<userHash>",
  chatId: "<chatId>",
  modelId: "gpt-5.5",
  message: {
    id: "<msgId>",
    content: "What is happening in this video?",
    role: "user",
    createdAt: 1766282400000
  },
  // Optional tuning (all optional)
  video: {
    minFrames: 10,
    maxFrames: 100,
    secondsPerFrame: 3,
    frameWidth: 640,
    frameQuality: 6,
    frameMaxBytes: 1500000,
    chunkSize: 5
  }
}));
form.append("file", fileInput.files[0]);

const res = await fetch("https://<host>/prompt", {
  method: "POST",
  body: form
});
```

**Server behavior**
- The video summary is appended to `context` as:
  `Video summary (<frames> frames over <seconds>s): <summary text>`
- Frame size is constrained to the existing image size limits.
- If the request already contains `context`, the summary is appended.
 
### Frontend Integration: PII Preview + Approval (Optional)
1) Preview redaction
```bash
curl -i -X POST https://<host>/pii/preview \
  -H "Content-Type: application/json" \
  -d '{"userId":"<userHash>","chatId":"<chatId>","modelId":"gpt-5.5","message":{"id":"<msgId>","content":"My email is john@example.com","role":"user","createdAt":1766282400000}}'
```
2) Approve draft
```bash
curl -i -X POST https://<host>/pii/approve \
  -H "Content-Type: application/json" \
  -d '{"draftId":"<draftId>","clientDigest":"<draftDigest>"}'
```
3) Send approved prompt
```bash
curl -N -X POST https://<host>/prompt \
  -H "Content-Type: application/json" \
  -d '{"userId":"<userHash>","chatId":"<chatId>","modelId":"gpt-5.5","message":{"id":"<msgId>","content":"My email is john@example.com","role":"user","createdAt":1766282400000},"piiDraftId":"<draftId>","piiApprovalToken":"<approvalToken>"}'
```
 
### Frontend Integration: Billing (Stripe)
**1) Load tiers**
```bash
curl -i https://<host>/stripe/prices
curl -i https://<host>/stripe/price-details
```
 
**2) Create checkout session**
```bash
curl -i -X POST https://<host>/stripe/create-checkout-session \
  -H "Content-Type: application/json" \
  -d '{"userId":"<userHash>","tier":"basic","walletAddress":"0x..."}'
```
 
**3) Verify subscription**
```bash
curl -i "https://<host>/subscription-status?userId=<userHash>"
```
 
**4) Open billing portal**
```bash
curl -i -X POST https://<host>/stripe/create-portal-session \
  -H "Content-Type: application/json" \
  -d '{"userId":"<userHash>","returnUrl":"https://<app-host>/manage"}'
```
 
### Frontend Integration: Apple IAP (iOS)
- Client calls POST /apple-iap/verify after a StoreKit purchase or restore.
- Server receives POST /apple-iap/notifications from Apple with X-Apple-Notification-Secret.
- Use GET /subscription-status to render entitlement state in the UI.
 
### Frontend Integration: Minting (Optional)
- Use GET /mint/simulate in admin/debug screens to verify config.
- Use GET /mint/award-status/<wallet_address> for support tooling.
 
### API Key Access (Not Implemented)
- The current server does not expose API key creation/list/revocation endpoints.
- If you need API key management UX, keep it hidden or stubbed until the public exposure plan is implemented.
 
## Public Exposure Plan
 
Goal: expose the existing API surface to public developers without breaking the current chat client.
 
### Non-Breaking Constraints
- Do not change request/response shapes for existing routes.
- Do not require new headers or auth for the current chat client origin(s).
- Keep /prompt streaming behavior and spend caps unchanged.
 
### Proposed Plan (Implementation Outline)
1) Separate public base URL
   - Add a new public hostname (for example, <public-api-host>) at the edge/proxy layer.
   - Route both current and public hosts to the same backend to avoid code changes.
2) Gateway-level protection on the public host
   - Apply IP-based rate limiting and basic abuse protection at the edge.
   - Keep current chat client host exempt to avoid regressions.
3) Auth strategy for public developers (new work)
   - Add API key authentication in front of the public host only.
   - Keep wallet-signature flow for existing client; do not require it for public API calls that currently do not use it.
4) Usage and billing controls
   - Track request volume per API key at the edge.
   - Enforce quotas that mirror plan limits to avoid cost overruns.
5) Observability and rollback
   - Add request/response logging (redacted), error rate alerts, and latency SLOs.
   - Make the public host opt-in and roll back by removing DNS or gateway routes.
 
### Frontend Work for Public Access (When Auth Is Implemented)
- Build UI screens for API key creation, listing, and revocation.
- Show per-key usage and quota if/when the backend exposes it.
- Keep billing UI based on current Stripe endpoints (no changes required).
 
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
**Auth required:** Yes (wallet auth or API key)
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
    "requestsLeft": {"gpt-5.5": 14},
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
**Auth required:** Yes (wallet auth or API key)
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
**Auth required:** Yes (wallet auth or API key)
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
  "modelId": "gpt-5.5",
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
    "modelId": "gpt-5.5",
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
- UNSUPPORTED_IMAGE_TYPE
- MODEL_NOT_PDF_CAPABLE
- PDFS_NOT_ARRAY
- TOO_MANY_PDFS
- INVALID_PDF_ITEM
- PDF_TOO_LARGE
- PDF_TOO_MANY_PAGES
- PDFS_TOO_LARGE
- PDF_REDACTION_FAILED
- PDF_METADATA_SCRUB_FAILED

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/pii/preview \
  -H "Content-Type: application/json" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","chatId":"0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85","modelId":"gpt-5.5","message":{"id":"b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9","content":"My email is john@example.com","role":"user","createdAt":1766282400000}}'
```

**Changelog / Notes**
- Drafts are stored in-memory per process; /pii/preview -> /pii/approve -> /prompt must hit the same instance.
- For large media, set `piiConfig.preview.includeRedactedMedia=true` only when you truly need redacted bytes in the preview.

### v1

#### POST /v1/pii/redact
**Summary:** Public redact-only API.
**Description:** Redacts text, images, PDFs, and CSVs without calling a model provider, storing a draft, or requiring chat-shaped messages.
**Auth required:** Yes (API key)
**Scopes/Permissions:** Authorization: Bearer `<api_key>`
**Rate limit:** Public API key rate limits apply before redaction. Token estimate uses text and CSV content plus media overhead.

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Authorization: Bearer `<api_key>` (required)
  - Content-Type: application/json
  - X-Request-Id: optional correlation id
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json
  - Schema: PiiRedactRequest
  - Field table:
    name | type | required | description | constraints
    ---|---|---|---|---
    body | PiiRedactRequest | required | Redact-only payload | At least one of text, images, pdfs, or csvs
  - Example JSON body:
```json
{
  "text": "Email ada@example.com",
  "images": [{"url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg...", "detail": "low", "fileName": "receipt.png"}],
  "pdfs": [{"base64": "JVBERi0xLjcKJc...", "fileName": "statement.pdf"}],
  "csvs": [{"fileName": "contacts.csv", "text": "name,email\nAda,ada@example.com"}],
  "piiEntities": ["EMAIL_ADDRESS"],
  "includePiiParameters": false
}
```

**Responses**
- **200** - Redaction created
  - Content-Type(s): application/json
  - Schema: PiiRedactResponse
  - Example response body:
```json
{
  "object": "pii.redaction",
  "id": "piiredact-5d7a6a3f-6e6b-4d9b-8d31-7c1e2f7b4a99",
  "requestId": "redact_req_1",
  "created": 1778352000,
  "redacted": {
    "text": "Email <EMAIL_ADDRESS_1>",
    "images": [],
    "pdfs": [],
    "csvs": [
      {
        "fileName": "contacts.csv",
        "text": "name,email\nAda,<EMAIL_ADDRESS_1>",
        "rowCount": 2,
        "columnCount": 2
      }
    ]
  },
  "usage": {"amountMicrousd": 50000}
}
```
- **400** - Validation error or forbidden bypass flag
  - Content-Type(s): application/json
  - Schema: OpenAI-style error envelope
  - Example response body:
```json
{"error":{"message":"skipPiiRedaction and noPiiRedaction are unsupported on /v1/pii/redact","type":"invalid_request_error","code":"redaction_bypass_unsupported"}}
```
- **402** - Insufficient credits
  - Content-Type(s): application/json
  - Schema: OpenAI-style error envelope
  - Example response body:
```json
{"error":{"message":"Insufficient credits","type":"billing_error","code":"insufficient_credits"}}
```
- **429** - Rate limit exceeded
  - Content-Type(s): application/json
  - Schema: OpenAI-style error envelope
  - Example response body:
```json
{"error":{"message":"Rate limit exceeded","type":"rate_limit_error","code":"rate_limit_exceeded"}}
```
- **500/503** - Redaction failure
  - Content-Type(s): application/json
  - Schema: OpenAI-style error envelope
  - Example response body:
```json
{"error":{"message":"PII text redaction failed","type":"invalid_request_error","code":"PII_TEXT_REDACTION_FAILED"}}
```

**Errors**
- invalid_params
- redaction_bypass_unsupported
- image_redaction_disabled
- PII_REDACTION_TIMEOUT
- PII_TEXT_REDACTION_FAILED
- IMAGE_REDACTION_FAILED
- UNSUPPORTED_IMAGE_TYPE
- METADATA_SCRUB_FAILED
- PDF_REDACTION_FAILED
- CSV_PREVIEW_FAILED
- insufficient_credits
- rate_limit_exceeded

**Examples**
- cURL example:
```bash
curl -i -X POST https://<host>/v1/pii/redact \
  -H "Authorization: Bearer $PRYV_API_KEY" \
  -H "Content-Type: application/json" \
  -H "X-Request-Id: redact_req_1" \
  -d '{"text":"Email ada@example.com","includePiiParameters":true}'
```

**Changelog / Notes**
- This endpoint is public API only. There is no `/pii/redact`, MCP, or MPP mirror route.
- Billing is fixed at `50,000` microusd and debited after successful redaction with reason `redact`.
- `piiParameters` is returned only when `includePiiParameters` is true.
- `skipPiiRedaction` and `noPiiRedaction` are always rejected.

#### POST /pii/approve
**Summary:** Approve a PII preview draft.
**Description:** Validates a draftId and returns an approval token.
**Auth required:** Yes (wallet auth or API key)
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
**Auth required:** Yes (wallet auth or API key)
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input (spend caps enforced)

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json or multipart/form-data
  - X-Request-Id: optional correlation id
  - Prefer: respond-async (optional; return 202 + job id)
  - Authorization: Bearer <api_key> (optional; API-key auth path)
- **Cookie parameters** (if any)
  - None
- **Request body**
  - Content-Type(s): application/json or multipart/form-data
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
  "modelId": "gpt-5.5",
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
  - Multipart form-data (video upload):
    - `payload`: JSON string (same fields as above)
    - `file` or `video`: video file upload

**Responses**
- **200** - NDJSON stream of events
  - Content-Type(s): application/x-ndjson
  - Schema (concise): PromptStreamStartEvent | PromptStreamChunkEvent | PromptStreamStatusEvent | PromptStreamErrorEvent | PromptStreamFinalEvent
  - Example response body:
```json
{"piiParameters":{"<EMAIL_ADDRESS_1>":"john@example.com"},"assistantMessageId":"8b0a8f55-2f27-4f0a-93c4-9d7b2b8f4b1e","jobId":"4cc8f7e7-4bc1-4e9c-a7aa-5b3a58a6a5cd","requestId":"d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6"}
{"w":["Here","is","your","summary"]}
{"complete":true,"limitReached":false}
```
- **202** - Async accept (Prefer: respond-async)
  - Content-Type(s): application/json
  - Example response body:
```json
{"accepted": true, "requestId": "d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6", "jobId": "4cc8f7e7-4bc1-4e9c-a7aa-5b3a58a6a5cd", "chatId": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85", "assistantMessageId": "8b0a8f55-2f27-4f0a-93c4-9d7b2b8f4b1e"}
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
- UNSUPPORTED_IMAGE_TYPE
- MODEL_NOT_PDF_CAPABLE
- PDFS_NOT_ARRAY
- TOO_MANY_PDFS
- INVALID_PDF_ITEM
- PDF_TOO_LARGE
- PDF_TOO_MANY_PAGES
- PDFS_TOO_LARGE
- PDF_REDACTION_FAILED
- PDF_METADATA_SCRUB_FAILED

**Examples**
- cURL example (streaming):
```bash
curl -N -X POST https://<host>/prompt \
  -H "Content-Type: application/json" \
  -H "X-Request-Id: d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6" \
  -d '{"userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","chatId":"0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85","modelId":"gpt-5.5","message":{"id":"b6f3845c-9b39-4a45-a387-3a1e2a1b7ad9","content":"Summarize this.","role":"user","createdAt":1766282400000}}'
```

**Changelog / Notes**
- Legacy Gemini 2.5 aliases are no longer accepted. Use `gemini-3.1-pro-preview`.
- Default piiEntities list conflicts across docs. Code (ai_functions.py) enables 24 entities by default; docs/api/FRONTEND_API_GUIDE.md lists 16. Use piiEntities to be explicit if this matters.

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

### jobs

#### GET /jobs
**Summary:** Lookup a prompt job by requestId.
**Description:** Returns job status/preview by requestId; requires userId match for privacy.
**Auth required:** No (userId match is required)
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - `requestId` (string) - required
  - `userId` (string) - required (hashed user id or raw wallet address)
- **Header parameters**
  - None
- **Request body**
  - Not applicable

**Responses**
- **200** - Job status
  - Content-Type(s): application/json
  - Example response body:
```json
{"jobId":"4cc8f7e7-4bc1-4e9c-a7aa-5b3a58a6a5cd","requestId":"d3c95059-3d89-4df0-a1b2-1f9e0c6c74c6","userId":"b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac","chatId":"0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85","assistantMessageId":"8b0a8f55-2f27-4f0a-93c4-9d7b2b8f4b1e","status":"completed","createdAt":1766282400000,"updatedAt":1766282405000,"server":{"promptJobWorkers":8,"promptJobMaxRuntimeMs":240000,"promptJobPersistSlackMs":15000},"persistence":{"jobRecord":"stored","chatMessage":"stored"},"error":{"code":null,"message":null},"output":{"bytes":1024,"preview":""}}
```
- **400** - Missing requestId/userId
- **404** - Not found

#### GET /jobs/<job_id>
**Summary:** Fetch prompt job status/output preview by jobId.
**Description:** Safe-by-default status endpoint; requires userId match. Output preview is empty unless `PROMPT_JOB_EXPOSE_OUTPUT_PREVIEW=1`.
**Auth required:** No (userId match is required)
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - `job_id` (string) - required
- **Query parameters**
  - `userId` (string) - required (hashed user id or raw wallet address)
- **Header parameters**
  - None
- **Request body**
  - Not applicable

**Responses**
- **200** - Job status (same schema as GET /jobs)
- **400** - Invalid jobId or missing userId
- **404** - Not found

### chat

#### GET /chat
**Summary:** Fetch a chat document for a user.
**Description:** Returns stored chat messages and pii_parameters for the given userId and chatId.
**Auth required:** Yes (wallet auth or API key)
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
**Auth required:** Yes (wallet auth or API key)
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
**Description:** Returns a list of chats with pin metadata. Results are server-sorted (pinned chats first).
**Auth required:** Yes (wallet auth or API key)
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
    "updated_at": 1766282460000,
    "is_pinned": true,
    "pinned_at": 1766282465000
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

#### POST /chat-history/pin
**Summary:** Pin a chat in history.
**Description:** Marks one chat as pinned (`is_pinned=true`) and moves pinned chats to the top. Maximum pinned chats per user is 5.
**Wallet auth action:** `chat_history_write`
**Auth required:** Yes (wallet auth or API key)
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Request body**
  - Content-Type(s): application/json
  - Schema: `{ userId: string, chatId: string }`
  - Example JSON body:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "chatId": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85"
}
```

**Responses**
- **200** - Updated pin state
  - Example response body:
```json
{
  "chatId": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85",
  "isPinned": true,
  "pinnedAt": 1766282465000,
  "pinnedCount": 3,
  "maxPinnedChats": 5
}
```
- **400** - Missing/invalid parameters or pin cap reached
- **404** - Chat history or chat id not found

**Errors**
- `MAX_PINNED_CHATS_REACHED` when trying to pin more than 5 chats.

#### POST /chat-history/unpin
**Summary:** Unpin a chat in history.
**Description:** Marks one chat as unpinned (`is_pinned=false`) and clears `pinned_at`.
**Wallet auth action:** `chat_history_write`
**Auth required:** Yes (wallet auth or API key)
**Scopes/Permissions:** Not specified in input
**Rate limit:** Not specified in input

**Request**
- **Path parameters**
  - None
- **Query parameters**
  - None
- **Header parameters**
  - Content-Type: application/json
- **Request body**
  - Content-Type(s): application/json
  - Schema: `{ userId: string, chatId: string }`
  - Example JSON body:
```json
{
  "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac",
  "chatId": "0b134f3b-2b25-4d6f-8b02-8c7f3b0e5d85"
}
```

**Responses**
- **200** - Updated pin state
- **400** - Missing or invalid parameters
- **404** - Chat history or chat id not found

#### DELETE /chat-history
**Summary:** Delete all chat history for a user.
**Description:** Removes the chat history file from Pinata/IPFS.
**Auth required:** Yes (wallet auth or API key)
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
      "unit_amount_major": 9.99,
      "unit_amount_decimal": "9.99",
      "display_amount": "$9.99",
      "display_price": "$9.99/month",
      "currency": "usd",
      "recurring": {"interval": "month", "interval_count": 1},
      "nickname": "Basic",
      "product": "prod_123",
      "plan_max_usd_spent": 6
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
**Auth required:** Yes (wallet auth or API key)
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
**Auth required:** Yes (wallet auth or API key)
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
**Auth required:** Yes (wallet auth or API key)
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
**Auth required:** Yes (wallet auth or API key)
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
