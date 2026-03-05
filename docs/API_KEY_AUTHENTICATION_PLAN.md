# API Key Authentication System - Implementation Notes

## Overview

This document describes the implemented OpenAI-compatible API with API key authentication, rate limiting, and usage tracking. External developers can access models through the Pryv TEE server using API keys, similar to OpenAI's API.

---

## Table of Contents

1. [Current State (What Exists Today)](#current-state-what-exists-today)
2. [Architecture Overview](#architecture-overview)
3. [Backend Implementation](#backend-implementation)
4. [Frontend Integration Guide](#frontend-integration-guide)
5. [API Endpoints Reference](#api-endpoints-reference)
6. [Security Considerations](#security-considerations)
7. [Testing Strategy](#testing-strategy)

---

## Current State (What Exists Today)

Before we add API keys, it's important to be explicit about **what is already implemented** in this repo so this plan stays implementation-accurate.

### Existing server framework and endpoints (implemented)

- **Framework**: The server is **Flask** (`app.py`).
- **Wallet signature auth (existing)**: `GET /user-hash`
  - Query params: `walletAddress`, `message`, `signature`
  - Behavior: verifies signature and returns `{ "user_hash": "<salted_hash>" }`.
  - Important: today, `/user-hash` does **not** enforce nonce/timestamp freshness (it accepts any message); we will add replay protection **only** for the new key-management endpoints (see below) without breaking existing clients.
- **Inference endpoint for the current UI (existing)**: `POST /prompt`
  - Uses `userId` (hashed user id), `chatId`, `modelId`, etc.
  - Streaming format: **NDJSON** (newline-delimited JSON objects), not OpenAI SSE.
  - This endpoint is considered the internal/UI API.

### Public API surface (implemented)

This plan adds a **new public API surface** that is OpenAI-compatible and uses API keys:

- `GET /v1/models`
- `GET /v1/models/{id}`
- `POST /v1/chat/completions`
- `POST /v1/pii/preview`
- `POST /api/v1/keys` / `GET /api/v1/keys` / `DELETE /api/v1/keys/{key_id}`
- `GET /api/v1/billing/credit-packs`
- `POST /api/v1/billing/checkout`
- `GET /api/v1/billing/balance`
- `GET /api/v1/billing/ledger`

These `/v1/*` endpoints will be separate from `/prompt` and will use **`Authorization: Bearer <api_key>`**.

### Notes on streaming + lookup

- `/prompt` streams NDJSON today; `/v1/chat/completions` uses SSE (`data: ...\n\n`, `[DONE]`).
- API keys are looked up by deterministic **index hash** (peppered SHA-256). Optional bcrypt hashes are used only for verification.
- **Model availability is dynamic**. Always use `GET /v1/models` as the source of truth, and handle provider rate limits (some models can return `429` even when your API key is valid).

## Architecture Overview

### Components

1. **API Key Storage & Management** - Secure storage of API keys in Pinata
2. **Authentication Middleware** - Bearer token validation
3. **Rate Limiting** - Per-key rate limits (RPM and TPM)
4. **OpenAI-Compatible Endpoints** - Standard API format for easy integration
5. **Usage Tracking & Billing** - Track usage for billing purposes
6. **Key Management API** - Endpoints for creating/managing keys (wallet-authenticated)

---

## Backend Implementation

### 1. API Key Storage & Management

#### New Data Structures (`data_structures.py`)

```python
class ApiKey(TypedDict):
    key_id: str
    # IMPORTANT: Do not rely on bcrypt for lookup (it is salted).
    # We store:
    # - key_index_hash: deterministic hash for lookup (peppered sha256)
    # - key_bcrypt_hash: optional bcrypt hash for defense-in-depth verification
    key_index_hash: str
    key_bcrypt_hash: str | None
    account_user_id: str  # Hashed user ID from wallet
    name: str  # User-friendly name for the key
    created_at: int  # Timestamp in milliseconds
    last_used_at: int | None  # Timestamp of last usage
    rate_limit_rpm: int  # Requests per minute
    rate_limit_tpm: int  # Tokens per minute
    daily_spend_limit_usd: float | None  # Optional USD cap per UTC day
    is_active: bool  # Whether key is active/revoked
    metadata: dict  # Freeform metadata (never includes the plain API key)

class ApiKeyUsage(TypedDict):
    key_id: str
    timestamp: int  # Timestamp in milliseconds
    model_id: ModelId
    input_tokens: int
    output_tokens: int
    cost_usd: float
    request_id: str | None
    status: Literal["ok", "rate_limited", "error"]
```

#### Storage Functions (`pinata.py`)

- `save_api_key(api_key: ApiKey, user_id: str)` - Store API key record in Pinata (**never** store the plain API key; store `key_index_hash` + optional `key_bcrypt_hash` + masked preview + metadata)
- `get_api_key_by_index_hash(key_index_hash: str) -> tuple[ApiKey, str | None]` - Retrieve API key by deterministic index hash
- `get_api_keys_by_user(user_id: str) -> list[ApiKey]` - List all API keys for a user
- `delete_api_key(key_id: str, user_id: str)` - Revoke an API key
- `update_api_key_usage(key_id: str, usage: ApiKeyUsage)` - Track usage for billing
- `get_api_key_usage_stats(key_id: str, start_time: int, end_time: int) -> list[ApiKeyUsage]` - Retrieve usage statistics

#### Key Generation (`api_key_functions.py` - new file)

- `generate_api_key() -> tuple[str, str, str | None]` - Generate secure API key (returns plain key + index hash + optional bcrypt verify hash)
  - Format: `pryv_<random_64_char_hex_string>`
  - Returns: `(plain_key, key_index_hash, key_bcrypt_hash)`
- `compute_api_key_index_hash(key: str) -> str` - Deterministic lookup hash (SHA-256 with server-side pepper)
- `bcrypt_hash_api_key(key: str) -> str` - Optional bcrypt hash for defense-in-depth verification
- `verify_api_key_bcrypt(key: str, key_bcrypt_hash: str) -> bool` - Verify API key against bcrypt hash

### 2. Authentication Middleware

#### New File (`api_auth.py`)

```python
from functools import wraps
from flask import request, jsonify

def require_api_key(f):
    """Flask decorator that validates API key from Authorization header."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get("Authorization")

        if not auth_header or not auth_header.startswith("Bearer "):
            return jsonify({
                "error": {
                    "message": "Missing or invalid API key",
                    "type": "authentication_error",
                    "code": "missing_api_key"
                }
            }), 401

        api_key = auth_header.replace("Bearer ", "").strip()
        # Validate and retrieve API key data
        # Attach to request.api_key_data for use in endpoints
        # Return 401 if invalid/inactive

        return f(*args, **kwargs)
    return decorated_function
```

### 3. Rate Limiting

#### Rate Limiter (`rate_limiter.py`)

```python
class RateLimiter:
    """In-memory rate limiter (RPM + TPM, 60s sliding window)."""

    def check_rate_limit(
        self,
        key_id: str,
        tokens: int
    ) -> tuple[bool, dict]:
        """
        Check if request is within rate limits.
        Returns: (allowed: bool, rate_limit_info: dict)
        """
        # Track requests and tokens in sliding window
        # Return (False, {...}) with Retry-After info when limit exceeded
        pass
```

**Rate Limit Tracking:**
- Track requests per minute (RPM) per API key
- Track tokens per minute (TPM) per API key
- Uses a 60s sliding window
- In-memory by default; uses SQLite when `RATE_LIMIT_DB_PATH` is set
- Returns `429 Too Many Requests` with `Retry-After` header when exceeded

### 4. OpenAI-Compatible Endpoints

#### Routes (`app.py`)

**POST /v1/chat/completions**
- OpenAI-compatible chat endpoint
- Accepts: `model`, `messages`, `stream`, `temperature`, `max_tokens`, etc.
- Maps internal model IDs to OpenAI format
- Supports streaming responses (SSE)
- Uses existing `stream_ai_response` from `ai_functions.py`

**GET /v1/models**
- List available models in OpenAI format
- Returns model list with capabilities

**GET /v1/models/{model_id}**
- Get specific model details

**Request/Response Mapping:**
- Convert OpenAI request format to internal format
- Convert internal response format to OpenAI format
- Handle streaming chunks in OpenAI SSE format (`data: {...}\n\n`)

**POST /v1/pii/preview**
- OpenAI-compatible preview endpoint
- Charges a fixed $0.05 (50,000 microusd) on success

### 5. API Key Management Endpoints

All key management endpoints require **wallet authentication** (signature verification), similar to `/user-hash`, but with an important hardening difference:

- `/user-hash` exists today for compatibility and does not enforce message freshness.
- **`/api/v1/keys*` MUST enforce anti-replay**: the signed message must include a nonce + timestamp and must be recent (e.g., < 5 minutes old). Nonces must be single-use (in-memory LRU is acceptable initially).

**POST /api/v1/keys**
- Create new API key
- Requires: Wallet signature authentication
- Body (minimum): `{ "walletAddress": string, "message": string, "signature": string, "name": string }`
- Body (optional limits): `{ "rate_limit_rpm": number, "rate_limit_tpm": number, "daily_spend_limit_usd": number }`
- Returns: `{ "api_key": string, "key_id": string, "created_at": number }`
- **Important**: API key is only shown once during creation

**GET /api/v1/keys**
- List user's API keys
- Requires: Wallet signature authentication
- Returns: `{ "keys": [ApiKey] }` (without actual key values)

**DELETE /api/v1/keys/{key_id}**
- Revoke API key
- Requires: Wallet signature authentication
- Returns: `{ "success": true }`

**GET /api/v1/keys/{key_id}/usage**
- Get usage statistics
- Requires: Wallet signature authentication
- Query params: `start_time` (optional), `end_time` (optional)
- Returns: `{ "usage": [ApiKeyUsage], "total_cost": number, "total_requests": number }`

### 6. Usage Tracking & Billing

**Integration Points:**
- Track usage in `stream_ai_response` when called via API key
- Store usage records in Pinata using `update_api_key_usage`
- Calculate costs using existing `calculate_price_for_text` from `ai_functions.py`
- Aggregate usage for billing reports

**Usage Tracking:**
- Log each API request with: timestamp, model, input/output tokens, cost
- Store in Pinata with time-based partitioning for efficient queries
- Support querying by date range for billing

### 7. Error Handling

**Standardized Error Responses** (OpenAI-compatible):

```json
{
  "error": {
    "message": "Error description",
    "type": "error_type",
    "code": "error_code"
  }
}
```

**Error Codes:**
- `401 Unauthorized` - Invalid/missing API key
- `429 Too Many Requests` - Rate limit exceeded (includes `Retry-After` header)
- `400 Bad Request` - Invalid parameters
- `500 Internal Server Error` - Server errors

**Provider rate limits:**
- Some providers can return `429` with provider-specific codes (for example Gemini returning `rate_limit`).
- Clients should treat these as retryable with backoff.

---

## Frontend Integration Guide

### Prerequisites

The frontend must use wallet signature authentication for all API key management endpoints (`/api/v1/keys*`).

Important: while `/user-hash` exists today and accepts arbitrary messages, **key management must use a strict message format** (nonce + timestamp) so signatures cannot be replayed.

### Required wallet-auth message format (anti-replay)

For `/api/v1/keys*`, the client MUST sign a message that includes:

- `action`: what operation is being authorized (create/list/revoke/usage)
- `nonce`: a unique random value (UUID recommended)
- `ts`: an ISO timestamp
- (optional but recommended) `keyId`: when operating on a specific key

**Recommended message template (string):**

```
Pryv API key mgmt | action=<action> | keyId=<keyId_or_empty> | nonce=<uuid> | ts=<iso8601>
```

**Server-side rules (to implement):**

- Verify signature using the full message string (`verify_signature(message, signature, walletAddress)`).
- Parse `nonce` and `ts` from the message and enforce:
  - `ts` must be recent (e.g. within 5 minutes of server time)
  - `nonce` must be single-use (store recently seen nonces in an in-memory LRU cache for ~10 minutes)
- Return `401`/`403` if verification fails, and `400` if required fields are missing.

**Examples (messages to sign):**

- Create key: `Pryv API key mgmt | action=create | keyId= | nonce=8b0d8e6d-... | ts=2025-12-12T10:05:00Z`
- List keys: `Pryv API key mgmt | action=list | keyId= | nonce=1e2c3a4b-... | ts=2025-12-12T10:05:30Z`
- Revoke key: `Pryv API key mgmt | action=revoke | keyId=key_xyz789 | nonce=9a8b7c6d-... | ts=2025-12-12T10:06:00Z`
- Get usage: `Pryv API key mgmt | action=usage | keyId=key_xyz789 | nonce=0f1e2d3c-... | ts=2025-12-12T10:06:30Z`

### Step 1: Get Hashed User ID

Before managing API keys, the frontend must first obtain the hashed user ID using wallet authentication:

```typescript
async function getUserHash(
  walletAddress: string,
  message: string,
  signature: string
): Promise<string> {
  const response = await fetch(
    `${baseUrl}/user-hash?walletAddress=${walletAddress}&message=${encodeURIComponent(message)}&signature=${signature}`
  );

  if (!response.ok) {
    throw new Error("Failed to get user hash");
  }

  const data = await response.json();
  return data.user_hash; // Hashed user ID
}
```

### Step 2: Create API Key

To create a new API key, send a POST request with wallet authentication:

```typescript
async function createApiKey(
  walletAddress: string,
  message: string,
  signature: string,
  keyName: string,
  rateLimitRpm: number = 60,
  rateLimitTpm: number = 100000
): Promise<{ apiKey: string; keyId: string }> {
  const response = await fetch(`${baseUrl}/api/v1/keys`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      walletAddress,
      message,
      signature,
      name: keyName,
      rate_limit_rpm: rateLimitRpm,
      rate_limit_tpm: rateLimitTpm
    })
  });

  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || "Failed to create API key");
  }

  const data = await response.json();

  // IMPORTANT: Store the apiKey securely - it is only shown once.
  // The server will never return the plain key again.
  return {
    apiKey: data.api_key,
    keyId: data.key_id
  };
}
```

**Example Usage:**
```typescript
// User signs a strict anti-replay message with their wallet
const nonce = crypto.randomUUID();
const ts = new Date().toISOString();
const message = `Pryv API key mgmt | action=create | keyId= | nonce=${nonce} | ts=${ts}`;
const signature = await wallet.signMessage(message);

// Create the API key
const { apiKey, keyId } = await createApiKey(
  walletAddress,
  message,
  signature,
  "My Production Key",
  100,  // 100 requests per minute
  200000  // 200k tokens per minute
);

console.log("API Key:", apiKey); // Store this securely!
console.log("Key ID:", keyId);
```

### Step 3: List API Keys

Retrieve all API keys for the authenticated user:

```typescript
async function listApiKeys(
  walletAddress: string,
  message: string,
  signature: string
): Promise<ApiKey[]> {
  const response = await fetch(
    `${baseUrl}/api/v1/keys?walletAddress=${walletAddress}&message=${encodeURIComponent(message)}&signature=${signature}`
  );

  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || "Failed to list API keys");
  }

  const data = await response.json();
  return data.keys;
}
```

**Response Format:**
```typescript
interface ApiKey {
  key_id: string;
  name: string;
  created_at: number;
  last_used_at: number | null;
  rate_limit_rpm: number;
  rate_limit_tpm: number;
  is_active: boolean;
  // Note: api_key field is NOT included for security
}
```

### Step 4: View Usage Statistics

Get usage statistics for a specific API key:

```typescript
async function getApiKeyUsage(
  walletAddress: string,
  message: string,
  signature: string,
  keyId: string,
  startTime?: number,
  endTime?: number
): Promise<{
  usage: ApiKeyUsage[];
  total_cost: number;
  total_requests: number;
}> {
  const params = new URLSearchParams({
    walletAddress,
    message,
    signature
  });

  if (startTime) params.append("start_time", startTime.toString());
  if (endTime) params.append("end_time", endTime.toString());

  const response = await fetch(
    `${baseUrl}/api/v1/keys/${keyId}/usage?${params.toString()}`
  );

  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || "Failed to get usage stats");
  }

  return await response.json();
}
```

**Response Format:**
```typescript
interface ApiKeyUsage {
  key_id: string;
  timestamp: number;
  model_id: string;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

interface UsageResponse {
  usage: ApiKeyUsage[];
  total_cost: number;
  total_requests: number;
}
```

**Example Usage:**
```typescript
// Get usage for the last 30 days
const endTime = Date.now();
const startTime = endTime - (30 * 24 * 60 * 60 * 1000);

const message = "Get API key usage";
const signature = await wallet.signMessage(message);

const usage = await getApiKeyUsage(
  walletAddress,
  message,
  signature,
  keyId,
  startTime,
  endTime
);

console.log(`Total requests: ${usage.total_requests}`);
console.log(`Total cost: $${usage.total_cost.toFixed(4)}`);
```

### Step 5: View Rate Limits

Rate limit information is included in the API key object when listing keys. You can also check current rate limit status by making a test request to the API.

**Rate Limit Headers** (included in API responses):
```
X-RateLimit-Limit-RPM: 100
X-RateLimit-Remaining-RPM: 95
X-RateLimit-Reset-RPM: 1633024800

X-RateLimit-Limit-TPM: 200000
X-RateLimit-Remaining-TPM: 150000
X-RateLimit-Reset-TPM: 1633024800
```

### Step 6: Revoke API Key

Delete/revoke an API key:

```typescript
async function revokeApiKey(
  walletAddress: string,
  message: string,
  signature: string,
  keyId: string
): Promise<void> {
  const response = await fetch(`${baseUrl}/api/v1/keys/${keyId}`, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      walletAddress,
      message,
      signature
    })
  });

  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || "Failed to revoke API key");
  }
}
```

### Step 7: Using API Keys with OpenAI-Compatible Endpoints

Once you have an API key, use it to make requests to the OpenAI-compatible endpoints:

```typescript
async function chatCompletion(
  apiKey: string,
  model: string,
  messages: Array<{ role: string; content: string }>,
  stream: boolean = false
): Promise<any> {
  const response = await fetch(`${baseUrl}/v1/chat/completions`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${apiKey}`,
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      model,
      messages,
      stream
    })
  });

  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || "API request failed");
  }

  if (stream) {
    // Handle streaming response
    return response.body;
  }

  return await response.json();
}
```

**Example Usage:**
```typescript
const apiKey = "pryv_abc123..."; // From Step 2

