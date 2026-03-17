# Pryv TEE Backend Security Review

Date: 2026-03-05

Scope: repo-only review of the backend code in this workspace, with emphasis on TEE claims, the AI proxy, PII redaction, metadata/header scrubbing, provider routing, wallet/API auth, billing/webhooks, Pinata persistence, and enclave/runtime configuration.

Method: static review of the server code and deployment artifacts. Live provider calls, live webhook replay, and automated tests were not executed because `pytest` is missing from both `python3` and the checked-in `.venv` in this environment.

## Executive Summary

This backend has several solid privacy controls in isolated areas: wallet auth includes nonce and timestamp replay resistance, API-key auth verifies stored bcrypt hashes, provider HTTP clients disable redirects and verify TLS, image fetches are tightly allowlisted, and image/PDF redaction is largely fail-closed by default.

The main weaknesses are concentrated in the exact places where Pryv makes strong privacy claims. Text redaction can fail open and fall back to the raw prompt, authenticated callers can explicitly disable redaction on both first-party and public API routes, `/prompt/metadata` exposes Gemini metadata without authentication or owner checks, and Stripe webhook verification is silently disabled whenever `DEBUG` is true even though the code logs a separate env-based setting.

The review also found a larger privacy gap in persistence: chat transcripts are stored to Pinata as plain JSON, including `messages` and `pii_parameters`, while the repo docs claim chat history on Pinata is encrypted. No server-side encrypt/decrypt path or per-wallet key management was found in the reviewed backend code.

On the TEE side, the repo does not contain an attestation verifier, measurement pinning, attested secret-release logic, sealing, zeroization, or a host-enclave IPC boundary implementation. Deployment docs describe Marlin enclave usage, but the actual repo evidence is limited to container/runtime config, and the checked-in compose setup still uses `network_mode: host` and `env_file` secret injection.

### Top Findings

- `TEE-001` High: text redaction fails open on exception and restores raw prompt content to the provider path.
- `TEE-002` High: untrusted clients can disable redaction with `skip_pii_redaction` and `no_pii_redaction`.
- `TEE-003` High: chats are persisted to Pinata as plaintext JSON despite an encryption claim in docs.
- `TEE-004` High: `/prompt/metadata` exposes Gemini metadata by `requestId` without auth or owner validation.
- `TEE-005` High: `/stripe/webhook` disables signature verification whenever `DEBUG` is true.
- `TEE-006` Medium: `/api/mobile/subscription-status` leaks subscription state for any wallet address without auth.
- `TEE-007` Medium: `/apple-iap/verify` accepts an arbitrary `userId` without binding the transaction to an authenticated caller.
- `TEE-008` Medium: attestation, secret release, sealing, and enclave-boundary protections are not evidenced in repo; compose still uses host networking and env-file secrets.

## Threat Model

### Assets

- Raw prompts, user messages, assistant messages, and attachments.
- Redacted payloads and `pii_parameters` placeholder maps.
- Provider API keys, Stripe/Apple webhook secrets, wallet-auth salts, and session/API-key material.
- Billing and subscription state.
- Prompt job metadata, request IDs, Gemini grounding metadata, and usage metadata.
- Chat history and full chat transcripts persisted to Pinata.
- Error logs and debug telemetry.

### Trust Boundaries

- User client -> edge/proxy -> Flask app.
- Flask app -> OpenAI/xAI/Anthropic/Gemini provider APIs.
- Flask app -> Pinata/IPFS persistence.
- Flask app/container -> host OS/runtime.
- Caddy -> app process.
- App -> Stripe and Apple billing endpoints.
- Claimed enclave/TEE boundary -> not directly implemented in this repo.

### Attacker Classes Considered

- Internet attacker with no prior auth.
- Authenticated user abusing privacy or billing controls.
- Malicious model/provider responses and tool results.
- Compromised host/container runtime outside the enclave.
- Insider/operator with cloud or deployment access.
- Supply-chain attacker targeting build/runtime artifacts.
- Side-channel attacker against the underlying TEE platform.

