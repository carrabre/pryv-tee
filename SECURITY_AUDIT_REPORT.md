# Security & Privacy Audit Report
## Pryv TEE Backend - Maximum-Rigor Assessment

**Date:** January 25, 2026  
**Auditor:** AI Security Review  
**Scope:** Full codebase security and privacy assessment  
**Threat Model:** Nation-state adversaries, insider threats, supply-chain attacks, sophisticated exploitation

---

## Executive Summary

**Overall Security Posture:** **MEDIUM-HIGH** (with critical issues requiring immediate attention)

### Key Findings
- **Strong privacy-by-design** with comprehensive PII redaction (text, image, PDF)
- **Wallet-based authentication** with cryptographic signature verification
- **Network hardening** implemented for upstream AI provider calls
- **Critical authorization gaps** - missing object-level access controls on several endpoints
- **SSRF vulnerability** in image URL fetching without proper validation
- **Secrets management** needs improvement (some env vars logged, hardcoded salt)
- **Command injection risks** in subprocess calls (mitigated but review needed)
- **Rate limiting** present but in-memory only (not distributed)
- **Container security** needs hardening (runs as root, no read-only filesystem)

### Top 10 Critical Issues

1. **SEC-001**: Missing authorization checks on `/chat`, `/chat-history`, `/user` endpoints (IDOR)
2. **SEC-002**: SSRF vulnerability in `fetch_image_to_base64()` - no URL validation/allowlist
3. **SEC-003**: Hardcoded salt in `salt_wallet_address()` - should be env-configurable
4. **SEC-004**: Secrets potentially logged in debug mode (API keys, webhook secrets)
5. **SEC-005**: Docker container runs as root user (security best practice violation)
6. **SEC-006**: In-memory rate limiting not suitable for multi-instance deployments
7. **SEC-007**: Missing input validation on some query parameters (timing attacks possible)
8. **SEC-008**: PII approval HMAC secret defaults to random if not set (inconsistent across restarts)
9. **SEC-009**: Subprocess calls to ffmpeg/ffprobe/tesseract - command injection risk (mitigated but review)
10. **SEC-010**: Missing CSRF protection on state-changing operations (though API-focused)

---

## 1. Repository Intake

### Technology Stack
- **Language:** Python 3.11
- **Framework:** Flask 3.1.1, Gunicorn 23.0.0
- **Storage:** Pinata/IPFS (JSON documents)
- **Authentication:** Wallet signature verification (EIP-191), API keys (bcrypt)
- **Crypto:** Web3.py, bcrypt, SHA-256, HMAC-SHA256
- **AI Providers:** OpenAI, Anthropic, xAI, Google Gemini
- **Billing:** Stripe, Apple IAP
- **Blockchain:** Optional ERC-1155/ERC-20 minting (Web3)
- **PII Detection:** Microsoft Presidio (spaCy, Tesseract OCR)

### Entry Points
- **Main Application:** `app.py` → `create_app()` → Flask routes
- **WSGI:** `wsgi.py` → Gunicorn entrypoint
- **Local Dev:** `run_local.py` → Flask debug server
- **HTTP API:** 50+ endpoints (chat, billing, admin, public API)

### External Interfaces
- **HTTP REST API:** `/prompt`, `/chat/*`, `/stripe/*`, `/apple-iap/*`, `/v1/*`, `/api/v1/*`
- **Webhooks:** Stripe webhooks, Apple IAP notifications
- **Upstream APIs:** OpenAI, Anthropic, xAI, Google (via hardened HTTP clients)
- **Storage:** Pinata/IPFS API
- **Blockchain:** Ethereum RPC (optional)

### Data Stores
- **Primary:** Pinata/IPFS (JSON files: chats, users, subscriptions, API keys, billing)
- **In-Memory:** Rate limiter state, chat overlay cache, PII drafts, nonce tracking
- **External:** Stripe (subscription metadata), Apple (IAP entitlements)

### Authentication/Authorization Models
1. **Wallet-based:** EIP-191 signature verification → salted user hash
2. **API Key:** Bearer token → bcrypt verification → user_id lookup
3. **Webhook:** HMAC signature verification (Stripe, Apple)

### Crypto Usage
- **TLS:** Enforced on all external HTTP calls (`verify=True`)
- **At-rest:** Not encrypted (IPFS is public by design; sensitive data is hashed)
- **Key Management:** Environment variables (no KMS/HSM)
- **Password Hashing:** bcrypt (12 rounds default, configurable)
- **API Key Storage:** bcrypt hash + SHA-256 index hash (peppered)

### Logging/Telemetry
- **Debug Logs:** Conditional (`DEBUG_LOGS_ENABLED`, `DISABLE_DEBUG_LOGS`)
- **Error Logs:** Persisted to Pinata (`error-log.json`)
- **Structured Logging:** `dbg()` function with JSON payloads
- **Analytics:** None (privacy-focused)