const response = await chatCompletion(
  apiKey,
  "gpt-5.2",
  [
    { role: "user", content: "Hello, how are you?" }
  ],
  false
);

console.log(response.choices[0].message.content);
```

**Streaming Example:**
```typescript
const apiKey = "pryv_abc123...";

const stream = await chatCompletion(
  apiKey,
  "gpt-5.2",
  [
    { role: "user", content: "Tell me a story" }
  ],
  true
);

const reader = stream.getReader();
const decoder = new TextDecoder();

while (true) {
  const { done, value } = await reader.read();
  if (done) break;

  const chunk = decoder.decode(value);
  const lines = chunk.split("\n\n");

  for (const line of lines) {
    if (line.startsWith("data: ")) {
      const data = JSON.parse(line.slice(6));
      if (data.choices?.[0]?.delta?.content) {
        process.stdout.write(data.choices[0].delta.content);
      }
    }
  }
}
```

### Quickstart (curl)

Create an API key (requires a wallet-signed message; `SIGNATURE_HEX` comes from the wallet):

```bash
BASE_URL="http://localhost:5000"
WALLET="0x..."
NONCE="$(uuidgen | tr '[:upper:]' '[:lower:]')"
TS="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
MESSAGE="Pryv API key mgmt | action=create | keyId= | nonce=${NONCE} | ts=${TS}"
SIGNATURE_HEX="0x..." # produced by signing MESSAGE with WALLET

curl -sS "${BASE_URL}/api/v1/keys" \
  -H "Content-Type: application/json" \
  -d "$(jq -nc \
    --arg walletAddress "$WALLET" \
    --arg message "$MESSAGE" \
    --arg signature "$SIGNATURE_HEX" \
    --arg name "My Production Key" \
    '{walletAddress:$walletAddress,message:$message,signature:$signature,name:$name,rate_limit_rpm:100,rate_limit_tpm:200000}')" \
  | jq .
```

Call OpenAI-compatible chat completions (non-streaming):

```bash
API_KEY="pryv_..." # returned by POST /api/v1/keys (shown once)

curl -sS "${BASE_URL}/v1/chat/completions" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-5.2",
    "messages": [{"role":"user","content":"Hello!"}],
    "stream": false
  }' | jq .
```

Call OpenAI-compatible chat completions (streaming SSE):

```bash
curl -N "${BASE_URL}/v1/chat/completions" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-5.2",
    "messages": [{"role":"user","content":"Tell me a story in 3 sentences."}],
    "stream": true
  }'
```

### Quickstart (Python)

Non-streaming:

```python
import requests

BASE_URL = "http://localhost:5000"
API_KEY = "pryv_..."

r = requests.post(
    f"{BASE_URL}/v1/chat/completions",
    headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
    json={
        "model": "gpt-5.2",
        "messages": [{"role": "user", "content": "Hello!"}],
        "stream": False,
    },
    timeout=60,
)
r.raise_for_status()
print(r.json()["choices"][0]["message"]["content"])
```

Streaming (basic SSE parsing):

```python
import json
import requests