### Residual TEE Risk

The repo contains deployment documentation for Marlin enclaves, but it does not contain the code required to validate remote attestation, pin measurements, gate secret release on attestation, or mediate a host/enclave IPC boundary. Repo-only evidence is therefore insufficient to substantiate the strongest TEE confidentiality claims.

## TEE / Enclave Control Review

| Control | Status | Evidence | Notes |
| --- | --- | --- | --- |
| Non-root app container | Verified in repo | `Dockerfile:26-28` | `appuser` created and used. |
| Read-only rootfs | Verified in repo | `docker-compose.yml:22-25` | `read_only: true` with `tmpfs` for `/tmp` and `/var/tmp`. |
| `no-new-privileges` | Verified in repo | `docker-compose.yml:26-27` | Good container hardening baseline. |
| TLS verify and redirect suppression for provider clients | Verified in repo | `secure_openai_client.py:107-120`, `secure_anthropic_client.py:16-22`, `ai_functions.py:32-36` | Cookies/forwarding headers also stripped. |
| Image URL allowlist and redirect blocking | Verified in repo | `utils.py:280-340` | Good SSRF control for the reviewed fetch path. |
| Direct AWS Nitro deployment | Documented only | `docs/NITRO_DEPLOYMENT.md:1-220` | Docs describe build/deploy and EIF verification steps, but an independent attestation verifier/policy is not evidenced in runtime code. |
| Network-hardening playbook | Documented only | `docs/guides/network-hardening-playbook.md:1-41` | Recommended vsock/nginx/ECH/ODoH posture is not what the checked-in deployment uses. |
| Remote attestation verifier | Not present / unverified | repo-wide search for `attestation|vsock|nitro|sgx|sev|snp|measurement` returned docs, not runtime code | No verifier or measurement policy found. |
| Attested secret release / KMS gating | Partially documented / unverified | `docs/NITRO_DEPLOYMENT.md:17-24`, `scripts/nitro/enclave_bootstrap.py` | Nitro/KMS bootstrap is now documented and implemented, but the repo does not evidence a separately verified attestation policy. |
| Sealing / zeroization / crash-dump policy | Not present / unverified | no matching runtime implementation in reviewed modules | No explicit memory scrubbing or secret zeroization path found. |
| Host-enclave IPC boundary | Not present / unverified | no vsock or enclave RPC layer in repo | Repo looks like a conventional containerized Flask app. |
| CI/CD signing / SBOM / provenance | Not present / unverified | `.github` has no workflow files; no signing manifests found | Supply-chain controls are not evidenced in repo. |

## Findings Table

| ID | Severity | Component | Title | Impact | Effort | Priority |
| --- | --- | --- | --- | --- | --- | --- |
| TEE-001 | High | Redaction | Text redaction fails open on exception | Raw prompt/PII can reach providers when anonymization errors | Low | P0 |
| TEE-002 | High | Redaction/AuthZ | Client-controlled redaction bypass is accepted on app and API routes | Authenticated users can intentionally send unredacted content upstream | Low | P0 |
| TEE-003 | High | Persistence/Privacy | Chats are persisted to Pinata as plaintext JSON | Stored transcripts and PII mappings are exposed if Pinata/private storage is compromised or mis-accessed | Medium | P0 |
| TEE-004 | High | Metadata/AuthZ | `/prompt/metadata` lacks authentication and owner binding | Anyone with a `requestId` can fetch Gemini metadata and usage context | Low | P0 |
| TEE-005 | High | Billing/Webhooks | Stripe webhook signature enforcement is disabled when `DEBUG` is true | Forged webhook events can mutate billing/subscription state in reachable debug deployments | Low | P0 |
| TEE-006 | Medium | Billing/AuthZ | `/api/mobile/subscription-status` exposes subscription state without auth | Attackers can enumerate whether a wallet has an active subscription | Low | P1 |
| TEE-007 | Medium | Billing/AuthZ | `/apple-iap/verify` accepts arbitrary `userId` without authenticated binding | Valid Apple transactions can be attached to a chosen account | Medium | P1 |
| TEE-008 | Medium | TEE/Secrets/Runtime | Attestation, attested key release, and enclave boundary are not evidenced in repo | TEE confidentiality claims cannot be validated from code; host compromise still has a broad foothold | High | P1 |