### Deployment
- **Container:** Docker (python:3.11-slim-bullseye)
- **Orchestration:** docker-compose.yml (Caddy reverse proxy + Flask app)
- **Network:** `network_mode: host` (security concern)
- **CI/CD:** Not visible in repo (assumed external)

---

## 2. Threat Model

### Assets to Protect
1. **User Content:** Chat messages, PII (before redaction), conversation history
2. **User Identities:** Wallet addresses (hashed), user IDs, subscription status
3. **API Keys:** Plain keys (only shown once), bcrypt hashes, usage metadata
4. **Billing Data:** Stripe customer IDs, subscription IDs, Apple transaction IDs
5. **Secrets:** AI provider API keys, Pinata JWT, Stripe keys, blockchain private keys
6. **Metadata:** Request timestamps, IP addresses (transient), rate limit state

### Adversaries
1. **Nation-State:** Advanced persistent threats, supply-chain compromise
2. **Cybercriminals:** API key theft, subscription fraud, data exfiltration
3. **Malicious Insiders:** Developer with repo access, compromised CI/CD
4. **Supply-Chain:** Compromised dependencies, typosquatting attacks
5. **End Users:** Account enumeration, IDOR exploitation, rate limit bypass

### Attack Surfaces
1. **HTTP API Endpoints:** 50+ routes with varying auth requirements
2. **Webhook Endpoints:** Stripe, Apple (HMAC verification)
3. **Image URL Fetching:** SSRF vector if not properly validated
4. **Subprocess Execution:** ffmpeg, ffprobe, tesseract (command injection)
5. **JSON Deserialization:** Multiple `json.loads()` calls
6. **Dependencies:** 23 Python packages (supply-chain risk)
7. **Container Runtime:** Docker image, docker-compose config
8. **Environment Variables:** Secrets in `.env` files

### Security Goals
- **Confidentiality:** ✅ Strong (PII redaction, wallet hashing, network hardening)
- **Integrity:** ⚠️ Moderate (missing authorization checks, no request signing)
- **Availability:** ⚠️ Moderate (in-memory rate limiting, no DDoS protection)
- **Non-repudiation:** ❌ Not required (wallet signatures provide some)
- **Forward Secrecy:** ❌ Not applicable (no E2E encryption)
- **Post-Compromise Security:** ⚠️ Limited (secrets rotation not automated)

### Top 10 Abuse Cases
1. **IDOR on `/chat`:** Access other users' conversations by guessing chat_id
2. **SSRF via Image URLs:** Fetch internal services (metadata endpoints, localhost)
3. **API Key Theft:** Steal keys from logs/debug output, use for unauthorized access
4. **Rate Limit Bypass:** Multiple instances don't share rate limit state
5. **Subscription Fraud:** Manipulate webhook events to gain premium access
6. **Command Injection:** Malicious video file triggers ffmpeg command injection
7. **Account Enumeration:** Timing differences in user lookup reveal existence
8. **PII Leakage:** Redaction failures expose sensitive data to AI providers
9. **Secrets Exfiltration:** Environment variables leaked in crash dumps/logs
10. **Supply-Chain Attack:** Compromised dependency (e.g., presidio, web3) backdoors system

---

## 3. Detailed Findings

### A) Authentication & Session Security

#### SEC-AUTH-001: Wallet Signature Verification - Strong Implementation
**Severity:** ✅ **Secure**  
**Location:** `crypto_functions.py:verify_signature()`, `wallet_auth.py:verify_wallet_auth_message()`

**Analysis:**
- Uses EIP-191 standard for message encoding
- Proper signature recovery via `w3.eth.account.recover_message()`
- Nonce-based replay protection (10-minute TTL, 10k max entries)
- Timestamp validation (5-minute max age)
- Action/keyId binding prevents token reuse

**Recommendation:** ✅ No changes needed. Consider increasing nonce TTL for slow clients.

---

#### SEC-AUTH-002: API Key Authentication - Well Implemented
**Severity:** ✅ **Secure**  
**Location:** `api_auth.py:require_api_key()`, `api_key_functions.py`

**Analysis:**
- Bearer token extraction with proper validation
- Index hash lookup (peppered SHA-256) for fast rejection
- bcrypt verification for defense-in-depth
- Active status check before use
- Rate limit context attached to request

**Recommendation:** ✅ Secure. Consider adding key rotation policy documentation.

---

#### SEC-AUTH-003: Missing Session Management
**Severity:** ⚠️ **Low** (API-focused, not web session-based)  
**Location:** N/A

**Analysis:**
- No traditional session management (stateless API design)
- Wallet signatures provide stateless auth
- API keys are long-lived (no expiration)

**Recommendation:** Consider adding API key expiration and refresh tokens for high-security use cases.

---

### B) Authorization (CRITICAL CATEGORY)