BASE_URL = "http://localhost:5000"
API_KEY = "pryv_..."

with requests.post(
    f"{BASE_URL}/v1/chat/completions",
    headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
    json={
        "model": "gpt-5.2",
        "messages": [{"role": "user", "content": "Stream a short poem."}],
        "stream": True,
    },
    stream=True,
    timeout=60,
) as r:
    r.raise_for_status()
    for raw in r.iter_lines():
        if not raw:
            continue
        line = raw.decode("utf-8", errors="ignore")
        if not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if data == "[DONE]":
            break
        evt = json.loads(data)
        delta = evt.get("choices", [{}])[0].get("delta", {}).get("content")
        if delta:
            print(delta, end="", flush=True)
print()
```

### Complete Frontend Example

```typescript
// Complete example: Create key, use it, check usage, revoke it

async function completeExample() {
  // 1. Get user hash
  const message = "Access Pryv TEE API"; // backwards compatible endpoint; no nonce/ts requirement today
  const signature = await wallet.signMessage(message);
  const userHash = await getUserHash(walletAddress, message, signature);

  // 2. Create API key
  const createKeyNonce = crypto.randomUUID();
  const createKeyTs = new Date().toISOString();
  const createKeyMessage = `Pryv API key mgmt | action=create | keyId= | nonce=${createKeyNonce} | ts=${createKeyTs}`;
  const createKeySignature = await wallet.signMessage(createKeyMessage);
  const { apiKey, keyId } = await createApiKey(
    walletAddress,
    createKeyMessage,
    createKeySignature,
    "My API Key"
  );

  // Store API key securely (localStorage, secure storage, etc.)
  localStorage.setItem("pryv_api_key", apiKey);

  // 3. Use API key
  const chatResponse = await chatCompletion(
    apiKey,
    "gpt-5.2",
    [{ role: "user", content: "Hello!" }]
  );
  console.log(chatResponse);

  // 4. Check usage
  const usageNonce = crypto.randomUUID();
  const usageTs = new Date().toISOString();
  const usageMessage = `Pryv API key mgmt | action=usage | keyId=${keyId} | nonce=${usageNonce} | ts=${usageTs}`;
  const usageSignature = await wallet.signMessage(usageMessage);
  const usage = await getApiKeyUsage(
    walletAddress,
    usageMessage,
    usageSignature,
    keyId
  );
  console.log("Usage:", usage);

  // 5. List all keys
  const listNonce = crypto.randomUUID();
  const listTs = new Date().toISOString();
  const listMessage = `Pryv API key mgmt | action=list | keyId= | nonce=${listNonce} | ts=${listTs}`;
  const listSignature = await wallet.signMessage(listMessage);
  const keys = await listApiKeys(
    walletAddress,
    listMessage,
    listSignature
  );
  console.log("All keys:", keys);

  // 6. Revoke key (if needed)
  // const revokeMessage = "Revoke key";
  // const revokeSignature = await wallet.signMessage(revokeMessage);
  // await revokeApiKey(walletAddress, revokeMessage, revokeSignature, keyId);
}
```

---

## API Endpoints Reference

### OpenAI-Compatible Endpoints (API Key Authentication)

#### POST /v1/chat/completions
**Authentication:** `Authorization: Bearer <api_key>`

**Compatibility notes (what we will support initially):**

- **Supported**: `model`, `messages`, `stream`
- **Planned (best-effort)**: `max_tokens`, `temperature` (may be ignored depending on provider/model)
- **Not supported initially**: tool-calls/function-calls schema parity with OpenAI; any unsupported fields will be ignored (not error) unless unsafe.

**Request:**
```json
{
  "model": "gpt-5.2",
  "messages": [
    { "role": "user", "content": "Hello!" }
  ],
  "stream": false,
  "temperature": 0.7,
  "max_tokens": 1000
}
```

**Response:**
```json
{
  "id": "chatcmpl-123",
  "object": "chat.completion",
  "created": 1677652288,
  "model": "gpt-5.2",
  "choices": [{
    "index": 0,
    "message": {
      "role": "assistant",
      "content": "Hello! How can I help you?"
    },
    "finish_reason": "stop"
  }],
  "usage": {
    "prompt_tokens": 9,
    "completion_tokens": 12,
    "total_tokens": 21
  }
}
```

**Streaming response format (`stream=true`)**:

- Response is **SSE** (`Content-Type: text/event-stream`).
- Each chunk is a line like `data: {...}\n\n`.
- The server ends the stream with `data: [DONE]\n\n`.

Example (conceptual):

```
data: {"choices":[{"delta":{"content":"Hello"}}]}

data: {"choices":[{"delta":{"content":" world"}}]}

data: [DONE]
```

**Tools / web search (extensions)**:

This repo uses a simple cross-provider tool abstraction.

- Request can include either:
  - `tools: ["web_search"]` (string shorthand), or
  - `tools: [{"type":"web_search"}]` (object form)
- For Grok/xAI you may optionally request `x_search` too:
  - `tools: [{"type":"web_search"},{"type":"x_search"}]`
- For Gemini URL context, also pass `urls: ["https://...", ...]` (the server maps this to Gemini's `urlContext` tool).

Example:

```json
{
  "model": "grok-4-1-fast-reasoning",
  "messages": [{"role":"user","content":"What happened in the news today?"}],
  "tools": ["web_search"],
  "stream": true
}
```

**PII redaction controls (extensions)**:

By default, the server redacts PII in:
- **text** (Presidio)
- **images** (OCR + Presidio, then black rectangles)
- **PDFs** (redaction pipeline; plus provider-specific conversions as needed)

You can control redaction using:

- `skip_pii_redaction`: either
  - boolean: `true` (skip all), or
  - object: `{ "text": boolean, "image": boolean, "pdf": boolean }`
- `pii_entities`: list of entity type strings (upper-case), to override the default set.

**Default entity list (used across text/image/PDF redaction unless overridden):**

- `EMAIL_ADDRESS`
- `PHONE_NUMBER`
- `CREDIT_CARD`
- `CREDIT_CARD_LAST4`
- `US_SSN`
- `US_EIN`
- `US_BANK_NUMBER`
- `US_DRIVER_LICENSE`
- `US_ITIN`
- `US_PASSPORT`
- `UK_NHS`
- `UK_NINO`
- `IBAN_CODE`
- `IP_ADDRESS`
- `CRYPTO`
- `DATE_TIME`
- `DATE`
- `URL`
- `PERSON`
- `LOCATION`
- `NRP`
- `MEDICAL_LICENSE`
- `ADDRESS`
- `RECEIPT_NUMBER`

Example:

```json
{
  "model": "gpt-5.2",
  "messages": [{"role":"user","content":"My email is me@example.com"}],
  "pii_entities": ["EMAIL_ADDRESS"],
  "skip_pii_redaction": {"image": false, "pdf": false, "text": false},
  "stream": false
}
```

**How to pass images**:

Use OpenAI-style multimodal message parts: set `content` to an array with `text` + `image_url`.

The `image_url.url` can be:
- a `data:` URL (`data:image/png;base64,...`) (recommended), or
- an `https://` URL (the server will fetch it and convert to data URL before sending upstream; it will also apply image redaction unless disabled).

Example:

```json
{
  "model": "claude-sonnet-4-6",
  "messages": [
    {
      "role": "user",
      "content": [
        {"type":"text","text":"What email address is in this image?"},
        {"type":"image_url","image_url":{"url":"data:image/png;base64,AAAA...","detail":"auto"}}
      ]
    }
  ],
  "stream": false
}
```

**How to pass PDFs**:

OpenAI's classic `chat/completions` schema has no standard PDF field, so we support a **server extension**:

- `pdfs`: array of objects `{ "base64": "<pdf_base64>", "file_name": "optional.pdf" }`