## Detailed Findings

### TEE-001: Text Redaction Fails Open On Exception

Severity: High

Confidence: High

Affected files / functions / endpoints:

- `app.py:1777-1824`
- `app.py:1850-1851`
- Shared builder used by `/prompt`, `/pii/preview`, `/v1/chat/completions`, and `/v1/pii/preview`

Root cause:

The shared prompt builder wraps text anonymization in a broad `except Exception` and explicitly falls back to `clean_prompt = user_message_content` when `anonymize_prompt()` or JSON-mode anonymization fails. That is fail-open behavior for the highest-sensitivity data path.

Evidence:

- `app.py:1817-1824` catches anonymization failures and restores the original prompt.
- `app.py:1850-1851` also restores the original prompt when redaction bypass flags are set.

Minimal repro:

1. Send a normal authenticated `/prompt` or `/v1/chat/completions` request containing PII.
2. Trigger an exception in the text redaction path, for example by causing `anonymize_prompt()` or JSON-mode redaction to fail.
3. Observe that the builder uses the raw `user_message_content` as `clean_prompt` and continues.

Impact:

Pryv's central privacy promise breaks on the exact error path where protection should be strongest. If text redaction throws, raw prompt content can be forwarded to model providers.

Fix recommendation:

- Change the shared builder to fail closed on text-redaction exceptions.
- Return a 4xx/5xx privacy error instead of forwarding the raw prompt.
- Log only sanitized error metadata.
- Add regression tests that assert provider calls are not attempted when text redaction fails.

Verification steps:

1. Force `anonymize_prompt()` to raise in a test.
2. Confirm the endpoint returns an error and does not invoke any provider client.
3. Confirm no raw prompt is present in logs, Pinata job records, or provider payloads.

References:

- CWE-693 Protection Mechanism Failure
- CWE-755 Improper Handling of Exceptional Conditions
- OWASP API3:2023 Broken Object Property Level Authorization is related to bypassed data protections, but CWE mappings above are the closer fit here

### TEE-002: Client-Controlled Redaction Bypass Is Accepted On App And API Routes

Severity: High

Confidence: High

Affected files / functions / endpoints:

- `app.py:2476-2520` `/pii/preview`
- `app.py:2775-2888` `/prompt`
- `app.py:6642-6703` `/v1/chat/completions`
- `app.py:7009-7057` `/v1/pii/preview`
- `app.py:1850-1851`

Root cause:

The backend accepts `skip_pii_redaction` and `no_pii_redaction` directly from untrusted request bodies and feeds those booleans into the shared builder. There is no internal-only gate, admin-only policy check, or server-side trust signal separating first-party debugging from production callers.

Minimal repro:

`POST /prompt`

```json
{
  "user_id": "<user-hash>",
  "chat_id": "<chat-id>",
  "message": {
    "id": "<message-id>",
    "content": "My SSN is 123-45-6789",
    "role": "user",
    "created_at": 1760000000000
  },
  "model_id": "gpt-5.4",
  "skip_pii_redaction": true
}
```

Equivalent bypass flags are also accepted on `/v1/chat/completions` and `/v1/pii/preview`.

Impact:

An authenticated user can disable privacy controls and send raw PII upstream even if the product position is that redaction happens inside the TEE before provider routing.

Fix recommendation:

- Remove client control over privacy bypasses in production paths.
- If a bypass is required for internal testing, gate it behind a server-side allowlist, signed operator token, or a deployment-time internal mode that is not reachable by public callers.
- Emit a hard audit log whenever an internal bypass is used.

Verification steps:

1. Attempt to call `/prompt` and `/v1/chat/completions` with bypass flags from a normal client.
2. Confirm the server rejects the request or ignores the bypass.
3. Confirm only internal/admin-authorized requests can disable redaction.

