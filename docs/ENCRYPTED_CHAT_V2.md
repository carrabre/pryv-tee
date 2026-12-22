# Encrypted Chat V2

Encrypted chat v2 stores chat documents as client-encrypted envelopes. The server validates structure, stores opaque envelopes, and returns opaque envelopes for read/export. It does not decrypt v2 chat contents. Prompts are another matter: the server reads them while it redacts them (see [the boundary](#e2ee-boundary-and-product-modes)).

The [API reference](PRYV_TEE_API.md#encrypted-chats-and-account-keys-wallet) lists the fields and the wallet action of every route.

## Endpoints

- `PUT /v2/chat`: stores one encrypted chat document.
- `GET /v2/chat`: returns one encrypted chat document.
- `PUT /v2/chat-history`: stores encrypted chat history metadata.
- `GET /v2/chat-history`: returns encrypted chat history metadata.
- `GET /v2/chat-export` and `GET /v2/chat/export`: returns an export bundle containing encrypted history plus encrypted chat documents. With `inventory=indexed&limit=N` it pages (cursor `nextCursor`, history on the first page, 409 `EXPORT_CHANGED` if the account changed between pages), reading one paginated listing of the account's chat versions per page instead of two listings per chat.
- `POST /v2/chat-mode/activate`: marks the user as encrypted-chat-v2 enabled.
- `GET /v2/account-keys`, `PUT /v2/account-keys` and `POST /v2/storage-epoch`: account-key manifest and storage-epoch transitions. See [Account keys](#account-keys).
- `DELETE /v2/chat` (`{userId, chatId}`) and `DELETE /v2/chats` (`{userId}`): delete one chat's versions, or every chat and history version, and keep the account-key manifest. Verified-only releases keep these routes, since they carry no content and are not legacy `/chat*` routes.

All routes need a [wallet signature](PRYV_TEE_API.md#signing-a-request-with-a-wallet) with an action of their own. API keys are refused (`403 WALLET_AUTH_REQUIRED`).

- **Bound to the body.** Chat and history writes, activation, the older branch, pin and unpin routes, `account_keys_write`, the storage epoch transitions and the V2 deletes also sign the SHA-256 of the exact request body, so a signed request cannot be pointed at another chat or route.
- **Limits.** A signed text is at most 1 KiB, a nonce at most 64 characters of `[A-Za-z0-9-]`. An instance accepts 500 new nonces a second, a wallet 240 a minute and 1,200 in 11 minutes (`429 RATE_LIMITED`, with `Retry-After` and `retryAfter`). Nonces are recorded in SQLite under `PRYV_WALLET_AUTH_STATE_DIR`, shared by all workers of an instance.

## Account keys

The spec of record is `docs/ACCOUNT_KEYS.md` in pryv-chat-ui. It moves storage from wallet-derived wraps to an independent random account key. The server side lives in the "Account keys and storage epochs" region of `pinata.py`:

- Documents with `key_epoch` and `account_key_id` are in account format. Validators accept both formats.
- `PUT /v2/chat` and `PUT /v2/chat-history` take an optional `expectedRevision` and return 409 `REVISION_CONFLICT` on a stale or non-increasing revision. Without `expectedRevision` in the `legacy` epoch they keep the old unconditional replace. In `legacy` only the current version is kept. Once a migration starts, the server keeps three prior versions plus the newest wallet-format version as a last-resort copy. Rollback never restores it: the client converts current content back first.
- The per-user epoch (`legacy`, `migrating`, `committed`, `retired`) lives in an account-key manifest object in the encrypted history group, not in the user record, which other paths rewrite without locks. The manifest holds exactly one wrap, the recovery wrap. No wallet-derived key ever wraps the account key. After commit, wallet-format writes get 426 `UPGRADE_REQUIRED`, and before it a wallet-format write over an account-format version gets the same unless a rollback is under way (`rollback_pending`). A history that lists a chat still in wallet format gets 409 `LEGACY_CHAT_IN_HISTORY`. If the manifest cannot be read the server returns 503, never `legacy`. Rollback and retire never delete a current version: they return 409 `ROLLBACK_INCOMPLETE` or `RETIRE_INCOMPLETE` with the chat IDs to convert.
- Checks and writes run under a per-user `flock` in `PRYV_STORAGE_LOCK_DIR`, which covers all workers of one instance. Several instances serving one user need sticky routing.
- `GET /v2/chat?fresh=1` and `GET /v2/chat-history?fresh=1` bypass this process's caches. `GET /v2/chat` returns 502 `CHAT_ID_MISMATCH` if the stored document names another chat.
- **Deletion** of a chat, all chats or the account pages through every listing under the lock, deletes oldest first, lists again, and returns 503 while anything remains. Each pass stops per document on a failure and goes on with the others; retire and rollback attempt every delete, then verify.
  - Prompt job records of what is deleted go too. A request or prompt that began before the deletion ended can write nothing back (`409 DATA_DELETED`), in any worker of the instance.
  - Account deletion runs under one lock and deletes the manifest last. It also deletes API keys and every copy of the profile, and leaves billing alone ([account deletion guide](guides/ACCOUNT_DELETION_GUIDE.md)).
  - The older `DELETE /chat`, `/chats` and `/chat-history` never touch V2 objects, ignore `storage`, and return 409 `USE_V2_DELETE` for encrypted-only accounts.
  - `DELETE /v2/chats` with `scope: "plaintext"` cleans up plaintext chats, their history and every job record that is not marked `format=v2`, because older ones hold finished answers. Retire requires it (`RETIRE_INCOMPLETE` with `legacyPlaintext`). While a plaintext chat with messages has no encrypted version, it deletes nothing and answers `409 PLAINTEXT_NOT_CONVERTED` with those `chatIds`, so a chat the client could not read or list is never lost.
- A wallet-format write over an account-format version needs the rollback token whose hash `reopen` stored (`rollback_token_hash`). Documents are capped at 16 MiB (chat) and 8 MiB (history), exports at 5000 chats or 128 MiB (413). A failed user lookup returns 503 and never a default user; an account whose V2 flag was ever set, or that has a manifest, stays encrypted-only.

Tests: `tests/test_account_keys_storage.py` with the in-memory Pinata in `tests/pinata_fake.py`.

## What The Server Stores

The server expects these encrypted fields. It refuses a fixed list of names that would hold readable text, such as `text` or `prompt`, but not every unknown field, so a faulty client could still store something readable:

- chat key wrapping envelope: `encryption`
- encrypted message content: `messages[].content`
- optional encrypted summaries: `messages[].summary`
- optional encrypted placeholder map: `pii_parameters`
- encrypted history titles: `items[].title`
- for account-format documents, the plaintext `key_epoch` and `account_key_id` naming the account key
- per user, the account-key manifest: the account key wrapped by the recovery key only, plus the storage epoch

Each document version is a separate object with `revision` and `format` keyvalues. Validation happens in `pinata.validate_encrypted_chat_document` and `pinata.validate_encrypted_chat_history_document`. The validators require:

- `version` 2
- `xchacha20poly1305`
- 24-byte nonces
- authenticated ciphertext envelopes
- wrapped keys that decode to 48 bytes, which is a 32-byte key plus 16-byte auth tag
- `key_epoch` and `account_key_id` together or not at all, and a positive integer `revision` when present

## Client-Side Crypto Responsibilities

Encryption, decryption, key generation, key wrapping, and plaintext export rendering are client responsibilities.

The shared fixture helper in `scripts/encrypted_chat_fixture_common.mjs` documents the expected client-side scheme:

- generate a random 32-byte chat key
- derive a user wrap key from a wallet-owned secret using HKDF-SHA256
- wrap the chat key with XChaCha20-Poly1305
- encrypt message bodies, summaries, history titles, and PII maps with XChaCha20-Poly1305
- decrypt only on the client after unwrapping the chat key

After a migration to account keys, a random 32-byte account key replaces the wallet-derived wrap key. Its envelopes also bind the chat ID, message ID, role and field name. The server never receives the chat key, the user wrap key, the account key or a recovery key.

## Signing

Every server operation is bound to a wallet-auth action of its own, listed above. An export needs `chat_export`, so it cannot reuse the signature of a normal read, and writes also sign their body.

## E2EE Boundary And Product Modes

Strict E2EE means the backend, Next server, Pinata, logs, caches, analytics, and AI providers never receive plaintext chat history or prompt contents. The only decryptors are user-controlled clients or explicitly authorized recipient devices/keys.

Encrypted chat v2 storage meets that boundary for saved chats of accounts on [account keys](#account-keys). With the older wallet-derived key it depends on the wallet: a provider of in-app wallets can repeat the signature from which that key is made. The routes themselves only store and return opaque encrypted envelopes. Server-side AI generation does not satisfy strict E2EE because the model prompt must be readable by the server-side prompt path.

Product modes are therefore split explicitly:

- `privacyMode: "e2ee_private_archive"`: true E2EE private archive mode. Clients may store/sync encrypted blobs through `/v2/chat` and `/v2/chat-history`, but `/prompt` and `/pii/preview` reject this mode.
- `privacyMode: "confidential_compute"`: TEE-assisted AI generation mode. Saved chat/history still use encrypted v2 envelopes, async prompt results can be encrypted with `resultEncryption`, and plaintext prompt processing is limited to the documented server-side confidential-compute path. This mode must not be described as pure E2EE.
- `privacyMode: "legacy_plaintext"`: legacy non-v2 chat behavior.

## Prompt Flow

The [API reference](PRYV_TEE_API.md#preview-and-send-a-prompt) has a complete example. For an account with encrypted chats:

- **Say what the server may do.** `/pii/preview` and `/prompt` require an explicit `privacyMode`. Only `confidential_compute` is accepted. `e2ee_private_archive` is refused, because the prompt would have to leave the client in readable form.
- **Nothing is stored in readable form.** `/prompt` requires `noSave: true`; the client stores the chat itself through `/v2/chat`. An asynchronous prompt requires `resultEncryption`, and its answer comes back as `encryptedResult`, encrypted to that one-time key.
- **Preview first.** `/pii/preview` stores nothing. Send its `draftDigest` as `previewDigest` and its `previewReceipt`, both unchanged. The server builds the redacted request again and compares model, reasoning, content, tools, links and context. A difference is `409 PREVIEW_DIGEST_MISMATCH`.
- **Labels of earlier turns.** Pass `chatPiiParameters` on both calls, so that new values do not get a label that is already taken. A client that wants to keep the old values to itself sends each label as its own value (`{"<PERSON_1>": "<PERSON_1>"}`).
- **Media.** A preview leaves out pictures, PDFs and tables unless redacted media is requested. Do not let a user approve what they were not shown. Video cannot be previewed and is refused.

What the check proves: the digest proves that the request is the one that was previewed, and the receipt that this server made the preview for this user, chat and message within the last 10 minutes. Neither proves that a person looked at it. A receipt can be used again for the identical request until it expires, so keep sending a request id of your own.

A client that requires attestation uses the [sealed channel](SEALED_INFERENCE.md) and must stop **before** it sends content if `/.well-known/pryv-capabilities` or the attestation itself says that the channel is not there. A strict TLS profile is no attestation.

## Plaintext Exposure Review

Mitigated for v2:

- Pinata chat content storage: v2 routes store encrypted envelopes only.
- Pinata history title storage: v2 routes store encrypted title envelopes only.
- server cache: v2 cached documents are opaque encrypted envelopes.
- export: export returns encrypted envelopes and uses `Cache-Control: no-store`.
- prompt persistence: encrypted-chat-v2 prompt requests require `noSave: true`.
- strict E2EE prompt transport: `/prompt` and `/pii/preview` reject `e2ee_private_archive`.

Still applicable outside v2:

- Older `/chat` and `/chat-history` documents are readable JSON.
- PII preview and provider-bound prompts in `confidential_compute` mode necessarily contain plaintext before redaction inside the server process.
- The app writes no log of its own ([Metadata privacy](METADATA_PRIVACY.md#addresses-and-logs)). A change must not add prompts or documents to one.

## Verification

Automated coverage:

- `tests/test_encrypted_chat_v2.py`
- `tests/test_encrypted_chat_crypto.py`
- `tests/test_encrypted_chat_fixture_contract.py`

The shared fixture, without a server:

```bash
node scripts/generate_encrypted_chat_fixture.mjs
node scripts/test_encrypted_chat_e2e.mjs --skipBackend
```

The script's other mode, against a running server (`--baseUrl`), does not sign request bodies yet, so the server refuses its first write with `403 BODY_MISMATCH`.

Client implementations must use the same wallet identity, authenticated v2
routes, and encryption contract across devices. The fixture and the script
verify that contract without the client repositories.

## Offline archive migration rehearsal

A signed `GET /v2/chat-export?userId=…&inventory=indexed` enumerates the current history and reads every listed chat by CID. It validates the documents and looks up each live file reference again with the pointer caches bypassed. Missing, repeated, malformed or changed indexed records prevent a successful export. Clients must check for `pryv.indexed_encrypted_chat_export.v1` in the returned format. Older servers may ignore the query option and return a partial export. The inventory covers the entries in that history. It provides no atomic write fence, enumeration of unindexed blobs, or protection against a storage operator serving an earlier complete generation.

The reference tool runs on a client machine with Node and the locked dependencies from `npm ci --prefix mpp-gateway`. Preparation needs the account's 32-byte storage key. That is the V2 wrap key exported locally by an authorized client or, for an account on account keys, the account key. Supply the account's expected 64-character user hash independently. Keep the offline recovery file separate from the archive.

```sh
# Generate the recovery credential once in a fresh private location.
(umask 077; set -C; openssl rand 32 > "$RECOVERY_KEY_FILE")
node scripts/archive_v3.mjs prepare "$USER_HASH" indexed-export.json archive-v3.json "$RECOVERY_KEY_FILE" "$STORAGE_KEY_FILE"
# On a fresh profile or separate device, with only the archive and the recovery credential:
node scripts/archive_v3.mjs restore "$USER_HASH" archive-v3.json restored-plaintext.json "$RECOVERY_KEY_FILE"
```

For an account on account keys, derive the storage key from the signed `GET /v2/account-keys` response and the account recovery key the app showed as 64 hex characters. Run the export after the migration commits. The tool refuses an export that mixes wallet-format and account-format documents.

```sh
(umask 077; set -C; printf %s "$ACCOUNT_RECOVERY_HEX" | xxd -r -p > "$ACCOUNT_RECOVERY_FILE")
node scripts/archive_v3.mjs account-key "$USER_HASH" account-keys.json "$STORAGE_KEY_FILE" "$ACCOUNT_RECOVERY_FILE"
```

All key files contain 32 raw bytes. Preparation authenticates the V2 envelopes, generates a fresh 256-bit root for this offline generation and fresh document keys, and verifies the restored archive before publishing its output. Restore creates a new owner-readable plaintext file. Both commands refuse to replace an existing output. The tool operates entirely offline and preserves the source export.

The draft V3 container seals the root with the recovery credential and the ordered document index with the root. The encrypted index contains the source CIDs, document IDs, revisions and document keys. Each document encrypts its complete JSON body, including message IDs, field names, titles, branch metadata and PII mappings in the same authenticated record. Every seal uses XChaCha20-Poly1305 and a fresh random 24-byte nonce. The outer envelope uses unpadded base64url.

Associated data is the UTF-8 encoding of the compact JSON array `["pryv.archive",3,"xchacha20poly1305",account,generation,epoch,purpose]`. The purposes are `recovery-root`, `document-index`, and `document`. Document associated data appends `kind,id,revision`. Generation is a random 16-byte lowercase hex ID. This offline format supports epoch 1. The trusted client supplies the expected account and checks the recovered index against every document. Detecting rollback of an entire valid generation requires an independently trusted checkpoint.

The synthetic interoperability vector is in `test_data/archive_v3_recovery.json`. The fixture's recovery key is public test material. `test_data/account_keys_v1_vectors.json` is an unchanged copy of the pryv-chat-ui account-key vectors, used to test the account-key path. The V3 container stays an offline format. Live storage stays V2 documents, and moving it off wallet-derived keys is the account-key migration described above. That migration provides a manifest epoch pointer, a server-enforced minimum writer, enrollment of a second device with the recovery key and recovery from the recovery key alone.