#### SEC-AUTHZ-001: Missing Authorization on `/chat` Endpoint
**Severity:** 🔴 **CRITICAL**  
**Location:** `app.py:3508` (`@app.get("/chat")`)

**Exploit Scenario:**
1. Attacker obtains any valid `user_id` (e.g., from public API response)
2. Attacker guesses or enumerates `chat_id` values
3. Attacker calls `GET /chat?userId=<victim_id>&chatId=<guessed_id>`
4. Server returns chat data without verifying caller owns the chat

**Impact:** Complete conversation history exposure, PII leakage, privacy violation

**Code Reference:**
```python
@app.get("/chat")
def get_chat():
    user_id = request.args.get("userId")
    chat_id = request.args.get("chatId")
    # NO AUTHORIZATION CHECK - directly fetches chat
    (chat, _) = get_chat(user_id, chat_id)
    return {"chat": chat}, 200
```

**Recommended Fix:**
```python
@app.get("/chat")
@require_wallet_auth  # or @require_api_key
def get_chat():
    user_id = request.args.get("userId")
    chat_id = request.args.get("chatId")
    
    # Verify caller owns this user_id
    caller_user_id = get_caller_user_id()  # from wallet sig or API key
    if caller_user_id != user_id:
        return {"error": "Unauthorized"}, 403
    
    (chat, _) = get_chat(user_id, chat_id)
    return {"chat": chat}, 200
```

**Verification:** Add integration test that verifies 403 on cross-user access.

---

#### SEC-AUTHZ-002: Missing Authorization on `/chat-history` Endpoint
**Severity:** 🔴 **CRITICAL**  
**Location:** `app.py:3590` (`@app.get("/chat-history")`)

**Exploit Scenario:** Same as SEC-AUTHZ-001, but for chat history list.

**Recommended Fix:** Add wallet/auth check and verify `caller_user_id == user_id`.

---

#### SEC-AUTHZ-003: Missing Authorization on `/user` Endpoint
**Severity:** 🟡 **HIGH**  
**Location:** `app.py:1149` (`@app.get("/user")`)

**Analysis:** Endpoint exposes spending data, tier, requests left. While less sensitive than chat content, still violates privacy.

**Recommended Fix:** Add authorization check (wallet signature or API key).

---

#### SEC-AUTHZ-004: Missing Authorization on `/account` DELETE
**Severity:** 🔴 **CRITICAL**  
**Location:** `app.py:1196` (`@app.delete("/account")`)

**Analysis:** Account deletion requires `userId` but no proof of ownership.

**Exploit Scenario:**
1. Attacker obtains victim's `user_id`
2. Attacker calls `DELETE /account` with victim's ID
3. All victim data deleted (chats, subscriptions, billing)

**Recommended Fix:** Require wallet signature with `action=delete_account` in message.

---

#### SEC-AUTHZ-005: API Key Endpoints - Authorization Present
**Severity:** ✅ **Secure**  
**Location:** `app.py:5619-5687` (`/api/v1/keys/*`)

**Analysis:** Uses `@require_api_key` and `verify_wallet_auth_message()` with `expected_key_id` binding. ✅ Secure.

---

#### SEC-AUTHZ-006: Public API Endpoints - User Isolation
**Severity:** ✅ **Secure**  
**Location:** `app.py:5934` (`/v1/chat/completions`)

**Analysis:** API key context attached, user_id derived from key. Billing tied to key owner. ✅ Secure.

---

### C) Input Handling & Injection

#### SEC-INJ-001: SSRF Vulnerability in Image URL Fetching
**Severity:** 🔴 **CRITICAL**  
**Location:** `utils.py:186` (`fetch_image_to_base64()`), `ai_functions.py:415`

**Exploit Scenario:**
1. Attacker sends prompt with `images: [{ url: "http://169.254.169.254/latest/meta-data/" }]`
2. Server fetches AWS metadata endpoint
3. Attacker exfiltrates instance credentials, IAM role tokens
4. Attacker can also probe internal services (localhost, 10.0.0.0/8)

**Code Reference:**
```python
def fetch_image_to_base64(url: str, timeout_s: float = 10.0):
    with httpx.Client(timeout=timeout_s, follow_redirects=True) as http:
        r = http.get(url)  # NO URL VALIDATION
        r.raise_for_status()
        # ...
```

**Impact:** Cloud metadata theft, internal network reconnaissance, credential exfiltration

**Recommended Fix:**
```python
ALLOWED_IMAGE_DOMAINS = [
    "cdn.example.com",
    "images.unsplash.com",
    # Add explicit allowlist
]

def validate_image_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            return False
        host = parsed.hostname
        # Block private IPs
        if host in ("localhost", "127.0.0.1", "0.0.0.0"):
            return False
        # Block cloud metadata endpoints
        if host.startswith("169.254.") or host == "metadata.google.internal":
            return False
        # Allowlist check
        return any(host == d or host.endswith(f".{d}") for d in ALLOWED_IMAGE_DOMAINS)
    except Exception:
        return False

def fetch_image_to_base64(url: str, timeout_s: float = 10.0):
    if not validate_image_url(url):
        raise ValueError("Image URL not allowed")
    # ... rest of function
```

