# Architecture

What the parts are, how a prompt travels through them, and who is trusted with what.

## Parts

| Part | What it does | Where it runs in production |
| --- | --- | --- |
| Flask app (`app.py` and its modules) | Sign-in, redaction, prompts, storage, billing | Two Gunicorn workers inside the enclave |
| Sealed channel (`sealed_channel.py`, `sealed_inference.py`) | Decrypts requests that only an attested enclave can open | In every worker |
| Media parsers (`media_decoder.py`, Tesseract, ExifTool, FFmpeg) | Open pictures, PDFs and videos, one process for each file. The app gets only pixels and words | Inside the enclave, as users of their own, in a sandbox without network |
| Enclave start-up (`scripts/nitro/`) | Gets the secret bundle, checks TLS, supervises the app | Inside the enclave |
| Parent host | Passes encrypted bytes between the network and the enclave, and forwards outgoing connections | An EC2 instance that must not see plaintext |
| MCP sidecar (`pryv_mcp/`), payment gateway (`mpp-gateway/`) | Other ways to use the backend | Nowhere: the enclave deployment disables both |

Outside services: OpenAI, Anthropic, Google and xAI (answers), Pinata (storage), Stripe and Apple (payments), Clerk (sign-in of the mobile app), AWS (enclave, keys), and an Ethereum RPC server (contract wallets).

## How a prompt travels

1. **Arrival.** The connection ends inside the enclave. Before anything else, size, speed and shape of the request are checked, then the signature and the plan.
2. **Redaction.** Text, earlier messages, tables, pictures, PDFs and links go through one builder (`_build_redacted_payload`). The result is what the user sees in the preview and what the model gets.
3. **Approval.** For encrypted chats, `/prompt` accepts only a request that was previewed and is unchanged.
4. **The model.** The provider's client sends the redacted request. It can reach only that provider's host.
5. **The answer.** The original values are put back, except inside link and picture addresses.
6. **Storage.** Encrypted chats are stored by the client as ciphertext. Older plaintext chats are stored by the server as readable JSON.

If redaction, a signature check or storage cannot do its job, the request stops with an error. No setting sends the original instead. A client can choose which types are hidden, and can leave faces visible.

## Who is trusted with what

| Party | Sees or controls | Protected by |
| --- | --- | --- |
| The app in the enclave | Everything in a request, in plaintext, while it runs | The image is measured, and secrets are released only to that measurement. Clients of the sealed channel check it themselves |
| A crafted picture, PDF or video | The process that opens it, and what the app is told about that one file | [The sandbox](SEALED_INFERENCE.md#media-parsers). It keeps the app's keys, memory, files and network, and other files, out of reach |
| The parent host and its operator | Encrypted traffic, its size and time, the addresses of clients. Can stop the service, and answers for the host name | TLS inside the enclave, [the pin of its key](NITRO_DEPLOYMENT.md#2-store-the-enclave-secret-bundle), the sealed channel |
| Whoever approves a release | Which code gets the secrets | Two signatures, KMS key policy, signed release policy |
| Model providers | Redacted requests, which can still contain [values that were missed](TEXT_PII_REDACTION_README.md#often-missed) | Redaction and the preview |
| Pinata | Ciphertext of encrypted chats, readable older chats, account and billing records. Can delete or withhold data | Encryption on the client. The server compares revisions |
| Stripe and Apple | Who pays | Signed events, checked against a live answer |
| Clerk | Signs in users of the mobile app. Whoever controls Clerk, or a user's account there, can enrol a device and act as that user | Cannot decrypt encrypted chats |
| The RPC server | Says which addresses are contract wallets and whether their signatures are valid. Whoever controls it can sign in as any user | Cannot decrypt encrypted chats. Used only if `RPC_URL` is set. Run your own, or choose one that you trust with every account |

**Limits to know**

- OpenCV looks at the raw pixels of pictures in the app's own process. The programs that open files do not run there. See [Media parsers](SEALED_INFERENCE.md#media-parsers).
- Clients that do not use the sealed channel rely on TLS, not on attestation. A server can also check the pin of the enclave's key. Browsers and phones cannot, so without the sealed channel they trust the parent host not to pose as the enclave.
- Wallet, WebPKI and AWS attestation signatures are classical, not post-quantum.
- This version of the enclave deployment has been tested with stand-ins only, not on real Nitro hardware.

## Processes and state

A worker process has 32 request threads and its own copy of the text models. The workers of one instance share, through files that never leave the enclave's memory: used nonces, rate limits, previews that wait for approval, storage locks and the sealing key. Several instances that serve the same users need sticky routing, because the locks work within one instance.

Everything lasting is at Pinata. A restart of the enclave loses running requests and open previews, and makes a new sealing key.

## Safe local default

The default configuration listens on loopback, uses local addresses and has no credentials. Outside services stay off until you configure them.

## Read on

[API reference](PRYV_TEE_API.md) · [Configuration](CONFIGURATION.md) · [Deployment](NITRO_DEPLOYMENT.md) · [Metadata privacy](METADATA_PRIVACY.md) · [Security policy](../SECURITY.md)