References:

- CWE-284 Improper Access Control
- CWE-693 Protection Mechanism Failure
- OWASP API5:2023 Broken Function Level Authorization

### TEE-003: Chats Are Persisted To Pinata As Plaintext JSON

Severity: High

Confidence: High

Affected files / functions / endpoints:

- `app.py:3044-3053`
- `app.py:3576-3636`
- `pinata.py:884-923`
- `pinata.py:1241-1327`
- `pinata.py:3085-3110`
- `docs/PII_PROTECTION_EXPLAINED.md:528-535`

Root cause:

The server persists the full chat object to Pinata via `save_chat()` and `save_json()` with no encrypt/decrypt layer. The persisted object includes `messages` and `pii_parameters`. The repo documentation claims "chat history stored on Pinata is encrypted," but the reviewed backend code serializes plain JSON and uploads it directly.

Evidence:

- `app.py:3044-3053` saves the user message to chat storage during `/prompt`.
- `app.py:3576-3599` rebuilds assistant output with `message_with_pii`, then persists it through the sync/async chat persistence helpers.
- `pinata.py:884-923` persists the entire chat object, including `messages`.
- `pinata.py:3085-3094` does a direct `json.dumps(...).encode("utf-8")` and uploads the bytes.
- `docs/PII_PROTECTION_EXPLAINED.md:534` states that Pinata chat history is encrypted.

Minimal repro:

1. Send a standard `/prompt` request with `no_save` omitted or `false`.
2. Let the request complete normally.
3. Trace the code path from `app.py:3044-3053` and `app.py:3624-3636` into `pinata.py:884-923` and `pinata.py:3085-3094`.
4. Observe that the server uploads raw JSON chat content and placeholder mappings without a server-side encryption step.

Impact:

If Pinata access controls fail, are mis-scoped, or are accessed by an insider/operator, persisted chats are exposed in plaintext. This is directly relevant to Pryv's privacy claims around stored conversation data.

Fix recommendation:

- Introduce explicit application-layer encryption before `save_json()` for chat and history records.
- Use per-wallet or per-user data keys derived from an attested KMS release flow.
- Avoid storing raw `pii_parameters` unless there is a strict need; if needed, encrypt them under a separate key.
- Update product/docs only after the encryption path is implemented and tested.

Verification steps:

1. Inspect the serialized payload passed to Pinata after the fix; it should be ciphertext or an authenticated encrypted envelope, not plain JSON content.
2. Confirm `get_chat()` and `get_chat_history()` decrypt successfully only with the intended key material.
3. Add tests that fail if raw message content appears in persisted Pinata upload bodies.

References:

- CWE-311 Missing Encryption of Sensitive Data
- CWE-922 Insecure Storage of Sensitive Information
- OWASP API3:2023 Broken Object Property Level Authorization and API8:2023 Security Misconfiguration are adjacent, but the primary issue is sensitive-data storage

### TEE-004: `/prompt/metadata` Lacks Authentication And Owner Binding

Severity: High

Confidence: High

Affected files / functions / endpoints:

- `app.py:3917-3937`
- `ai_functions.py:288-321`
- `ai_functions.py:1079-1095`

Root cause:

Gemini metadata is cached with an `owner_user_id`, but `get_gemini_metadata()` returns data only by `request_id`, and `/prompt/metadata` exposes that cache without calling `_require_user_auth()` or validating ownership.

Minimal repro:

`GET /prompt/metadata?requestId=<request-id>`

No wallet auth, API key, or user binding is required by this route.

Impact:

Anyone who obtains a valid `requestId` can retrieve Gemini grounding metadata, URL context metadata, and usage metadata. Depending on the request, that may reveal browsing/search context and provider-side processing metadata tied to another user's prompt.

Fix recommendation:

- Require `_require_user_auth()` on `/prompt/metadata`.
- Bind the request to the cached `owner_user_id`.
- Consider returning metadata only inline to the authenticated original request instead of through a second unauthenticated lookup endpoint.