Notes:
- PDFs will be redacted unless `skip_pii_redaction.pdf` is true.
- Provider handling:
  - OpenAI: server converts PDFs to `input_file` parts for the Responses API
  - Anthropic: server maps PDFs to `document` blocks
  - Gemini: server maps PDFs to `inline_data` (`application/pdf`)
  - xAI: server converts PDFs to JPEG page images (xAI doesn't accept native PDFs)

Example:

```json
{
  "model": "gpt-5.2",
  "messages": [{"role":"user","content":"Summarize the attached document."}],
  "pdfs": [{"base64":"JVBERi0xLjcKJc...","file_name":"document.pdf"}],
  "stream": false
}
```

#### GET /v1/models
**Authentication:** `Authorization: Bearer <api_key>`

**Response:**
```json
{
  "object": "list",
  "data": [
    {
      "id": "gpt-5.2",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "gpt-5.2",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "grok-4-1-fast-reasoning",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "claude-sonnet-4-6",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "claude-opus-4-6",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "gemini-3.1-pro-preview",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    }
  ]
}
```

### API Key Management Endpoints (Wallet Authentication)

#### POST /api/v1/keys
**Authentication:** Wallet signature (in request body)

**Request:**
```json
{
  "walletAddress": "0x...",
  "message": "Pryv API key mgmt | action=create | keyId= | nonce=<uuid> | ts=<iso8601>",
  "signature": "0x...",
  "name": "My API Key",
  "rate_limit_rpm": 100,
  "rate_limit_tpm": 200000
}
```

**Response:**
```json
{
  "api_key": "pryv_abc123...",
  "key_id": "key_xyz789",
  "created_at": 1677652288000
}
```

#### GET /api/v1/keys
**Authentication:** Wallet signature (query parameters)

**Request:**
```
GET /api/v1/keys?walletAddress=0x...&message=Pryv%20API%20key%20mgmt%20%7C%20action%3Dlist%20%7C%20keyId%3D%20%7C%20nonce%3D%3Cuuid%3E%20%7C%20ts%3D%3Ciso8601%3E&signature=0x...
```

**Response:**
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

#### DELETE /api/v1/keys/{key_id}
**Authentication:** Wallet signature (in request body)

**Request:**
```json
{
  "walletAddress": "0x...",
  "message": "Pryv API key mgmt | action=revoke | keyId=key_xyz789 | nonce=<uuid> | ts=<iso8601>",
  "signature": "0x..."
}
```

**Response:**
```json
{
  "success": true
}
```

#### GET /api/v1/keys/{key_id}/usage
**Authentication:** Wallet signature (query parameters)

**Request:**
```
GET /api/v1/keys/{key_id}/usage?walletAddress=0x...&message=Pryv%20API%20key%20mgmt%20%7C%20action%3Dusage%20%7C%20keyId%3Dkey_xyz789%20%7C%20nonce%3D%3Cuuid%3E%20%7C%20ts%3D%3Ciso8601%3E&signature=0x...&start_time=1677652288000&end_time=1677738688000
```

**Response:**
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

---

## Security Considerations

1. **API Key Storage**: Never store plain API keys, only hashes
2. **Key Display**: Show plain key only once during creation
3. **Key Rotation**: Support key revocation and regeneration
4. **Rate Limiting**: Prevent abuse and control costs
5. **CORS**: Restrict API endpoints appropriately
6. **Input Validation**: Validate all inputs to prevent injection attacks
7. **HTTPS Only**: All API endpoints must use HTTPS
8. **Key Format**: Use prefix `pryv_` to identify keys
9. **Key Length**: Minimum 64 characters for security

---

## Testing Strategy

1. **Unit Tests:**
   - API key generation and hashing
   - Rate limiter logic
   - Authentication middleware

2. **Integration Tests:**
   - End-to-end API key creation flow
   - OpenAI-compatible endpoint requests
   - Rate limiting enforcement
   - Usage tracking

3. **Security Tests:**
   - Invalid API key rejection
   - Revoked key rejection
   - Rate limit enforcement
   - Wallet signature validation

---

## Implementation Files

### New Files:
- `api_auth.py` - Authentication middleware
- `rate_limiter.py` - Rate limiting logic
- `api_key_functions.py` - API key generation and hashing utilities

### Modified Files:
- `app.py` - Add new API endpoints and integrate middleware
- `data_structures.py` - Add API key data structures
- `pinata.py` - Add API key storage functions
- `ai_functions.py` - Add usage tracking hooks (or pass through context)

---

## Next Steps

1. Implement data structures and storage functions
2. Build authentication middleware
3. Implement rate limiting
4. Create OpenAI-compatible endpoints
5. Add API key management endpoints
6. Integrate usage tracking
7. Write comprehensive tests
8. Create API documentation
9. Deploy and monitor

---

## Deep-Dive Addendum (Implementation-Grade Detail)

### 0) Goals & Constraints
- OpenAI-compatible surface (`/v1/chat/completions`, `/v1/models`, `/v1/models/{id}`) using API keys.
- Separate key-management surface using wallet signature auth.
- Strong abuse controls: RPM + TPM + daily spend caps per key + global kill-switch.
- Accurate usage metering for billing/export; single source for model pricing/mapping.

### 1) Data & Storage
- **Key schema** (`data_structures.py`)
  - `key_id` (UUID v4)
  - `key_index_hash` (deterministic lookup hash, e.g. `sha256(pepper + api_key)`)
  - `key_bcrypt_hash` (optional bcrypt verify hash; **NOT** used for lookup)
  - `user_id` (hashed wallet)
  - `name`, `created_at`, `last_used_at`
  - `rate_limit_rpm`, `rate_limit_tpm`, `daily_spend_limit_usd`
  - `is_active`, `metadata` (json), `last_error_at`
- **Usage event schema**
  - `key_id`, `timestamp_ms`, `model_id`, `input_tokens`, `output_tokens`, `cost_usd`, `request_id`, `status` (`ok`|`rate_limited`|`error`), `latency_ms`, `ip_hash` (optional, salted SHA256 of IP).
- **Pinata/IPFS layout** (`pinata.py`)
  - Keys per user: file `api-keys.json` in group `PNT_API_KEYS_GROUP`; list of keys (no plain keys).
  - Usage per key per day: `usage/{key_id}/{yyyy-mm-dd}.json` in `PNT_API_KEY_USAGE_GROUP`; append/replace daily.
  - Caching: LRU with TTL 5 to 10 min for keys; invalidate on writes.
- **Env for groups**: `PNT_API_KEYS_GROUP_ID`, `PNT_API_KEY_USAGE_GROUP_ID`; fail loud (503) if missing.

### 2) Key Generation & Security
- **Key format**: `pryv_` + 56 to 64 chars URL-safe base64 or hex (>= 64 chars total).
- **Hashing/lookup (correct approach)**:
  - `key_index_hash = sha256(API_KEY_INDEX_PEPPER + api_key)` for **lookup**
  - `key_bcrypt_hash = bcrypt(api_key)` (optional) for **verification**
  - Rounds in `API_KEY_BCRYPT_ROUNDS` (default 12) apply only to bcrypt verification, not lookup.
- **Display**: Plain key only on creation; never log; mask in logs (`pryv_****last6`).
- **Rotation**: Revoke old, issue new; usage history stays with old `key_id`.
- **Revocation**: `is_active = false`; middleware returns 401 `invalid_api_key`.

### 3) Auth Flows
- **Wallet-auth (key mgmt endpoints)**:
  - Require `walletAddress`, `message`, `signature`.
  - Message must include `nonce` + `ts` (ISO) and be <5m old. Keep nonce cache (LRU, 10m) to prevent replay.
  - Validate via `verify_signature`.
- **API-key endpoints**:
  - `Authorization: Bearer <api_key>`.
  - Middleware: parse; reject malformed; compute `key_index_hash`; lookup key record; (optional) verify bcrypt; check `is_active`; attach `request.api_key_ctx = { key_id, user_id, rate_limit_rpm, rate_limit_tpm, daily_spend_limit_usd }`.

### 4) Rate Limiting & Quotas
- Per key: RPM, TPM, Daily spend cap (USD). Defaults via `API_KEY_DEFAULT_RPM`, `API_KEY_DEFAULT_TPM`, `API_KEY_DAILY_SPEND_CAP_USD`.
- Sliding window in-memory (Redis-ready). Pre-check RPM; pre-estimate TPM; reconcile after actual tokens.
- Over-limit → 429 with `Retry-After`; include headers:
  - `X-RateLimit-Limit-RPM`, `X-RateLimit-Remaining-RPM`, `X-RateLimit-Reset-RPM`
  - `X-RateLimit-Limit-TPM`, `X-RateLimit-Remaining-TPM`, `X-RateLimit-Reset-TPM`
- Daily spend: track per key per UTC day; if exceeded → 429 (`daily_spend_exceeded`).
- Safety valves: `API_KEY_GLOBAL_DISABLE=true`; per-model disable list.

### 5) Usage Metering
- After `stream_ai_response` (or on error), record: request_id, key_id, model_id, input_tokens, output_tokens, cost_usd, status, latency_ms, timestamp_ms.
- Cost: use `calculate_price_for_text` and per-model pricing in `models.py`.
- Buffer in memory; flush every N events or 5s to daily usage file. Retry on failure; drop with alert if buffer overflows.
- `/usage` aggregates from daily files; cache aggregates per day per key.

### 6) Endpoint Behaviors (key points)
- **POST /v1/chat/completions**: validate model, roles, size; enforce `max_tokens` per model; support SSE streaming (`data: {...}\n\n`, `[DONE]`). Apply limits pre/post tokens.
- **GET /v1/models**: return only active models (`owned_by: "pryv"`).
- **GET /v1/models/{id}**: 404 on unknown or inactive.
- **Key mgmt**:
  - `POST /api/v1/keys`: create; optional custom limits within allowed ranges; returns `api_key` once + `key_id`.
  - `GET /api/v1/keys`: list masked keys with limits and `last_used_at`.
  - `DELETE /api/v1/keys/{key_id}`: idempotent deactivate.
  - `GET /api/v1/keys/{key_id}/usage`: supports `start_time`, `end_time`, `page`, `page_size`; returns aggregates (`total_cost`, `total_requests`, `total_tokens`).

### 7) Validation & Error Codes
- 401: `missing_api_key`, `invalid_api_key`, `inactive_api_key`
- 429: `rate_limit_exceeded_rpm`, `rate_limit_exceeded_tpm`, `daily_spend_exceeded`
- 400: `invalid_model`, `invalid_params` (with `details`)
- 500: `internal_error`
- Always include `request_id` header; log with it.

### 8) Security Hardening
- HTTPS only; HSTS at edge.
- CORS: restrict for key mgmt; default deny for API-key endpoints unless explicitly allowed (server-to-server).
- Logging: never log plain keys; mask.
- Replay protection for wallet signatures (nonce + expiry).
- Brute-force guard: throttle repeated invalid bearer attempts per IP (short temp ban).
- Input limits: keep body limit; add JSON depth/array length checks for chat/completions.
- Observability: structured logs with `request_id`, `key_id`, `model_id`, latency, tokens, cost, rate-limit decisions.

### 9) Frontend Integration (richer guidance)
- **Wallet auth message**: `Pryv API auth | nonce=<uuid> | ts=<iso>`; expires in 5m.
- **Flow**: connect wallet → sign → `/user-hash` → store `hashedUserId`.
- **Create key**: send signed wallet payload; store `api_key` securely (avoid localStorage if possible; prefer secure storage or server-side issuance).
- **List keys**: show limits, `last_used_at`, active state; offer rotate (create new + revoke old).
- **Usage view**: paginate; show cost/tokens; show estimated remaining daily cap (server can return cap and spent).
- **Rate limit UX**: read headers; back off on 429 using `Retry-After`.
- **Streaming handling**: parse SSE lines; stop on `[DONE]`.
- **Security hygiene**: never log keys; rotate on leak; scope limits tightly for client-side keys.

### 10) Config & Ops
- Env: `API_KEY_INDEX_PEPPER`, `API_KEY_BCRYPT_ROUNDS`, `API_KEY_DEFAULT_RPM`, `API_KEY_DEFAULT_TPM`, `API_KEY_DAILY_SPEND_CAP_USD`, `API_KEY_GLOBAL_DISABLE`, `PNT_API_KEYS_GROUP_ID`, `PNT_API_KEY_USAGE_GROUP_ID`.
- Kill switches: global disable; per-model disable list.
- Metrics: requests, tokens, cost per model/provider/key; rate-limit hits; error rates; flush failures.
- Alerts: high 401 or 429, spend overages, usage flush failures.
- Startup checks: verify Pinata group IDs; fail loud if missing.

### 11) Testing (expanded)
- Unit: key gen/hash/verify; rate limiter windows; signature freshness/replay; request validation; masking.
- Integration: key lifecycle; RPM and TPM exceed; daily spend cap; streaming happy path; model validation; usage aggregation.
- Load: soak RPM and TPM; ensure no unbounded memory.
- Security: replay old signatures; brute-force invalid keys; log scrubbing.

### 12) Implementation Order
1) Schemas + storage helpers (`data_structures.py`, `pinata.py`, group envs).
2) Key crypto utils (`api_key_functions.py`).
3) Auth middleware (`api_auth.py`) with signature freshness.
4) Rate limiter (`rate_limiter.py`) + headers.
5) OpenAI-compatible routes (non-stream + stream).
6) Key mgmt routes (create/list/delete/usage).
7) Usage metering + buffering + flush.
8) Error catalog + consistent responses.
9) Docs/examples.
10) Tests (unit → integration → load/security).
# API Key Authentication System - Implementation Notes

