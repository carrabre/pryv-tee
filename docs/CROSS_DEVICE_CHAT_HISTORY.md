# Cross-Device Chat History

Desktop and mobile share chat history through wallet-derived identity and encrypted v2 storage. They do not share a browser session.

## Required Setup

- Web `pryv-chat-ui` and mobile `pryv-app` must use the same Thirdweb in-app wallet project.
- Web and mobile must point at the same TEE backend, for example `https://api.pryv.ai`.
- The user must sign into both clients with the same wallet.

## Runtime Flow

1. The client signs a `Pryv TEE | action=user_hash | ...` message.
2. `GET /user-hash` returns the stable 64-character `userHash` for that wallet.
3. The client derives the encrypted-chat wrap key by asking the wallet to sign:

   ```text
   Pryv encrypted chat key v1
   wallet=<lowercase-wallet-address>
   userHash=<64-hex-userHash>
   ```

4. Chat history metadata is read and written through `GET/PUT /v2/chat-history`.
5. Individual chats are read and written through `GET/PUT /v2/chat`.
6. `/v2/chat-mode/activate` marks the user as encrypted-chat-v2 enabled after migration or first encrypted write.

The TEE stores only opaque encrypted envelopes for v2 history titles, messages, summaries, and PII maps. It validates envelope shape but does not decrypt chat contents.

## Client Responsibilities

- `pryv-chat-ui` uses Next.js BFF routes under `/api/tee/v2/*`.
- `pryv-app` talks directly to the TEE URL configured by `EXPO_PUBLIC_TEE_ENCLAVE_URL`.
- Both clients must use the same wallet and `userHash` so the deterministic wallet signature challenge produces the same wrap key.
- Legacy `/chat` and `/chat-history` data can be migrated, but once encrypted v2 is active, legacy reads are rejected by the TEE.

## Non-Production Mobile Workspace

The `pryv-chat-ui/mobile` workspace is a WebView/dev companion for the web app. It is not the standalone native account-history sync implementation. Production mobile sync lives in the sibling `pryv-app` repo.

## Verification

```bash
python scripts/audit_encrypted_chat_clients.py --strict
node scripts/test_encrypted_chat_e2e.mjs --skipBackend
node scripts/test_encrypted_chat_e2e.mjs --baseUrl https://api.pryv.ai
```

For live product verification:

1. Create or update a chat on desktop with wallet A.
2. Open `pryv-app`, sign in with wallet A, and confirm the chat appears.
3. Reply on mobile, reload desktop, and confirm the updated transcript appears.
4. Sign in with wallet B and confirm wallet A history cannot be read or decrypted.