Verification steps:

1. Generate a Gemini-backed request and capture its `requestId`.
2. Attempt to fetch `/prompt/metadata` from an unauthenticated or different-user context.
3. Confirm the server returns 401/403/404 after the fix.

References:

- CWE-639 Authorization Bypass Through User-Controlled Key
- CWE-862 Missing Authorization
- OWASP API1:2023 Broken Object Level Authorization

### TEE-005: Stripe Webhook Signature Enforcement Is Disabled When `DEBUG` Is True

Severity: High

Confidence: High

Affected files / functions / endpoints:

- `app.py:5265-5279`
- `app.py:5290-5292`
- `/stripe/webhook`

Root cause:

The webhook handler logs `STRIPE_VERIFY_WEBHOOKS`, but the real enforcement logic ignores that value and instead sets `enforce_verification = not DEBUG`. Any reachable deployment running with `DEBUG=true` will skip signature verification.

Minimal repro:

1. Run the server with `FLASK_DEBUG=1` or equivalent `DEBUG=true`.
2. Send a `POST /stripe/webhook` request with any JSON body and any non-empty `Stripe-Signature` header.
3. Observe that the code does not reject the request on signature grounds because `enforce_verification` is forced to `False`.

Impact:

An attacker can forge billing events in any reachable debug deployment. That can create, mutate, or remove subscription state and can affect downstream billing/account state.

Fix recommendation:

- Make webhook verification depend on an explicit deployment setting, not on `DEBUG`.
- Default to verification enabled everywhere.
- Only allow a local test bypass behind a separate, non-production-only guard that is impossible to enable accidentally on a public host.

Verification steps:

1. With `DEBUG=true`, send an invalidly signed webhook and confirm it is rejected.
2. Confirm the effective verification setting matches the logged configuration value.
3. Add a regression test covering both debug and production modes.

References:

- CWE-345 Insufficient Verification of Data Authenticity
- CWE-347 Improper Verification of Cryptographic Signature
- OWASP API8:2023 Security Misconfiguration

### TEE-006: `/api/mobile/subscription-status` Exposes Subscription State Without Authentication

Severity: Medium

Confidence: High

Affected files / functions / endpoints:

- `app.py:4941-4961`
- `/api/mobile/subscription-status`

Root cause:

The mobile endpoint accepts a `walletAddress`, derives the hashed user ID, and returns `check_user_has_active_subscription(user_id)` without calling `_require_user_auth()`.

Minimal repro:

`GET /api/mobile/subscription-status?walletAddress=0x<victim-wallet>`

Impact:

Anyone can enumerate whether a wallet currently has an active subscription and potentially infer account tier or billing state. That is user-sensitive account metadata.

Fix recommendation:

- Require wallet auth or an API key.
- If the mobile app needs a lightweight status probe, bind it to a signed wallet-auth action such as `subscription_status`.
- Consider returning only coarse-grained information if unauthenticated probing must exist.

Verification steps:

1. Call the endpoint without any auth and confirm it fails after the fix.
2. Call it again with valid wallet auth and confirm it succeeds.

References:

- CWE-200 Exposure of Sensitive Information to an Unauthorized Actor
- CWE-306 Missing Authentication for Critical Function
- OWASP API1:2023 Broken Object Level Authorization

### TEE-007: `/apple-iap/verify` Accepts Arbitrary `userId` Without Authenticated Binding

Severity: Medium

Confidence: High

Affected files / functions / endpoints:

- `app.py:4506-4617`
- `/apple-iap/verify`

Root cause:

The endpoint takes `userId`, `signedTransaction`, and `productId` directly from the request body and stores the resulting entitlement for that `userId`, but it does not call `_require_user_auth()` and does not derive the account identity from an authenticated wallet/session.

Minimal repro:

1. Obtain a valid Apple `signedTransaction` for an Apple purchase under your control.
2. Submit it to `POST /apple-iap/verify` with another Pryv `userId`.
3. Observe that the server normalizes the entitlement and calls `save_user_subscription(user_id=user_id, ...)` for the supplied account identifier.

