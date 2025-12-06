# API Key Authentication System - Implementation Plan

## Overview

This document outlines the implementation plan for building an OpenAI-compatible API with API key authentication, rate limiting, and usage tracking. This will allow external developers to access state-of-the-art AI models through the Pryv TEE server using API keys, similar to OpenAI's API.

---

## Table of Contents

1. [Architecture Overview](#architecture-overview)
2. [Backend Implementation](#backend-implementation)
3. [Frontend Integration Guide](#frontend-integration-guide)
4. [API Endpoints Reference](#api-endpoints-reference)
5. [Security Considerations](#security-considerations)
6. [Testing Strategy](#testing-strategy)

---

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
    key_hash: str  # Hashed version of the actual key
    user_id: str  # Hashed user ID from wallet
    name: str  # User-friendly name for the key
    created_at: int  # Timestamp in milliseconds
    last_used_at: int | None  # Timestamp of last usage
    rate_limit_rpm: int  # Requests per minute
    rate_limit_tpm: int  # Tokens per minute
    is_active: bool  # Whether key is active/revoked
    usage_stats: dict  # Aggregated usage statistics

class ApiKeyUsage(TypedDict):
    key_id: str
    timestamp: int  # Timestamp in milliseconds
    model_id: ModelId
    input_tokens: int
    output_tokens: int
    cost_usd: float
```

#### Storage Functions (`pinata.py`)

- `save_api_key(api_key: ApiKey, user_id: str)` - Store API key in Pinata (hash the actual key, store metadata)
- `get_api_key_by_hash(key_hash: str) -> tuple[ApiKey, str | None]` - Retrieve API key by hashed value
- `get_api_keys_by_user(user_id: str) -> list[ApiKey]` - List all API keys for a user
- `delete_api_key(key_id: str, user_id: str)` - Revoke an API key
- `update_api_key_usage(key_id: str, usage: ApiKeyUsage)` - Track usage for billing
- `get_api_key_usage_stats(key_id: str, start_time: int, end_time: int) -> list[ApiKeyUsage]` - Retrieve usage statistics

#### Key Generation (`api_key_functions.py` - new file)

- `generate_api_key() -> tuple[str, str]` - Generate secure API key (returns plain key and hash)
  - Format: `pryv_<random_64_char_hex_string>`
  - Returns: `(plain_key, key_hash)`
- `hash_api_key(key: str) -> str` - Hash API key for storage (use bcrypt or similar)
- `verify_api_key(key: str, key_hash: str) -> bool` - Verify API key against stored hash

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

#### New File (`rate_limiter.py`)

```python
class RateLimiter:
    """In-memory rate limiter (can be upgraded to Redis later)."""
    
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
- Use sliding window algorithm
- Return `429 Too Many Requests` with `Retry-After` header when exceeded

### 4. OpenAI-Compatible Endpoints

#### New Routes (`app.py`)

**POST /v1/chat/completions**
- OpenAI-compatible chat endpoint
- Accepts: `model`, `messages`, `stream`, `temperature`, `max_tokens`, etc.
- Maps internal model IDs to OpenAI format
- Supports streaming responses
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

### 5. API Key Management Endpoints

All key management endpoints require wallet authentication (same as `/user-hash`).

**POST /api/v1/keys**
- Create new API key
- Requires: Wallet signature authentication
- Body: `{ "name": string, "rate_limit_rpm": number, "rate_limit_tpm": number }`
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

The frontend must use wallet signature authentication for all API key management endpoints. This follows the same pattern as existing endpoints like `/user-hash`.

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
// User signs a message with their wallet
const message = "Create API key for Pryv TEE";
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
  "gpt-5",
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
  "gpt-5",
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

### Complete Frontend Example

```typescript
// Complete example: Create key, use it, check usage, revoke it

async function completeExample() {
  // 1. Get user hash
  const message = "Access Pryv TEE API";
  const signature = await wallet.signMessage(message);
  const userHash = await getUserHash(walletAddress, message, signature);
  
  // 2. Create API key
  const createKeyMessage = "Create API key";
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
    "gpt-5",
    [{ role: "user", content: "Hello!" }]
  );
  console.log(chatResponse);
  
  // 4. Check usage
  const usageMessage = "Check usage";
  const usageSignature = await wallet.signMessage(usageMessage);
  const usage = await getApiKeyUsage(
    walletAddress,
    usageMessage,
    usageSignature,
    keyId
  );
  console.log("Usage:", usage);
  
  // 5. List all keys
  const listMessage = "List keys";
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

**Request:**
```json
{
  "model": "gpt-5",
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
  "model": "gpt-5",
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

#### GET /v1/models
**Authentication:** `Authorization: Bearer <api_key>`

**Response:**
```json
{
  "object": "list",
  "data": [
    {
      "id": "gpt-5",
      "object": "model",
      "created": 1677610602,
      "owned_by": "pryv"
    },
    {
      "id": "grok-4",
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
  "message": "Create API key",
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
GET /api/v1/keys?walletAddress=0x...&message=List%20keys&signature=0x...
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
  "message": "Revoke key",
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
GET /api/v1/keys/{key_id}/usage?walletAddress=0x...&message=Get%20usage&signature=0x...&start_time=1677652288000&end_time=1677738688000
```

**Response:**
```json
{
  "usage": [
    {
      "key_id": "key_xyz789",
      "timestamp": 1677652288000,
      "model_id": "gpt-5",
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