## Overview

This document describes the implemented OpenAI-compatible API with API key authentication, rate limiting, and usage tracking. External developers can access models through the Pryv TEE server using API keys, similar to OpenAI's API.

---

## Table of Contents

1. [Current State (What Exists Today)](#current-state-what-exists-today)
2. [Architecture Overview](#architecture-overview)
3. [Backend Implementation](#backend-implementation)
4. [Frontend Integration Guide](#frontend-integration-guide)
5. [API Endpoints Reference](#api-endpoints-reference)
6. [Security Considerations](#security-considerations)
7. [Testing Strategy](#testing-strategy)

---

## Current State (What Exists Today)

Before we add API keys, it's important to be explicit about **what is already implemented** in this repo so this plan stays implementation-accurate.

### Existing server framework and endpoints (implemented)

- **Framework**: The server is **Flask** (`app.py`).
- **Wallet signature auth (existing)**: `GET /user-hash`
  - Query params: `walletAddress`, `message`, `signature`
  - Behavior: verifies signature and returns `{ "user_hash": "<salted_hash>" }`.
  - Important: today, `/user-hash` does **not** enforce nonce/timestamp freshness (it accepts any message); we will add replay protection **only** for the new key-management endpoints (see below) without breaking existing clients.
- **Inference endpoint for the current UI (existing)**: `POST /prompt`
  - Uses `userId` (hashed user id), `chatId`, `modelId`, etc.
  - Streaming format: **NDJSON** (newline-delimited JSON objects), not OpenAI SSE.
  - This endpoint is considered the internal/UI API.

### Public API surface (implemented)

This plan adds a **new public API surface** that is OpenAI-compatible and uses API keys:

- `GET /v1/models`
- `GET /v1/models/{id}`
- `POST /v1/chat/completions`
- `POST /v1/pii/preview`
- `POST /api/v1/keys` / `GET /api/v1/keys` / `DELETE /api/v1/keys/{key_id}`
- `GET /api/v1/billing/credit-packs`
- `POST /api/v1/billing/checkout`
- `GET /api/v1/billing/balance`
- `GET /api/v1/billing/ledger`

These `/v1/*` endpoints will be separate from `/prompt` and will use **`Authorization: Bearer <api_key>`**.

### Notes on streaming + lookup

- `/prompt` streams NDJSON today; `/v1/chat/completions` uses SSE (`data: ...\n\n`, `[DONE]`).
- API keys are looked up by deterministic **index hash** (peppered SHA-256). Optional bcrypt hashes are used only for verification.

## Architecture Overview

### Components

1. **API Key Storage & Management** - Secure storage of API keys in Pinata
2. **Authentication Middleware** - Bearer token validation
3. **Rate Limiting** - Per-key rate limits (RPM and TPM)
4. **OpenAI-Compatible Endpoints** - Standard API format for easy integration
5. **Usage Tracking & Billing** - Track usage for billing purposes
6. **Key Management API** - Endpoints for creating/managing keys (wallet-authenticated)

---

## Backend Implementation

### 1. API Key Storage & Management

#### New Data Structures (`data_structures.py`)

```python
class ApiKey(TypedDict):
    key_id: str
    # IMPORTANT: Do not rely on bcrypt for lookup (it is salted).
    # We store:
    # - key_index_hash: deterministic hash for lookup (peppered sha256)
    # - key_bcrypt_hash: optional bcrypt hash for defense-in-depth verification
    key_index_hash: str
    key_bcrypt_hash: str | None
    account_user_id: str  # Hashed user ID from wallet
    name: str  # User-friendly name for the key
    created_at: int  # Timestamp in milliseconds
    last_used_at: int | None  # Timestamp of last usage
    rate_limit_rpm: int  # Requests per minute
    rate_limit_tpm: int  # Tokens per minute
    daily_spend_limit_usd: float | None  # Optional USD cap per UTC day
    is_active: bool  # Whether key is active/revoked
    metadata: dict  # Freeform metadata (never includes the plain API key)

class ApiKeyUsage(TypedDict):
    key_id: str
    timestamp: int  # Timestamp in milliseconds
    model_id: ModelId
    input_tokens: int
    output_tokens: int
    cost_usd: float
    request_id: str | None
    status: Literal["ok", "rate_limited", "error"]
```

#### Storage Functions (`pinata.py`)

- `save_api_key(api_key: ApiKey, user_id: str)` - Store API key record in Pinata (**never** store the plain API key; store `key_index_hash` + optional `key_bcrypt_hash` + masked preview + metadata)
- `get_api_key_by_index_hash(key_index_hash: str) -> tuple[ApiKey, str | None]` - Retrieve API key by deterministic index hash
- `get_api_keys_by_user(user_id: str) -> list[ApiKey]` - List all API keys for a user
- `delete_api_key(key_id: str, user_id: str)` - Revoke an API key
- `update_api_key_usage(key_id: str, usage: ApiKeyUsage)` - Track usage for billing
- `get_api_key_usage_stats(key_id: str, start_time: int, end_time: int) -> list[ApiKeyUsage]` - Retrieve usage statistics

#### Key Generation (`api_key_functions.py` - new file)

- `generate_api_key() -> tuple[str, str, str | None]` - Generate secure API key (returns plain key + index hash + optional bcrypt verify hash)
  - Format: `pryv_<random_64_char_hex_string>`
  - Returns: `(plain_key, key_index_hash, key_bcrypt_hash)`
- `compute_api_key_index_hash(key: str) -> str` - Deterministic lookup hash (SHA-256 with server-side pepper)
- `bcrypt_hash_api_key(key: str) -> str` - Optional bcrypt hash for defense-in-depth verification
- `verify_api_key_bcrypt(key: str, key_bcrypt_hash: str) -> bool` - Verify API key against bcrypt hash

### 2. Authentication Middleware

#### New File (`api_auth.py`)

```python
from functools import wraps
from flask import request, jsonify

def require_api_key(f):
    """Flask decorator that validates API key from Authorization header."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get('Authorization')
        
        if not auth_header or not auth_header.startswith('Bearer '):
            return jsonify({
                "error": {
                    "message": "Missing or invalid API key",
                    "type": "authentication_error",
                    "code": "missing_api_key"
                }
            }), 401
        
        api_key = auth_header.replace('Bearer ', '').strip()
        # Validate and retrieve API key data
        # Attach to request.api_key_data for use in endpoints
        # Return 401 if invalid/inactive
        
        return f(*args, **kwargs)
    return decorated_function
```

### 3. Rate Limiting

#### Rate Limiter (`rate_limiter.py`)

```python
class RateLimiter:
    """In-memory rate limiter (RPM + TPM, 60s sliding window)."""
    
    def check_rate_limit(
        self, 
        key_id: str, 
        tokens: int
    ) -> tuple[bool, dict]:
        """
        Check if request is within rate limits.
        Returns: (allowed: bool, rate_limit_info: dict)
        """
        # Track requests and tokens in sliding window
        # Return (False, {...}) with Retry-After info when limit exceeded
        pass
```

**Rate Limit Tracking:**
- Track requests per minute (RPM) per API key
- Track tokens per minute (TPM) per API key
- Uses a 60s sliding window
- In-memory by default; uses SQLite when `RATE_LIMIT_DB_PATH` is set
- Returns `429 Too Many Requests` with `Retry-After` header when exceeded

### 4. OpenAI-Compatible Endpoints

#### New Routes (`app.py`)

**POST /v1/chat/completions**
- OpenAI-compatible chat endpoint
- Accepts: `model`, `messages`, `stream`, `temperature`, `max_tokens`, etc.
- Maps internal model IDs to OpenAI format
- Supports streaming responses (SSE)
- Uses existing `stream_ai_response` from `ai_functions.py`

**GET /v1/models**
- List available models in OpenAI format
- Returns model list with capabilities

**GET /v1/models/{model_id}**
- Get specific model details

**Request/Response Mapping:**
- Convert OpenAI request format to internal format
- Convert internal response format to OpenAI format
- Handle streaming chunks in OpenAI SSE format (`data: {...}\n\n`)

**POST /v1/pii/preview**
- OpenAI-compatible preview endpoint
- Charges a fixed $0.05 (50,000 microusd) on success

### 5. API Key Management Endpoints

All key management endpoints require **wallet authentication** (signature verification), similar to `/user-hash`, but with an important hardening difference:

- `/user-hash` exists today for compatibility and does not enforce message freshness.
- **`/api/v1/keys*` MUST enforce anti-replay**: the signed message must include a nonce + timestamp and must be recent (e.g., < 5 minutes old). Nonces must be single-use (in-memory LRU is acceptable initially).

**POST /api/v1/keys**
- Create new API key
- Requires: Wallet signature authentication
- Body (minimum): `{ "walletAddress": string, "message": string, "signature": string, "name": string }`
- Body (optional limits): `{ "rate_limit_rpm": number, "rate_limit_tpm": number, "daily_spend_limit_usd": number }`
- Returns: `{ "api_key": string, "key_id": string, "created_at": number }`
- **Important**: API key is only shown once during creation

**GET /api/v1/keys**
- List user's API keys
- Requires: Wallet signature authentication
- Returns: `{ "keys": [ApiKey] }` (without actual key values)

**DELETE /api/v1/keys/{key_id}**
- Revoke API key
- Requires: Wallet signature authentication
- Returns: `{ "success": true }`

**GET /api/v1/keys/{key_id}/usage**
- Get usage statistics
- Requires: Wallet signature authentication
- Query params: `start_time` (optional), `end_time` (optional)
- Returns: `{ "usage": [ApiKeyUsage], "total_cost": number, "total_requests": number }`

### 6. Usage Tracking & Billing

**Integration Points:**
- Track usage in `stream_ai_response` when called via API key
- Store usage records in Pinata using `update_api_key_usage`
- Calculate costs using existing `calculate_price_for_text` from `ai_functions.py`
- Aggregate usage for billing reports

**Usage Tracking:**
- Log each API request with: timestamp, model, input/output tokens, cost
- Store in Pinata with time-based partitioning for efficient queries
- Support querying by date range for billing

### 7. Error Handling

**Standardized Error Responses** (OpenAI-compatible):

```json
{
  "error": {
    "message": "Error description",
    "type": "error_type",
    "code": "error_code"
  }
}
```

**Error Codes:**
- `401 Unauthorized` - Invalid/missing API key
- `429 Too Many Requests` - Rate limit exceeded (includes `Retry-After` header)
- `400 Bad Request` - Invalid parameters
- `500 Internal Server Error` - Server errors

---

## Frontend Integration Guide

### Prerequisites

The frontend must use wallet signature authentication for all API key management endpoints (`/api/v1/keys*`).

Important: while `/user-hash` exists today and accepts arbitrary messages, **key management must use a strict message format** (nonce + timestamp) so signatures cannot be replayed.

### Required wallet-auth message format (anti-replay)

For `/api/v1/keys*`, the client MUST sign a message that includes:

- `action`: what operation is being authorized (create/list/revoke/usage)
- `nonce`: a unique random value (UUID recommended)
- `ts`: an ISO timestamp
- (optional but recommended) `keyId`: when operating on a specific key

**Recommended message template (string):**

```
Pryv API key mgmt | action=<action> | keyId=<keyId_or_empty> | nonce=<uuid> | ts=<iso8601>
```

**Server-side rules (to implement):**

- Verify signature using the full message string (`verify_signature(message, signature, walletAddress)`).
- Parse `nonce` and `ts` from the message and enforce:
  - `ts` must be recent (e.g. within 5 minutes of server time)
  - `nonce` must be single-use (store recently seen nonces in an in-memory LRU cache for ~10 minutes)
- Return `401`/`403` if verification fails, and `400` if required fields are missing.

**Examples (messages to sign):**

- Create key: `Pryv API key mgmt | action=create | keyId= | nonce=8b0d8e6d-... | ts=2025-12-12T10:05:00Z`
- List keys: `Pryv API key mgmt | action=list | keyId= | nonce=1e2c3a4b-... | ts=2025-12-12T10:05:30Z`
- Revoke key: `Pryv API key mgmt | action=revoke | keyId=key_xyz789 | nonce=9a8b7c6d-... | ts=2025-12-12T10:06:00Z`
- Get usage: `Pryv API key mgmt | action=usage | keyId=key_xyz789 | nonce=0f1e2d3c-... | ts=2025-12-12T10:06:30Z`

### Step 1: Get Hashed User ID

Before managing API keys, the frontend must first obtain the hashed user ID using wallet authentication:

```typescript
async function getUserHash(
  walletAddress: string,
  message: string,
  signature: string
): Promise<string> {
  const response = await fetch(
    `${baseUrl}/user-hash?walletAddress=${walletAddress}&message=${encodeURIComponent(message)}&signature=${signature}`
  );
  
  if (!response.ok) {
    throw new Error('Failed to get user hash');
  }
  
  const data = await response.json();
  return data.user_hash; // Hashed user ID
}
```

### Step 2: Create API Key

To create a new API key, send a POST request with wallet authentication:

```typescript
async function createApiKey(
  walletAddress: string,
  message: string,
  signature: string,
  keyName: string,
  rateLimitRpm: number = 60,
  rateLimitTpm: number = 100000
): Promise<{ apiKey: string; keyId: string }> {
  const response = await fetch(`${baseUrl}/api/v1/keys`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      walletAddress,
      message,
      signature,
      name: keyName,
      rate_limit_rpm: rateLimitRpm,
      rate_limit_tpm: rateLimitTpm,
    }),
  });
  
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || 'Failed to create API key');
  }
  
  const data = await response.json();
  
  // ⚠️ IMPORTANT: Store the apiKey securely - it's only shown once!
  // The server will never return the plain key again
  return {
    apiKey: data.api_key,
    keyId: data.key_id,
  };
}
```

**Example Usage:**
```typescript
// User signs a strict anti-replay message with their wallet
const nonce = crypto.randomUUID();
const ts = new Date().toISOString();
const message = `Pryv API key mgmt | action=create | keyId= | nonce=${nonce} | ts=${ts}`;
const signature = await wallet.signMessage(message);

// Create the API key
const { apiKey, keyId } = await createApiKey(
  walletAddress,
  message,
  signature,
  "My Production Key",
  100,  // 100 requests per minute
  200000  // 200k tokens per minute
);

console.log("API Key:", apiKey); // Store this securely!
console.log("Key ID:", keyId);
```

### Step 3: List API Keys

Retrieve all API keys for the authenticated user:

```typescript
async function listApiKeys(
  walletAddress: string,
  message: string,
  signature: string
): Promise<ApiKey[]> {
  const response = await fetch(
    `${baseUrl}/api/v1/keys?walletAddress=${walletAddress}&message=${encodeURIComponent(message)}&signature=${signature}`
  );
  
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || 'Failed to list API keys');
  }
  
  const data = await response.json();
  return data.keys;
}
```

**Response Format:**
```typescript
interface ApiKey {
  key_id: string;
  name: string;
  created_at: number;
  last_used_at: number | null;
  rate_limit_rpm: number;
  rate_limit_tpm: number;
  is_active: boolean;
  // Note: api_key field is NOT included for security
}
```

### Step 4: View Usage Statistics

Get usage statistics for a specific API key:

```typescript
async function getApiKeyUsage(
  walletAddress: string,
  message: string,
  signature: string,
  keyId: string,
  startTime?: number,
  endTime?: number
): Promise<{
  usage: ApiKeyUsage[];
  total_cost: number;
  total_requests: number;
}> {
  const params = new URLSearchParams({
    walletAddress,
    message,
    signature,
  });
  
  if (startTime) params.append('start_time', startTime.toString());
  if (endTime) params.append('end_time', endTime.toString());
  
  const response = await fetch(
    `${baseUrl}/api/v1/keys/${keyId}/usage?${params.toString()}`
  );
  
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || 'Failed to get usage stats');
  }
  
  return await response.json();
}
```

**Response Format:**
```typescript
interface ApiKeyUsage {
  key_id: string;
  timestamp: number;
  model_id: string;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

interface UsageResponse {
  usage: ApiKeyUsage[];
  total_cost: number;
  total_requests: number;
}
```

**Example Usage:**
```typescript
// Get usage for the last 30 days
const endTime = Date.now();
const startTime = endTime - (30 * 24 * 60 * 60 * 1000);

const message = "Get API key usage";
const signature = await wallet.signMessage(message);

const usage = await getApiKeyUsage(
  walletAddress,
  message,
  signature,
  keyId,
  startTime,
  endTime
);

console.log(`Total requests: ${usage.total_requests}`);
console.log(`Total cost: $${usage.total_cost.toFixed(4)}`);
```

### Step 5: View Rate Limits

Rate limit information is included in the API key object when listing keys. You can also check current rate limit status by making a test request to the API.

**Rate Limit Headers** (included in API responses):
```
X-RateLimit-Limit-RPM: 100
X-RateLimit-Remaining-RPM: 95
X-RateLimit-Reset-RPM: 1633024800

X-RateLimit-Limit-TPM: 200000
X-RateLimit-Remaining-TPM: 150000
X-RateLimit-Reset-TPM: 1633024800
```

### Step 6: Revoke API Key

Delete/revoke an API key:

```typescript
async function revokeApiKey(
  walletAddress: string,
  message: string,
  signature: string,
  keyId: string
): Promise<void> {
  const response = await fetch(`${baseUrl}/api/v1/keys/${keyId}`, {
    method: 'DELETE',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      walletAddress,
      message,
      signature,
    }),
  });
  
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || 'Failed to revoke API key');
  }
}
```

### Step 7: Using API Keys with OpenAI-Compatible Endpoints

Once you have an API key, use it to make requests to the OpenAI-compatible endpoints:

```typescript
async function chatCompletion(
  apiKey: string,
  model: string,
  messages: Array<{ role: string; content: string }>,
  stream: boolean = false
): Promise<any> {
  const response = await fetch(`${baseUrl}/v1/chat/completions`, {
    method: 'POST',
    headers: {
      'Authorization': `Bearer ${apiKey}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      model,
      messages,
      stream,
    }),
  });
  
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error?.message || 'API request failed');
  }
  
  if (stream) {
    // Handle streaming response
    return response.body;
  }
  
  return await response.json();
}
```

**Example Usage:**
```typescript
const apiKey = "pryv_abc123..."; // From Step 2