Impact:

A valid Apple purchase token can be bound to an arbitrary Pryv account identifier. This can cause cross-account subscription attachment or unintended account state changes.

Fix recommendation:

- Require authenticated user binding on `/apple-iap/verify`.
- Derive the server-side account from wallet/session auth, not from a caller-supplied `userId`.
- If restore flows require unauthenticated handling, bind them to an independently verified `appAccountToken` or server-issued nonce instead.

Verification steps:

1. Attempt to submit a valid transaction for a different `userId`.
2. Confirm the server rejects it unless the caller is authenticated as that user.
3. Add a test that asserts `save_user_subscription()` cannot be reached for a mismatched principal.

References:

- CWE-639 Authorization Bypass Through User-Controlled Key
- CWE-862 Missing Authorization
- OWASP API1:2023 Broken Object Level Authorization

### TEE-008: Attestation, Attested Key Release, And Enclave Boundary Controls Are Not Evidenced In Repo

Severity: Medium

Confidence: High

Affected files / functions / endpoints:

- `docker-compose.yml:5-27`
- `Dockerfile:1-30`
- `Caddyfile:5-12`
- `docs/NITRO_DEPLOYMENT.md`
- `docs/guides/network-hardening-playbook.md:1-41`
- repo-wide search results for `attestation|vsock|nitro|sgx|sev|snp|measurement|seal|sealing|kms`

Root cause:

The repo documents enclave deployment, but it does not implement or include:

- a remote attestation verifier
- measurement pinning or expected PCR/mrenclave policy
- attested KMS/key release
- sealing/unsealing logic
- explicit host/enclave IPC mediation
- secret zeroization or crash-dump handling

The checked-in compose deployment also uses `network_mode: host` and `env_file` secret injection.

Minimal repro:

1. Review the deployment/runtime artifacts.
2. Confirm `docker-compose.yml` uses host networking and env files.
3. Search the repo for runtime attestation or sealing implementations and note that only docs reference enclave concepts.

Impact:

This is not a proof that production lacks attestation, but the repo itself does not provide the evidence needed to validate the TEE trust model. A host compromise still has a broad network and secret-management foothold in the checked-in deployment posture.

Fix recommendation:

- Implement or include the actual attestation verification path and measurement policy in repo.
- Gate secret release on successful attestation.
- Replace env-file secret injection with attested secret retrieval or sealed storage.
- Remove `network_mode: host` unless it is strictly required and separately justified.
- Document crash-dump, memory-scrubbing, and operator-access controls.

Verification steps:

1. Add an attestation integration test or verifier utility with expected measurement policy.
2. Demonstrate that provider secrets are unavailable before attestation and are released only to the intended enclave measurement.
3. Produce deployment artifacts showing non-host networking or equivalent isolation justification.

References:

- CWE-284 Improper Access Control
- CWE-922 Insecure Storage of Sensitive Information
- OWASP ASVS V8 and V14 style deployment/communications hardening controls are the most relevant higher-level references here

## Additional Observations

### Positive Controls Confirmed

- Wallet auth uses `action`, `nonce`, and ISO timestamp freshness checks with replay prevention in `wallet_auth.py:57-131`.
- `_require_user_auth()` correctly binds API-key and wallet-auth principals to the expected user in `app.py:1155-1174`.
- API-key auth validates inactive and expired keys and verifies stored bcrypt hashes in `api_auth.py:28-85`.
- Provider clients verify TLS, disable redirects, strip cookies, and normalize headers in `secure_openai_client.py:18-120`, `secure_anthropic_client.py:12-22`, and `secure_http.py:11-98`.
- Image fetches are HTTPS-only, reject redirects, block localhost/private IPs, and enforce a small allowlist in `utils.py:280-340`.
- Image redaction defaults to fail-closed unless `PII_IMAGE_FAIL_OPEN=1` is explicitly set in `utils.py:1190-1199`.
- PDF redaction raises hard failures instead of silently passing through unredacted content in `utils.py:1358-1408`.
- Logging sanitization masks bearer tokens, JWTs, ETH addresses, and sensitive keys in `utils.py:86-151`, and Pinata error logging reuses that sanitization in `pinata.py:2855-2879`.