**Verification:** Test with blocked URLs (localhost, 169.254.169.254, internal IPs).

---

#### SEC-INJ-002: Command Injection Risk in Subprocess Calls
**Severity:** 🟡 **HIGH** (Mitigated but review needed)  
**Location:** `app.py:119-301` (ffmpeg/ffprobe), `app.py:110` (tesseract)

**Analysis:**
- Subprocess calls use hardcoded commands with user-controlled file paths
- File paths come from `tempfile` or user uploads
- No shell=True (good), but path validation needed

**Code Reference:**
```python
result = subprocess.run(
    ["ffmpeg", "-ss", f"{timestamp:.3f}", "-i", video_path, ...],
    # video_path from user upload
)
```

**Risk:** If `video_path` contains newlines or special chars, could break command structure.

**Recommended Fix:**
```python
def sanitize_path(path: str) -> str:
    # Ensure path is within temp directory, no directory traversal
    abs_path = os.path.abspath(path)
    temp_dir = os.path.abspath(tempfile.gettempdir())
    if not abs_path.startswith(temp_dir):
        raise ValueError("Path outside temp directory")
    return abs_path

video_path = sanitize_path(video_upload_path)
```

**Current Mitigation:** ✅ Uses `subprocess.run()` with list args (no shell), timeouts, error handling.

---

#### SEC-INJ-003: JSON Deserialization - Generally Safe
**Severity:** ✅ **Low Risk**  
**Location:** Multiple `json.loads()` calls

**Analysis:**
- Standard `json.loads()` (not `pickle`, `yaml.load`, `marshal`)
- No custom deserialization hooks
- Input size limited (40 MiB max)

**Recommendation:** ✅ Acceptable. Consider adding JSON schema validation for complex payloads.

---

#### SEC-INJ-004: Path Traversal - Mitigated
**Severity:** ✅ **Low Risk**  
**Location:** File operations use `tempfile`, Pinata handles paths

**Analysis:** No direct file system access with user-controlled paths. ✅ Secure.

---

#### SEC-INJ-005: XSS - Not Applicable
**Severity:** ✅ **N/A** (Backend API, no HTML rendering)

---

### D) Cryptography & Key Management

#### SEC-CRYPTO-001: Hardcoded Salt in Wallet Hashing
**Severity:** 🟡 **HIGH**  
**Location:** `crypto_functions.py:31-35`

**Code:**
```python
def salt_wallet_address(
    wallet_address: str,
    salt="pryv-user-hash-salt-08ma2480mac28",  # HARDCODED
) -> str:
    return hashlib.sha256((salt + wallet_address.lower()).encode()).hexdigest()
```

**Impact:** 
- Salt is public (in code)
- Cannot rotate without breaking existing user IDs
- If salt changes, all user lookups fail

**Recommended Fix:**
```python
def salt_wallet_address(wallet_address: str, salt: str | None = None) -> str:
    if salt is None:
        salt = os.environ.get("WALLET_HASH_SALT")
        if not salt:
            raise RuntimeError("WALLET_HASH_SALT not configured")
    return hashlib.sha256((salt + wallet_address.lower()).encode()).hexdigest()
```

**Migration:** Document that salt change requires user re-registration or migration script.

---

#### SEC-CRYPTO-002: API Key Index Hash Pepper - Good
**Severity:** ✅ **Secure**  
**Location:** `api_key_functions.py:24-31`

**Analysis:** Uses `API_KEY_INDEX_PEPPER` env var. ✅ Secure.

---

#### SEC-CRYPTO-003: bcrypt Rounds - Configurable
**Severity:** ✅ **Secure**  
**Location:** `api_key_functions.py:41`

**Analysis:** Default 12 rounds, configurable via `API_KEY_BCRYPT_ROUNDS`. ✅ Secure.

---

#### SEC-CRYPTO-004: TLS Verification - Enforced
**Severity:** ✅ **Secure**  
**Location:** `secure_http.py`, `secure_openai_client.py`

**Analysis:** All HTTP clients use `verify=True`. ✅ Secure.

---

#### SEC-CRYPTO-005: Random Number Generation - Secure
**Severity:** ✅ **Secure**  
**Location:** `api_key_functions.py:14` (`secrets.token_hex()`)

**Analysis:** Uses `secrets` module (CSPRNG). ✅ Secure.

---

#### SEC-CRYPTO-006: PII Approval HMAC Secret - Inconsistent
**Severity:** 🟡 **MEDIUM**  
**Location:** `app.py:486`