const response = await chatCompletion(
  apiKey,
  "gpt-5.2",
  [
    { role: "user", content: "Hello, how are you?" }
  ],
  false
);

console.log(response.choices[0].message.content);
```

**Streaming Example:**
```typescript
const apiKey = "pryv_abc123...";

const stream = await chatCompletion(
  apiKey,
  "gpt-5.2",
  [
    { role: "user", content: "Tell me a story" }
  ],
  true
);

const reader = stream.getReader();
const decoder = new TextDecoder();

while (true) {
  const { done, value } = await reader.read();
  if (done) break;
  
  const chunk = decoder.decode(value);
  const lines = chunk.split('\n\n');
  
  for (const line of lines) {
    if (line.startsWith('data: ')) {
      const data = JSON.parse(line.slice(6));
      if (data.choices?.[0]?.delta?.content) {
        process.stdout.write(data.choices[0].delta.content);
      }
    }
  }
}
```

### Quickstart (curl)

Create an API key (requires a wallet-signed message; `SIGNATURE_HEX` comes from the wallet):

```bash
BASE_URL="http://localhost:5000"
WALLET="0x..."
NONCE="$(uuidgen | tr '[:upper:]' '[:lower:]')"
TS="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
MESSAGE="Pryv API key mgmt | action=create | keyId= | nonce=${NONCE} | ts=${TS}"
SIGNATURE_HEX="0x..." # produced by signing MESSAGE with WALLET

curl -sS "${BASE_URL}/api/v1/keys" \
  -H "Content-Type: application/json" \
  -d "$(jq -nc \
    --arg walletAddress "$WALLET" \
    --arg message "$MESSAGE" \
    --arg signature "$SIGNATURE_HEX" \
    --arg name "My Production Key" \
    '{walletAddress:$walletAddress,message:$message,signature:$signature,name:$name,rate_limit_rpm:100,rate_limit_tpm:200000}')" \
  | jq .
```

Call OpenAI-compatible chat completions (non-streaming):

```bash
API_KEY="pryv_..." # returned by POST /api/v1/keys (shown once)

curl -sS "${BASE_URL}/v1/chat/completions" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-5.2",
    "messages": [{"role":"user","content":"Hello!"}],
    "stream": false
  }' | jq .
```

Call OpenAI-compatible chat completions (streaming SSE):

```bash
curl -N "${BASE_URL}/v1/chat/completions" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-5.2",
    "messages": [{"role":"user","content":"Tell me a story in 3 sentences."}],
    "stream": true
  }'
```

### Quickstart (Python)

Non-streaming:

```python
import requests

BASE_URL = "http://localhost:5000"
API_KEY = "pryv_..."

r = requests.post(
    f"{BASE_URL}/v1/chat/completions",
    headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
    json={
        "model": "gpt-5.2",
        "messages": [{"role": "user", "content": "Hello!"}],
        "stream": False,
    },
    timeout=60,
)
r.raise_for_status()
print(r.json()["choices"][0]["message"]["content"])
```

Streaming (basic SSE parsing):

```python
import json
import requests