### Residual Risks / Hardening Gaps

- Gemini calls place the Google API key in the URL query string in `ai_functions.py:909-910` and `ai_functions.py:1552-1553`, which increases leakage risk through intermediary logs compared with header-based auth.
- The image fetch helper in `utils.py:280-296` uses a plain `httpx.Client` rather than the shared hardened transport wrapper. The allowlist makes this low risk today, but transport policy is inconsistent.
- `/jobs/<job_id>` and `/jobs` rely on caller-supplied `userId` equality checks rather than `_require_user_auth()` in `app.py:3974-3988` and `app.py:4094-4117`. This is weaker than the auth model used by the rest of the app, although the current default output preview is limited.
- CI/CD provenance is not evidenced in repo. `.github` contains no workflow files, and no SBOM, signature, or artifact provenance policy was found.

## Remediation Plan

### 0-7 Days

- Make text redaction fail closed and add regression coverage for anonymizer exceptions.
- Remove public/client control over `skip_pii_redaction` and `no_pii_redaction`.
- Add auth and ownership enforcement to `/prompt/metadata`.
- Re-enable Stripe webhook signature verification independent of `DEBUG`.
- Require auth on `/api/mobile/subscription-status`.
- Rotate Stripe webhook secrets after fixing `TEE-005` if any reachable debug environment existed.

### 1-4 Weeks

- Bind `/apple-iap/verify` to authenticated account identity instead of caller-supplied `userId`.
- Encrypt chat and history data before Pinata persistence and stop storing raw `pii_parameters` unless strictly necessary.
- Replace `userId` equality checks on `/jobs` endpoints with `_require_user_auth()`.
- Normalize all outbound fetches onto one hardened transport policy.
- Add explicit logging/privacy tests to ensure no raw prompt content escapes through error or persistence paths.

### 1-3 Months

- Add a repo-visible remote attestation verifier and expected measurement policy.
- Gate secret release on attestation and remove env-file secret injection from enclave deployment.
- Review whether `network_mode: host` is necessary; remove it if possible.
- Add CI/CD provenance controls: signed images, pinned base-image digests, dependency scanning, and SBOM generation.
- Document TEE-specific residual side-channel risk for the actual platform in use and the accepted operational mitigations.

## Scorecard

| Area | Score (0-5) | Notes |
| --- | --- | --- |
| TEE / Attestation | 1 | Enclave deployment is documented, but verifier/measurement/key-release evidence is absent. |
| Secrets | 2 | Secrets are handled operationally, but attested release, sealing, and zeroization are not evidenced. |
| Egress / SSRF | 3 | Provider clients are hardened; image fetches are allowlisted; network-level egress allowlisting is not evidenced. |
| Redaction Correctness | 2 | Image/PDF redaction is mostly fail-closed; text path can fail open and user bypasses exist. |
| AuthN | 4 | Wallet anti-replay and API-key verification are strong in the reviewed code. |
| AuthZ | 2 | Several sensitive endpoints still lack proper auth or owner binding. |
| Dependency Risk | 3 | Python deps are version-pinned; base image digest pinning, CI provenance, and SBOM/signing are absent. |
| Logging / Privacy | 3 | Sanitization is good, but metadata exposure and plaintext persistence materially weaken the privacy story. |

## Assumptions And Limitations

- This is a repo-only review. It does not assume undocumented production controls exist.
- TEE attestation, KMS/HSM release, sealing, and enclave-boundary enforcement are treated as unverified because the relevant runtime artifacts are not in this repo.
- No live secrets, prompts, or customer payloads were used or reproduced.
- Automated tests were not executed because `python3 -m pytest --version` and `./.venv/bin/python -m pytest --version` both fail with `No module named pytest`.