**Code:**
```python
_PII_APPROVAL_HMAC_SECRET = os.environ.get("PII_APPROVAL_HMAC_SECRET") or secrets.token_urlsafe(32)
```

**Impact:** If env var not set, secret changes on each restart, invalidating all pending approval tokens.

**Recommended Fix:**
```python
_PII_APPROVAL_HMAC_SECRET = os.environ.get("PII_APPROVAL_HMAC_SECRET")
if not _PII_APPROVAL_HMAC_SECRET:
    raise RuntimeError("PII_APPROVAL_HMAC_SECRET must be set")
```

---

### E) Secrets Handling

#### SEC-SECRETS-001: Secrets Potentially Logged in Debug Mode
**Severity:** 🟡 **HIGH**  
**Location:** `app.py:1032-1053`, `app.py:4591-4608`

**Code:**
```python
# Logs masked but still risky
secret_env = STRIPE_WEBHOOK_SECRET or ""
masked = ",".join([_mask_tail(p) for p in parts])  # Shows last 6 chars
dbg_stripe("🔐 Stripe webhook startup config", {
    "secret_masked": masked,
    "secret_length": secret_len,
    "secret_last_char_code": last_char_code,  # Could help brute force
})
```

**Impact:** Partial secret exposure in logs, last char code could aid brute force.

**Recommended Fix:**
```python
# Only log presence, not any partial content
dbg_stripe("🔐 Stripe webhook startup config", {
    "secret_present": bool(secret_env),
    "secret_count": len(parts),  # Number of secrets, not content
})
```

---

#### SEC-SECRETS-002: API Keys in Environment Variables
**Severity:** ⚠️ **MEDIUM** (Acceptable for containerized deployment)

**Analysis:** Secrets loaded from `os.environ`. For TEE deployment, consider:
- KMS integration (AWS Secrets Manager, HashiCorp Vault)
- Sealed secrets (Kubernetes)
- Runtime secret injection

**Recommendation:** Document secret rotation procedures. Consider KMS for production.

---

#### SEC-SECRETS-003: No Secret Scanning in CI/CD
**Severity:** 🟡 **MEDIUM**

**Recommendation:** Add `truffleHog`, `git-secrets`, or GitHub secret scanning to CI pipeline.

---

#### SEC-SECRETS-004: `.env.example` - Good Practice
**Severity:** ✅ **Secure**  
**Location:** `.env.example` (filtered, but assumed to exist)

**Analysis:** Example file should not contain real secrets. ✅ Good practice.

---

### F) Privacy & Data Protection

#### SEC-PRIVACY-001: PII Redaction - Comprehensive
**Severity:** ✅ **Excellent**  
**Location:** `utils.py`, `pii_recognizers.py`, `app.py`

**Analysis:**
- Text redaction via Presidio (comprehensive entity list)
- Image redaction (OCR + face blur)
- PDF redaction (text layer + raster fallback)
- JSON-preserving mode for structured data
- Custom recognizers for aggressive detection

**Recommendation:** ✅ Strong implementation. Consider adding PII redaction tests to CI.

---

#### SEC-PRIVACY-002: Wallet Address Hashing - Good
**Severity:** ✅ **Secure**  
**Location:** `crypto_functions.py:salt_wallet_address()`

**Analysis:** Raw wallet addresses hashed before storage. ✅ Secure.

---

#### SEC-PRIVACY-003: Network Hardening - Excellent
**Severity:** ✅ **Secure**  
**Location:** `secure_http.py`, `secure_openai_client.py`, `secure_anthropic_client.py`

**Analysis:**
- Tracking headers stripped (Cookie, Referer, X-Forwarded-For)
- Privacy headers set (DNT, Sec-GPC)
- TLS enforced
- No cookies

**Recommendation:** ✅ Excellent privacy-preserving design.

---

#### SEC-PRIVACY-004: Logging of Sensitive Data
**Severity:** 🟡 **MEDIUM**

**Analysis:**
- Debug logs may contain PII if `DEBUG_LOGS_ENABLED=True`
- Error logs persisted to Pinata (could contain stack traces with secrets)
- Request logging includes user_id (hashed, but still metadata)

**Recommendation:**
```python
# Redact PII from logs
def safe_log(message: str, data: dict):
    redacted = redact_pii_from_dict(data)  # Apply Presidio to log values
    dbg(message, redacted)
```

---

#### SEC-PRIVACY-005: Data Retention - Not Enforced
**Severity:** 🟡 **MEDIUM**

**Analysis:** No automatic deletion of old chats/users. GDPR/CCPA may require retention limits.

**Recommendation:** Add retention policy enforcement:
```python
def enforce_retention_policy():
    # Delete chats older than 1 year
    # Delete inactive users after 2 years
```

---

### G) Logging, Monitoring, Incident Response