BASE_URL = "http://localhost:5000"
API_KEY = "pryv_..."

with requests.post(
    f"{BASE_URL}/v1/chat/completions",
    headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
    json={
        "model": "gpt-5.2",
        "messages": [{"role": "user", "content": "Stream a short poem."}],
        "stream": True,
    },
    stream=True,
    timeout=60,
) as r:
    r.raise_for_status()
    for raw in r.iter_lines():
        if not raw:
            continue
        line = raw.decode("utf-8", errors="ignore")
        if not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if data == "[DONE]":
            break
        evt = json.loads(data)
        delta = evt.get("choices", [{}])[0].get("delta", {}).get("content")
        if delta:
            print(delta, end="", flush=True)
print()
```

### Complete Frontend Example

```typescript
// Complete example: Create key, use it, check usage, revoke it

async function completeExample() {
  // 1. Get user hash
  const message = "Access Pryv TEE API"; // backwards compatible endpoint; no nonce/ts requirement today
  const signature = await wallet.signMessage(message);
  const userHash = await getUserHash(walletAddress, message, signature);
  
  // 2. Create API key
  const createKeyNonce = crypto.randomUUID();
  const createKeyTs = new Date().toISOString();
  const createKeyMessage = `Pryv API key mgmt | action=create | keyId= | nonce=${createKeyNonce} | ts=${createKeyTs}`;
  const createKeySignature = await wallet.signMessage(createKeyMessage);
  const { apiKey, keyId } = await createApiKey(
    walletAddress,
    createKeyMessage,
    createKeySignature,
    "My API Key"
  );
  
  // Store API key securely (localStorage, secure storage, etc.)
  localStorage.setItem('pryv_api_key', apiKey);
  
  // 3. Use API key
  const chatResponse = await chatCompletion(
    apiKey,
    "gpt-5.2",
    [{ role: "user", content: "Hello!" }]
  );
  console.log(chatResponse);
  
  // 4. Check usage
  const usageNonce = crypto.randomUUID();
  const usageTs = new Date().toISOString();
  const usageMessage = `Pryv API key mgmt | action=usage | keyId=${keyId} | nonce=${usageNonce} | ts=${usageTs}`;
  const usageSignature = await wallet.signMessage(usageMessage);
  const usage = await getApiKeyUsage(
    walletAddress,
    usageMessage,
    usageSignature,
    keyId
  );
  console.log("Usage:", usage);
  
  // 5. List all keys
  const listNonce = crypto.randomUUID();
  const listTs = new Date().toISOString();
  const listMessage = `Pryv API key mgmt | action=list | keyId= | nonce=${listNonce} | ts=${listTs}`;
  const listSignature = await wallet.signMessage(listMessage);
  const keys = await listApiKeys(
    walletAddress,
    listMessage,
    listSignature
  );
  console.log("All keys:", keys);
  
  // 6. Revoke key (if needed)
  // const revokeMessage = "Revoke key";
  // const revokeSignature = await wallet.signMessage(revokeMessage);
  // await revokeApiKey(walletAddress, revokeMessage, revokeSignature, keyId);
}
```

---

## API Endpoints Reference

### OpenAI-Compatible Endpoints (API Key Authentication)

#### POST /v1/chat/completions
**Authentication:** `Authorization: Bearer <api_key>`

**Compatibility notes (what we will support initially):**

- **Supported**: `model`, `messages`, `stream`
- **Planned (best-effort)**: `max_tokens`, `temperature` (may be ignored depending on provider/model)
- **Not supported initially**: tool-calls/function-calls schema parity with OpenAI; any unsupported fields will be ignored (not error) unless unsafe.

**Request:**
```json
{
  "model": "gpt-5.2",
  "messages": [
    { "role": "user", "content": "Hello!" }
  ],
  "stream": false,
  "temperature": 0.7,
  "max_tokens": 1000
}
```

**Response:**
```json
{
  "id": "chatcmpl-123",
  "object": "chat.completion",
  "created": 1677652288,
  "model": "gpt-5.2",
  "choices": [{
    "index": 0,
    "message": {
      "role": "assistant",
      "content": "Hello! How can I help you?"
    },
    "finish_reason": "stop"
  }],
  "usage": {
    "prompt_tokens": 9,
    "completion_tokens": 12,
    "total_tokens": 21
  }
}
```

**Streaming response format (`stream=true`)**:

- Response is **SSE** (`Content-Type: text/event-stream`).
- Each chunk is a line like `data: {...}\n\n`.
- The server ends the stream with `data: [DONE]\n\n`.

Example (conceptual):

```
data: {"choices":[{"delta":{"content":"Hello"}}]}

data: {"choices":[{"delta":{"content":" world"}}]}

data: [DONE]

```

**Tools / web search (extensions)**:

This repo uses a simple cross-provider tool abstraction.

- Request can include either:
  - `tools: ["web_search"]` (string shorthand), or
  - `tools: [{"type":"web_search"}]` (object form)
- For Grok/xAI you may optionally request `x_search` too:
  - `tools: [{"type":"web_search"},{"type":"x_search"}]`
- For Gemini URL context, also pass `urls: ["https://...", ...]` (the server maps this to Gemini’s `urlContext` tool).

Example:

```json
{
  "model": "grok-4-1-fast-reasoning",
  "messages": [{"role":"user","content":"What happened in the news today?"}],
  "tools": ["web_search"],
  "stream": true
}
```

**PII redaction controls (extensions)**:

By default, the server redacts PII in:
- **text** (Presidio)
- **images** (OCR + Presidio, then black rectangles)
- **PDFs** (redaction pipeline; plus provider-specific conversions as needed)

You can control redaction using:

- `skip_pii_redaction`: either
  - boolean: `true` (skip all), or
  - object: `{ "text": boolean, "image": boolean, "pdf": boolean }`
- `pii_entities`: list of entity type strings (upper-case), to override the default set.

**Default entity list (used across text/image/PDF redaction unless overridden):**

- `EMAIL_ADDRESS`
- `PHONE_NUMBER`
- `CREDIT_CARD`
- `CREDIT_CARD_LAST4`
- `US_SSN`
- `US_EIN`
- `US_BANK_NUMBER`
- `US_DRIVER_LICENSE`
- `US_ITIN`
- `US_PASSPORT`
- `UK_NHS`
- `UK_NINO`
- `IBAN_CODE`
- `IP_ADDRESS`
- `CRYPTO`
- `DATE_TIME`
- `DATE`
- `URL`
- `PERSON`
- `LOCATION`
- `NRP`
- `MEDICAL_LICENSE`
- `ADDRESS`
- `RECEIPT_NUMBER`

Example:

```json
{
  "model": "gpt-5.2",
  "messages": [{"role":"user","content":"My email is me@example.com"}],
  "pii_entities": ["EMAIL_ADDRESS"],
  "skip_pii_redaction": {"image": false, "pdf": false, "text": false},
  "stream": false
}
```

**How to pass images**:

Use OpenAI-style multimodal message parts: set `content` to an array with `text` + `image_url`.

The `image_url.url` can be:
- a `data:` URL (`data:image/png;base64,...`) (recommended), or
- an `https://` URL (the server will fetch it and convert to data URL before sending upstream; it will also apply image redaction unless disabled).

Example:

```json
{
  "model": "claude-sonnet-4-6",
  "messages": [
    {
      "role": "user",
      "content": [
        {"type":"text","text":"What email address is in this image?"},
        {"type":"image_url","image_url":{"url":"data:image/png;base64,AAAA...","detail":"auto"}}
      ]
    }
  ],
  "stream": false
}
```

**How to pass PDFs**:

OpenAI’s classic `chat/completions` schema has no standard PDF field, so we support a **server extension**:

- `pdfs`: array of objects `{ "base64": "<pdf_base64>", "file_name": "optional.pdf" }`

Notes:
- PDFs will be redacted unless `skip_pii_redaction.pdf` is true.
- Provider handling:
  - OpenAI: server converts PDFs to `input_file` parts for the Responses API
  - Anthropic: server maps PDFs to `document` blocks
  - Gemini: server maps PDFs to `inline_data` (`application/pdf`)
  - xAI: server converts PDFs to JPEG page images (xAI doesn’t accept native PDFs)

Example:

```json
{
  "model": "gpt-5.2",
  "messages": [{"role":"user","content":"Summarize the attached document."}],
  "pdfs": [{"base64":"JVBERi0xLjcKJc...","file_name":"document.pdf"}],
  "stream": false
}
```

#### GET /v1/models
**Authentication:** `Authorization: Bearer <api_key>`

**Response:**
```json
{
  "object": "list",
  "data": [
    {
      "id": "gpt-5.2",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "gpt-5.2",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "grok-4-1-fast-reasoning",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "claude-sonnet-4-6",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "claude-opus-4-6",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "claude-opus-4-6",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "gemini-3.1-pro-preview",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "gemini-3.1-pro-preview",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    }
  ]
}
```

### API Key Management Endpoints (Wallet Authentication)

#### POST /api/v1/keys
**Authentication:** Wallet signature (in request body)

**Request:**
```json
{
  "walletAddress": "0x...",
  "message": "Pryv API key mgmt | action=create | keyId= | nonce=<uuid> | ts=<iso8601>",
  "signature": "0x...",
  "name": "My API Key",
  "rate_limit_rpm": 100,
  "rate_limit_tpm": 200000
}
```

**Response:**
```json
{
  "api_key": "pryv_abc123...",
  "key_id": "key_xyz789",
  "created_at": 1677652288000
}
```

#### GET /api/v1/keys
**Authentication:** Wallet signature (query parameters)

**Request:**
```
GET /api/v1/keys?walletAddress=0x...&message=Pryv%20API%20key%20mgmt%20%7C%20action%3Dlist%20%7C%20keyId%3D%20%7C%20nonce%3D%3Cuuid%3E%20%7C%20ts%3D%3Ciso8601%3E&signature=0x...
```

**Response:**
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

#### DELETE /api/v1/keys/{key_id}
**Authentication:** Wallet signature (in request body)

**Request:**
```json
{
  "walletAddress": "0x...",
  "message": "Pryv API key mgmt | action=revoke | keyId=key_xyz789 | nonce=<uuid> | ts=<iso8601>",
  "signature": "0x..."
}
```

**Response:**
```json
{
  "success": true
}
```

#### GET /api/v1/keys/{key_id}/usage
**Authentication:** Wallet signature (query parameters)

**Request:**
```
GET /api/v1/keys/{key_id}/usage?walletAddress=0x...&message=Pryv%20API%20key%20mgmt%20%7C%20action%3Dusage%20%7C%20keyId%3Dkey_xyz789%20%7C%20nonce%3D%3Cuuid%3E%20%7C%20ts%3D%3Ciso8601%3E&signature=0x...&start_time=1677652288000&end_time=1677738688000
```

