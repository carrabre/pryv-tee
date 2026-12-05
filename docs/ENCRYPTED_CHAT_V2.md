# Encrypted Chat V2

Encrypted chat v2 stores chat documents as client-encrypted envelopes. The server validates structure, stores opaque envelopes, and returns opaque envelopes for read/export. It does not decrypt v2 chat contents.

## Endpoints

- `PUT /v2/chat`: stores one encrypted chat document.
- `GET /v2/chat`: returns one encrypted chat document.
- `PUT /v2/chat-history`: stores encrypted chat history metadata.
- `GET /v2/chat-history`: returns encrypted chat history metadata.
- `GET /v2/chat-export` and `GET /v2/chat/export`: returns an export bundle containing encrypted history plus encrypted chat documents.
- `POST /v2/chat-mode/activate`: marks the user as encrypted-chat-v2 enabled.

All routes require wallet/API-key auth through `_require_user_auth`. The export route uses action `chat_export`, so the user must sign an export-specific message.

## What The Server Stores

The server stores only validated encrypted document fields:

- chat key wrapping envelope: `encryption`
- encrypted message content: `messages[].content`
- optional encrypted summaries: `messages[].summary`
- optional encrypted placeholder map: `pii_parameters`
- encrypted history titles: `items[].title`

Validation happens in `pinata.validate_encrypted_chat_document` and `pinata.validate_encrypted_chat_history_document`. The validators require:

- `version` 2
- `xchacha20poly1305`
- 24-byte nonces
- authenticated ciphertext envelopes
- wrapped keys that decode to 48 bytes, which is a 32-byte key plus 16-byte auth tag

## Client-Side Crypto Responsibilities

Encryption, decryption, key generation, key wrapping, and plaintext export rendering are client responsibilities.

The shared fixture helper in `scripts/encrypted_chat_fixture_common.mjs` documents the expected client-side scheme:

- generate a random 32-byte chat key
- derive a user wrap key from a wallet-owned secret using HKDF-SHA256
- wrap the chat key with XChaCha20-Poly1305
- encrypt message bodies, summaries, history titles, and PII maps with XChaCha20-Poly1305
- decrypt only on the client after unwrapping the chat key

The server never receives the chat key or user wrap key.

## Signing

Every server operation is bound to a wallet-auth action:

- `chat_write`
- `chat_read`
- `chat_history_write`
- `chat_history_read`
- `chat_export`

`GET /v2/chat-export` specifically requires `chat_export`, so export cannot reuse a normal read signature.

## E2EE Boundary And Product Modes

Strict E2EE means the backend, Next server, Pinata, logs, caches, analytics, and AI providers never receive plaintext chat history or prompt contents. The only decryptors are user-controlled clients or explicitly authorized recipient devices/keys.

Encrypted chat v2 storage satisfies that boundary for saved chat/history documents because `/v2/chat`, `/v2/chat-history`, and export routes only store and return opaque encrypted envelopes. Server-side AI generation does not satisfy strict E2EE because the model prompt must be readable by the server-side prompt path.

Product modes are therefore split explicitly:

- `privacyMode: "e2ee_private_archive"`: true E2EE private archive mode. Clients may store/sync encrypted blobs through `/v2/chat` and `/v2/chat-history`, but `/prompt` and `/pii/preview` reject this mode.
- `privacyMode: "confidential_compute"`: TEE-assisted AI generation mode. Saved chat/history still use encrypted v2 envelopes, async prompt results can be encrypted with `resultEncryption`, and plaintext prompt processing is limited to the documented server-side confidential-compute path. This mode must not be described as pure E2EE.
- `privacyMode: "legacy_plaintext"`: legacy non-v2 chat behavior.

## Prompt Flow

When encrypted chat v2 is enabled:

- `/pii/preview` stays stateless and uses client-supplied `chatPiiParameters`.
- `/pii/preview` and `/prompt` require an explicit `privacyMode`.
- `/pii/preview` and `/prompt` reject `privacyMode: "e2ee_private_archive"` because that would require plaintext to leave the client.
- `/prompt` accepts encrypted-v2 AI generation only with `privacyMode: "confidential_compute"` and rejects persisted plaintext chat writes unless `noSave: true`.
- encrypted async prompt responses require `resultEncryption`.
- completed async results can include `encryptedResult`, encrypted to the client-provided one-time result key.

These checks prevent the normal prompt path from rehydrating or writing plaintext legacy chat documents for encrypted-chat-v2 users.

## Plaintext Exposure Review

Mitigated for v2:

- Pinata chat content storage: v2 routes store encrypted envelopes only.
- Pinata history title storage: v2 routes store encrypted title envelopes only.
- server cache: v2 cached documents are opaque encrypted envelopes.
- export: export returns encrypted envelopes and uses `Cache-Control: no-store`.
- prompt persistence: encrypted-chat-v2 prompt requests require `noSave: true`.
- strict E2EE prompt transport: `/prompt` and `/pii/preview` reject `e2ee_private_archive`.

Still applicable outside v2:

- Legacy `/chat` and `/chat-history` documents can contain plaintext.
- PII preview and provider-bound prompts in `confidential_compute` mode necessarily contain plaintext before redaction inside the server process.
- Debug logs must continue to avoid raw prompt or document logging.

## Verification

Automated coverage:

- `tests/test_encrypted_chat_v2.py`
- `tests/test_encrypted_chat_crypto.py`
- `tests/test_encrypted_chat_fixture_contract.py`

Manual/e2e coverage:

```bash
node scripts/generate_encrypted_chat_fixture.mjs
node scripts/test_encrypted_chat_e2e.mjs --skipBackend
node scripts/test_encrypted_chat_e2e.mjs --baseUrl http://127.0.0.1:5002 --expectPromptAccepted
```

Client implementations must use the same wallet identity, authenticated v2
routes, and encryption contract across devices. The repository-owned fixture
and E2E script verify that shared contract without requiring adjacent private
repositories.