#### SEC-LOG-001: Structured Logging - Good
**Severity:** ✅ **Secure**  
**Location:** `utils.py:dbg()`

**Analysis:** JSON-structured logs, conditional on DEBUG flag. ✅ Good.

---

#### SEC-LOG-002: Error Logging to Pinata
**Severity:** ⚠️ **MEDIUM**

**Analysis:** Errors logged to IPFS (`error-log.json`). Consider:
- Log sanitization (remove secrets, PII)
- Log retention limits
- Tamper-evident storage (if required)

---

#### SEC-LOG-003: Missing Security Event Alerting
**Severity:** 🟡 **MEDIUM**

**Recommendation:** Add alerting for:
- Failed auth attempts (wallet, API key)
- Rate limit violations
- Unusual spending patterns
- Webhook signature failures

---

### H) Secure Configuration & Deployment

#### SEC-CONFIG-001: Docker Container Runs as Root
**Severity:** 🔴 **CRITICAL**  
**Location:** `Dockerfile`

**Analysis:**
```dockerfile
FROM python:3.11-slim-bullseye
# No USER directive - runs as root
```

**Impact:** Container compromise = root access on host (if not properly isolated).

**Recommended Fix:**
```dockerfile
# Create non-root user
RUN useradd -m -u 1000 appuser && \
    chown -R appuser:appuser /app

USER appuser
```

**Note:** May require permission adjustments for Tesseract, temp files.

---

#### SEC-CONFIG-002: No Read-Only Filesystem
**Severity:** 🟡 **MEDIUM**  
**Location:** `Dockerfile`, `docker-compose.yml`

**Recommendation:** Use read-only root filesystem with tmpfs for writable dirs:
```yaml
security_opt:
  - no-new-privileges:true
read_only: true
tmpfs:
  - /tmp
  - /var/tmp
```

---

#### SEC-CONFIG-003: Network Mode Host
**Severity:** 🟡 **MEDIUM**  
**Location:** `docker-compose.yml:15`

**Analysis:** `network_mode: host` bypasses Docker network isolation.

**Recommendation:** Use bridge network with explicit port mapping for better isolation.

---

#### SEC-CONFIG-004: CORS Configuration - Good
**Severity:** ✅ **Secure**  
**Location:** `app.py:918-951`

**Analysis:** Explicit allowlist, no wildcards, proper preflight handling. ✅ Secure.

---

#### SEC-CONFIG-005: Request Size Limits - Good
**Severity:** ✅ **Secure**  
**Location:** `app.py:886`

**Analysis:** 40 MiB limit prevents oversized payloads. ✅ Secure.

---

#### SEC-CONFIG-006: Missing Security Headers
**Severity:** 🟡 **MEDIUM**

**Recommendation:** Add security headers (handled by Caddy, but verify):
- `Strict-Transport-Security: max-age=31536000; includeSubDomains`
- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `Content-Security-Policy: default-src 'self'`

---

### I) Dependency & Supply Chain Security

#### SEC-DEP-001: Unpinned Dependencies
**Severity:** 🟡 **MEDIUM**  
**Location:** `requirements.txt`

**Analysis:**
```txt
Flask==3.1.1  # ✅ Pinned
presidio_analyzer==2.2.359  # ✅ Pinned
spacy>=3.7.6,<4.0.0  # ⚠️ Range (acceptable)
```

**Recommendation:** 
- Pin all dependencies (remove ranges where possible)
- Use `pip-tools` or `poetry` for lockfile generation
- Regular dependency updates with security scanning

---

#### SEC-DEP-002: No Dependency Scanning in CI
**Severity:** 🟡 **MEDIUM**

**Recommendation:** Add `safety`, `pip-audit`, or Snyk to CI:
```yaml
- name: Scan dependencies
  run: pip-audit
```

---

#### SEC-DEP-003: Large Dependency Surface
**Severity:** ⚠️ **LOW** (Acceptable for functionality)

**Analysis:** 23 dependencies. Some are large (spaCy, opencv-python, web3).

**Recommendation:** Document why each dependency is needed. Consider alternatives for smaller attack surface.

---

### J) Concurrency, Memory, Platform-Specific

#### SEC-CONC-001: Thread Safety - Generally Good
**Severity:** ✅ **Secure**  
**Location:** `rate_limiter.py`, `wallet_auth.py`

**Analysis:** Uses `threading.Lock()` for shared state. ✅ Secure.

---

#### SEC-CONC-002: Race Conditions in Chat Persistence
**Severity:** 🟡 **MEDIUM**  
**Location:** `app.py:617-715` (`_persist_assistant_turn_with_retries`)

**Analysis:** Re-fetches chat before save to avoid overwrites. ✅ Good practice.

---

#### SEC-CONC-003: In-Memory Rate Limiting Not Distributed
**Severity:** 🟡 **MEDIUM**  
**Location:** `rate_limiter.py`