**Response:**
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

---

## Security Considerations

1. **API Key Storage**: Never store plain API keys, only hashes
2. **Key Display**: Show plain key only once during creation
3. **Key Rotation**: Support key revocation and regeneration
4. **Rate Limiting**: Prevent abuse and control costs
5. **CORS**: Restrict API endpoints appropriately
6. **Input Validation**: Validate all inputs to prevent injection attacks
7. **HTTPS Only**: All API endpoints must use HTTPS
8. **Key Format**: Use prefix `pryv_` to identify keys
9. **Key Length**: Minimum 64 characters for security

---

## Testing Strategy

1. **Unit Tests:**
   - API key generation and hashing
   - Rate limiter logic
   - Authentication middleware

2. **Integration Tests:**
   - End-to-end API key creation flow
   - OpenAI-compatible endpoint requests
   - Rate limiting enforcement
   - Usage tracking

3. **Security Tests:**
   - Invalid API key rejection
   - Revoked key rejection
   - Rate limit enforcement
   - Wallet signature validation

---

## Implementation Files

### New Files:
- `api_auth.py` - Authentication middleware
- `rate_limiter.py` - Rate limiting logic
- `api_key_functions.py` - API key generation and hashing utilities

### Modified Files:
- `app.py` - Add new API endpoints and integrate middleware
- `data_structures.py` - Add API key data structures
- `pinata.py` - Add API key storage functions
- `ai_functions.py` - Add usage tracking hooks (or pass through context)

---

## Next Steps

1. Implement data structures and storage functions
2. Build authentication middleware
3. Implement rate limiting
4. Create OpenAI-compatible endpoints
5. Add API key management endpoints
6. Integrate usage tracking
7. Write comprehensive tests
8. Create API documentation
9. Deploy and monitor

---

## Deep-Dive Addendum (Implementation-Grade Detail)

### 0) Goals & Constraints
- OpenAI-compatible surface (`/v1/chat/completions`, `/v1/models`, `/v1/models/{id}`) using API keys.
- Separate key-management surface using wallet signature auth.
- Strong abuse controls: RPM + TPM + daily spend caps per key + global kill-switch.
- Accurate usage metering for billing/export; single source for model pricing/mapping.

### 1) Data & Storage
- **Key schema** (`data_structures.py`)
  - `key_id` (UUID v4)
  - `key_index_hash` (deterministic lookup hash, e.g. `sha256(pepper + api_key)`)
  - `key_bcrypt_hash` (optional bcrypt verify hash; **NOT** used for lookup)
  - `user_id` (hashed wallet)
  - `name`, `created_at`, `last_used_at`
  - `rate_limit_rpm`, `rate_limit_tpm`, `daily_spend_limit_usd`
  - `is_active`, `metadata` (json), `last_error_at`
- **Usage event schema**
  - `key_id`, `timestamp_ms`, `model_id`, `input_tokens`, `output_tokens`, `cost_usd`, `request_id`, `status` (`ok`|`rate_limited`|`error`), `latency_ms`, `ip_hash` (optional, salted SHA256 of IP).
- **Pinata/IPFS layout** (`pinata.py`)
  - Keys per user: file `api-keys.json` in group `PNT_API_KEYS_GROUP`; list of keys (no plain keys).
  - Usage per key per day: `usage/{key_id}/{yyyy-mm-dd}.json` in `PNT_API_KEY_USAGE_GROUP`; append/replace daily.
  - Caching: LRU with TTL 5–10 min for keys; invalidate on writes.
- **Env for groups**: `PNT_API_KEYS_GROUP_ID`, `PNT_API_KEY_USAGE_GROUP_ID`; fail loud (503) if missing.

### 2) Key Generation & Security
- **Key format**: `pryv_` + 56–64 chars URL-safe base64/hex (>= 64 chars total).
- **Hashing/lookup (correct approach)**:
  - `key_index_hash = sha256(API_KEY_INDEX_PEPPER + api_key)` for **lookup**
  - `key_bcrypt_hash = bcrypt(api_key)` (optional) for **verification**
  - Rounds in `API_KEY_BCRYPT_ROUNDS` (default 12) apply only to bcrypt verification, not lookup.
- **Display**: Plain key only on creation; never log; mask in logs (`pryv_****last6`).
- **Rotation**: Revoke old, issue new; usage history stays with old `key_id`.
- **Revocation**: `is_active = false`; middleware returns 401 `invalid_api_key`.

### 3) Auth Flows
- **Wallet-auth (key mgmt endpoints)**:
  - Require `walletAddress`, `message`, `signature`.
  - Message must include `nonce` + `ts` (ISO) and be <5m old. Keep nonce cache (LRU, 10m) to prevent replay.
  - Validate via `verify_signature`.
- **API-key endpoints**:
  - `Authorization: Bearer <api_key>`.
  - Middleware: parse; reject malformed; compute `key_index_hash`; lookup key record; (optional) verify bcrypt; check `is_active`; attach `request.api_key_ctx = { key_id, user_id, rate_limit_rpm, rate_limit_tpm, daily_spend_limit_usd }`.

### 4) Rate Limiting & Quotas
- Per key: RPM, TPM, Daily spend cap (USD). Defaults via `API_KEY_DEFAULT_RPM`, `API_KEY_DEFAULT_TPM`, `API_KEY_DAILY_SPEND_CAP_USD`.
- Sliding window in-memory (Redis-ready). Pre-check RPM; pre-estimate TPM; reconcile after actual tokens.
- Over-limit → 429 with `Retry-After`; include headers:
  - `X-RateLimit-Limit-RPM`, `X-RateLimit-Remaining-RPM`, `X-RateLimit-Reset-RPM`
  - `X-RateLimit-Limit-TPM`, `X-RateLimit-Remaining-TPM`, `X-RateLimit-Reset-TPM`
- Daily spend: track per key per UTC day; if exceeded → 429 (`daily_spend_exceeded`).
- Safety valves: `API_KEY_GLOBAL_DISABLE=true`; per-model disable list.

### 5) Usage Metering
- After `stream_ai_response` (or on error), record: request_id, key_id, model_id, input_tokens, output_tokens, cost_usd, status, latency_ms, timestamp_ms.
- Cost: use `calculate_price_for_text` and per-model pricing in `models.py`.
- Buffer in memory; flush every N events or 5s to daily usage file. Retry on failure; drop with alert if buffer overflows.
- `/usage` aggregates from daily files; cache aggregates per day per key.

### 6) Endpoint Behaviors (key points)
- **POST /v1/chat/completions**: validate model, roles, size; enforce `max_tokens` per model; support SSE streaming (`data: {...}\n\n`, `[DONE]`). Apply limits pre/post tokens.
- **GET /v1/models**: return only active models (`owned_by: "pryv"`).
- **GET /v1/models/{id}**: 404 on unknown/inactive.
- **Key mgmt**:
  - `POST /api/v1/keys`: create; optional custom limits within allowed ranges; returns `api_key` once + `key_id`.
  - `GET /api/v1/keys`: list masked keys with limits and `last_used_at`.
  - `DELETE /api/v1/keys/{key_id}`: idempotent deactivate.
  - `GET /api/v1/keys/{key_id}/usage`: supports `start_time`, `end_time`, `page`, `page_size`; returns aggregates (`total_cost`, `total_requests`, `total_tokens`).

### 7) Validation & Error Codes
- 401: `missing_api_key`, `invalid_api_key`, `inactive_api_key`
- 429: `rate_limit_exceeded_rpm`, `rate_limit_exceeded_tpm`, `daily_spend_exceeded`
- 400: `invalid_model`, `invalid_params` (with `details`)
- 500: `internal_error`
- Always include `request_id` header; log with it.

### 8) Security Hardening
- HTTPS only; HSTS at edge.
- CORS: restrict for key mgmt; default deny for API-key endpoints unless explicitly allowed (server-to-server).
- Logging: never log plain keys; mask.
- Replay protection for wallet signatures (nonce + expiry).
- Brute-force guard: throttle repeated invalid bearer attempts per IP (short temp ban).
- Input limits: keep body limit; add JSON depth/array length checks for chat/completions.
- Observability: structured logs with `request_id`, `key_id`, `model_id`, latency, tokens, cost, rate-limit decisions.

### 9) Frontend Integration (richer guidance)
- **Wallet auth message**: `Pryv API auth | nonce=<uuid> | ts=<iso>`; expires in 5m.
- **Flow**: connect wallet → sign → `/user-hash` → store `hashedUserId`.
- **Create key**: send signed wallet payload; store `api_key` securely (avoid localStorage if possible; prefer secure storage/server-side issuance).
- **List keys**: show limits, `last_used_at`, active state; offer rotate (create new + revoke old).
- **Usage view**: paginate; show cost/tokens; show estimated remaining daily cap (server can return cap and spent).
- **Rate limit UX**: read headers; back off on 429 using `Retry-After`.
- **Streaming handling**: parse SSE lines; stop on `[DONE]`.
- **Security hygiene**: never log keys; rotate on leak; scope limits tightly for client-side keys.

### 10) Config & Ops
- Env: `API_KEY_INDEX_PEPPER`, `API_KEY_BCRYPT_ROUNDS`, `API_KEY_DEFAULT_RPM`, `API_KEY_DEFAULT_TPM`, `API_KEY_DAILY_SPEND_CAP_USD`, `API_KEY_GLOBAL_DISABLE`, `PNT_API_KEYS_GROUP_ID`, `PNT_API_KEY_USAGE_GROUP_ID`.
- Kill switches: global disable; per-model disable list.
- Metrics: requests/tokens/cost per model/provider/key; rate-limit hits; error rates; flush failures.
- Alerts: high 401/429, spend overages, usage flush failures.
- Startup checks: verify Pinata group IDs; fail loud if missing.

### 11) Testing (expanded)
- Unit: key gen/hash/verify; rate limiter windows; signature freshness/replay; request validation; masking.
- Integration: key lifecycle; RPM/TPM exceed; daily spend cap; streaming happy path; model validation; usage aggregation.
- Load: soak RPM/TPM; ensure no unbounded memory.
- Security: replay old signatures; brute-force invalid keys; log scrubbing.

### 12) Implementation Order
1) Schemas + storage helpers (`data_structures.py`, `pinata.py`, group envs).
2) Key crypto utils (`api_key_functions.py`).
3) Auth middleware (`api_auth.py`) with signature freshness.
4) Rate limiter (`rate_limiter.py`) + headers.
5) OpenAI-compatible routes (non-stream + stream).
6) Key mgmt routes (create/list/delete/usage).
7) Usage metering + buffering + flush.
8) Error catalog + consistent responses.
9) Docs/examples.
10) Tests (unit → integration → load/security).