**Analysis:** Per-process rate limiting. Multiple Gunicorn workers = separate limits.

**Recommendation:** Use Redis for distributed rate limiting:
```python
import redis
r = redis.Redis(host='localhost', port=6379, db=0)

def check_rate_limit(key_id, rpm_limit, tpm_limit):
    # Use Redis sorted sets for sliding window
```

---

### K) Business Logic Abuse

#### SEC-BIZ-001: Rate Limiting - Present but In-Memory
**Severity:** 🟡 **MEDIUM** (See SEC-CONC-003)

---

#### SEC-BIZ-002: Spend Limit Enforcement - Good
**Severity:** ✅ **Secure**  
**Location:** `app.py`, `user_functions.py`

**Analysis:** Pre-flight checks, mid-stream enforcement. ✅ Secure.

---

#### SEC-BIZ-003: Replay Protection - Good
**Severity:** ✅ **Secure**  
**Location:** `wallet_auth.py:_nonce_check_and_store()`

**Analysis:** Nonce-based, TTL-based cleanup. ✅ Secure.

---

#### SEC-BIZ-004: Resource Exhaustion - Partially Mitigated
**Severity:** 🟡 **MEDIUM**

**Analysis:**
- Request size limit (40 MiB) ✅
- Video size limit (40 MB) ✅
- PDF page limit (20 pages) ✅
- No limits on: number of images, context length (token-based trim only)

**Recommendation:** Add limits:
```python
MAX_IMAGES_PER_REQUEST = 10
MAX_CONTEXT_LENGTH = 1_000_000  # chars
```

---

## 4. Privacy Leak Review

### Sensitive Data Elements

| Data Element | Collection Point | Storage | Transmission | Logging | Minimization |
|-------------|------------------|---------|--------------|---------|--------------|
| Chat messages | `POST /prompt` | Pinata/IPFS | AI providers (redacted) | Error logs (sanitized) | ✅ Redacted before AI |
| Wallet addresses | `GET /user-hash` | Hashed only | Not transmitted | Debug logs (hashed) | ✅ Hashed before storage |
| PII (email, phone, etc.) | User input | Redacted placeholders | AI providers (redacted) | Not logged | ✅ Presidio redaction |
| API keys | `POST /api/v1/keys` | bcrypt hash | Only on creation | Not logged | ✅ Hashed, shown once |
| Subscription status | Stripe/Apple | Pinata/IPFS | Frontend | Not logged | ⚠️ Could be minimized |
| Spending data | Calculated | Pinata/IPFS | Frontend | Not logged | ⚠️ Could be aggregated |
| IP addresses | Request headers | Transient (rate limit) | Not transmitted | Not logged | ✅ Ephemeral only |
| User IDs | Derived | Pinata/IPFS | Frontend | Debug logs | ✅ Hashed wallet |

### Data Flow Minimization

**Recommendations:**
1. **Subscription Status:** Only store `has_subscription: bool`, not full Stripe object
2. **Spending Data:** Aggregate to monthly totals, delete daily granularity after 90 days
3. **Error Logs:** Redact user_id, chat_id from error logs (use hashed identifiers)
4. **Debug Logs:** Ensure `DEBUG_LOGS_ENABLED=False` in production (enforced)

### Redaction Rules for Logs

**Current:** Conditional on `DEBUG_LOGS_ENABLED`

**Recommended:**
```python
def safe_log(message: str, data: dict):
    # Always redact PII, even in debug
    redacted = {
        k: redact_if_pii(v) for k, v in data.items()
    }
    if DEBUG_LOGS_ENABLED:
        dbg(message, redacted)
    else:
        # Production: only log non-sensitive metadata
        safe_data = {k: v for k, v in redacted.items() if k in ALLOWED_LOG_KEYS}
        logger.info(message, extra=safe_data)
```

---

## 5. Hardening Checklist (Action Plan)

### P0 - Critical (Immediate)

- [ ] **SEC-AUTHZ-001**: Add authorization checks to `/chat`, `/chat-history`, `/user`, `/account` DELETE
- [ ] **SEC-INJ-001**: Implement URL allowlist/validation for `fetch_image_to_base64()`
- [ ] **SEC-CONFIG-001**: Change Dockerfile to run as non-root user
- [ ] **SEC-SECRETS-001**: Remove partial secret logging (last char code, masked tails)

### P1 - High (Within 1 week)

- [ ] **SEC-CRYPTO-001**: Move wallet hash salt to environment variable (with migration plan)
- [ ] **SEC-CRYPTO-006**: Require `PII_APPROVAL_HMAC_SECRET` env var (fail if missing)
- [ ] **SEC-CONC-003**: Implement Redis-based distributed rate limiting
- [ ] **SEC-CONFIG-002**: Add read-only filesystem to Docker container
- [ ] **SEC-CONFIG-003**: Switch from `network_mode: host` to bridge network

### P2 - Medium (Within 1 month)

- [ ] **SEC-DEP-002**: Add dependency scanning to CI/CD (`pip-audit`, Snyk)
- [ ] **SEC-LOG-003**: Add security event alerting (failed auth, rate limits)
- [ ] **SEC-PRIVACY-005**: Implement data retention policy (auto-delete old chats)
- [ ] **SEC-BIZ-004**: Add limits on images per request, context length
- [ ] **SEC-CONFIG-006**: Verify security headers in Caddy config
- [ ] **SEC-SECRETS-003**: Add secret scanning to CI/CD (truffleHog)

### P3 - Low (Backlog)

- [ ] **SEC-AUTH-003**: Add API key expiration and refresh tokens
- [ ] **SEC-DEP-001**: Pin all dependencies (remove version ranges)
- [ ] **SEC-PRIVACY-004**: Implement PII redaction for log values
- [ ] **SEC-CONFIG-004**: Document CORS policy rationale

### Tooling Recommendations

1. **SAST:** `bandit` (Python security linter)
2. **SCA:** `pip-audit`, `safety`, Snyk
3. **Secret Scanning:** `truffleHog`, `git-secrets`, GitHub secret scanning
4. **IaC Scanning:** `checkov` (for Dockerfile, docker-compose)
5. **DAST:** OWASP ZAP (for API endpoints)

**CI/CD Integration:**
```yaml
# .github/workflows/security.yml
- name: Security Scan
  run: |
    bandit -r . -f json -o bandit-report.json
    pip-audit
    truffleHog --regex --entropy=False .
```

---

## 6. Open Questions / Assumptions

### Missing Context

1. **Deployment Environment:** 
   - Is this deployed in a true TEE (Intel SGX, AMD SEV)?
   - What cloud provider (AWS, GCP, Azure, on-prem)?
   - Network isolation level?

2. **Threat Model Priorities:**
   - Is metadata privacy (IP, timestamps) as critical as content privacy?
   - Are availability attacks (DDoS) a concern?
   - Is forward secrecy required?

3. **Regulatory Constraints:**
   - GDPR compliance requirements?
   - HIPAA considerations?
   - Financial regulations (if handling payments directly)?

4. **Key Management:**
   - Current secret rotation procedures?
   - KMS/HSM availability?
   - Backup/recovery procedures for secrets?

5. **Incident Response:**
   - Security incident playbook?
   - Breach notification procedures?
   - Log retention for forensics?

### Verification Tasks

1. **Test IDOR Exploits:** Create test cases for unauthorized chat access
2. **Test SSRF:** Attempt to fetch internal endpoints via image URLs
3. **Test Rate Limiting:** Verify distributed behavior across multiple instances
4. **Test Container Security:** Verify non-root user, read-only filesystem
5. **Test Secret Leakage:** Scan logs, error dumps for exposed secrets

### Follow-Up

1. **Architecture Review:** Validate TEE deployment assumptions
2. **Penetration Testing:** External security assessment
3. **Compliance Audit:** GDPR/HIPAA readiness review
4. **Dependency Audit:** Full SCA scan with remediation plan

---

## Appendix: Finding Summary Table

| ID | Title | Severity | Category | Status |
|----|-------|----------|----------|--------|
| SEC-AUTHZ-001 | Missing authz on `/chat` | Critical | AuthZ | 🔴 Open |
| SEC-AUTHZ-002 | Missing authz on `/chat-history` | Critical | AuthZ | 🔴 Open |
| SEC-AUTHZ-003 | Missing authz on `/user` | High | AuthZ | 🟡 Open |
| SEC-AUTHZ-004 | Missing authz on `/account` DELETE | Critical | AuthZ | 🔴 Open |
| SEC-INJ-001 | SSRF in image URL fetching | Critical | Injection | 🔴 Open |
| SEC-INJ-002 | Command injection risk (mitigated) | High | Injection | 🟡 Review |
| SEC-CRYPTO-001 | Hardcoded wallet hash salt | High | Crypto | 🟡 Open |
| SEC-CRYPTO-006 | PII approval HMAC secret inconsistent | Medium | Crypto | 🟡 Open |
| SEC-SECRETS-001 | Secrets partially logged | High | Secrets | 🟡 Open |
| SEC-CONFIG-001 | Docker runs as root | Critical | Config | 🔴 Open |
| SEC-CONFIG-002 | No read-only filesystem | Medium | Config | 🟡 Open |
| SEC-CONFIG-003 | Network mode host | Medium | Config | 🟡 Open |
| SEC-CONC-003 | In-memory rate limiting | Medium | Concurrency | 🟡 Open |
| SEC-BIZ-004 | Resource exhaustion limits | Medium | Business Logic | 🟡 Open |

---

**End of Report**
