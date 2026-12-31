# Pryv TEE

Pryv TEE is a self-hosted Flask backend for privacy-aware AI applications. It hides personal data in prompts, pictures, PDFs and tables before a model provider sees them, puts it back into the answers, and handles sign-in, encrypted chat storage, subscriptions and a paid developer API.

> [!TIP]
> **Want to try it first?** [Ask GPT or Grok in the hosted version](https://www.pryv.ai/tools/ai-chat-no-sign-up), free and without an account. You see what is hidden before anything is sent. [Plans](https://www.pryv.ai/hosted) with all models, web search, photos and PDFs start at $10 a month.
>
> **For teams** — [Compare self-hosting with a dedicated instance](https://www.pryv.ai/enterprise?utm_source=github&utm_medium=referral&utm_campaign=pryv_tee#compare-plans) or [review the $500 reservation](https://www.pryv.ai/enterprise?utm_source=github&utm_medium=referral&utm_campaign=pryv_tee#reserve). It’s fully refundable before launch. The reservation gives no immediate access. We haven’t set a launch date or ongoing price.

Production runs in an [AWS Nitro Enclave](docs/NITRO_DEPLOYMENT.md). For development it runs on your computer.

> [!IMPORTANT]
> This project handles sign-in, payments and sensitive data. It has not received an independent security audit. The hosted version has run in an AWS Nitro Enclave since December 28, 2026. Redaction misses some values ([measured rates](docs/TEXT_PII_REDACTION_README.md#measured-accuracy)). Read the [security policy](SECURITY.md) and the [architecture](docs/ARCHITECTURE.md) before you expose it to untrusted traffic.

## What is included

- Redaction of [text and tables](docs/TEXT_PII_REDACTION_README.md), [pictures](docs/IMAGE_PII_REDACTION_README.md) and [PDFs](docs/PDF_PII_REDACTION_README.md), with a preview before anything is sent. Video works only on the older `/prompt` route and has no preview
- Models of OpenAI, Anthropic, Google and xAI
- A [paid API](docs/PUBLIC_API_README.md) with OpenAI-style chat requests. It supports part of the OpenAI API, without function calling
- Sign-in with wallet signatures, and with Clerk for the mobile app
- [Encrypted chats](docs/ENCRYPTED_CHAT_V2.md), stored at Pinata or on [a server of your own](storage/cloudflare/README.md), with an offline archive tool
- An attested, post-quantum [sealed channel](docs/SEALED_INFERENCE.md) between client and enclave
- Stripe subscriptions, Apple in-app purchases and prepaid credits
- A build with two signatures (one of them ML-DSA-65) and TLS with hybrid X25519MLKEM768 key exchange for incoming and, in strict releases, all outgoing app connections, with [named exceptions](docs/NITRO_DEPLOYMENT.md#outgoing-connections)
- An [MCP sidecar](docs/MCP_REMOTE_SIDECAR.md) and a [machine-payment gateway](docs/MPP_README.md). The enclave deployment disables both, and the gateway is [not ready for real payments](docs/MPP_README.md#not-ready-for-real-payments)

```mermaid
flowchart LR
    C["Web and mobile clients"] --> A["Flask app"]
    D["Developer programs"] --> A
    A --> P["Preview and redaction"]
    P --> M["Model providers"]
    A --> S["Pinata or your own storage"]
    A --> B["Stripe and Apple"]
```

## Try it without any accounts

The local server needs no keys: storage is in memory, every wallet has a plan, and a stub answers prompts.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt -r requirements-dev.txt
python scripts/dev/sealed_local_server.py --stub-providers
```

It listens on `http://127.0.0.1:8787` and prints what a client needs to know. The [API reference](docs/PRYV_TEE_API.md#preview-and-send-a-prompt) has a script that signs in, previews and sends a prompt.

## Requirements

- Python 3.12. `requirements.txt` also installs the spaCy English model
- The models that read pictures and PDFs, 105 MB. `python pii_model_files.py --pictures` downloads and checks them. The server does not start without them
- ExifTool, for pictures. Without it every request with a picture fails with `METADATA_SCRUB_FAILED`, although the health check looks fine
- FFmpeg, only for video
- About 1 GB for the [local text models](docs/TEXT_PII_REDACTION_README.md#the-local-text-models). `python pii_model_files.py` downloads and checks these and the ones for pictures. The server also works without them, but then misses about one private value in four in ordinary chat text. An enclave release always has them
- Node.js 20 or newer for `mpp-gateway/` and the archive tool

On macOS: `brew install exiftool ffmpeg`. On Debian and Ubuntu: `sudo apt install libimage-exiftool-perl ffmpeg`.

## Run the server itself

```bash
cp .env.example .env
python pii_model_files.py                    # once, about 1 GB. With --pictures only the 105 MB that it needs to start
python -m flask --app wsgi run --host 127.0.0.1 --port 5001
```

Port 5000 is taken by AirPlay on macOS. `GET /health/presidio` answers `200` once redaction works.

Fill in `.env` for the parts you need:

| To use | Set |
| --- | --- |
| Sign-in and previews | `WALLET_HASH_SALT`, `PII_APPROVAL_HMAC_SECRET`, `API_KEY_INDEX_PEPPER`: random values |
| Chats and accounts | `PNT_JWT` and `PNT_GATEWAY_HOST` of a Pinata account |
| Prompts | The key of at least one provider, and a plan: Stripe's keys and price ids, and `PLAN_MAX_USD_SPENT_BASIC` and `_PRO` above 0 |

[Configuration](docs/CONFIGURATION.md) lists every setting, its default and how the enclave gets it. Production and enclave mode do not start without the five settings named there. Never commit `.env` or private keys.

In a container, with the same `.env` and the models that the step above put into `pii-models/`:

```bash
docker compose up --build
```

## Development

```bash
python -m pytest -q            # the whole suite
python scripts/check_docs.py   # links between documents
make help                      # further commands
```

The payment gateway has tests of its own:

```bash
cd mpp-gateway
npm ci
node --test test/start.test.mjs
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [test guide](docs/tests/README.md).

## Documentation

The [documentation index](docs/README.md) lists every document. Good places to start:

- [Architecture](docs/ARCHITECTURE.md)
- [API reference](docs/PRYV_TEE_API.md) and [public API](docs/PUBLIC_API_README.md)
- [Configuration](docs/CONFIGURATION.md)
- [Deployment in an enclave](docs/NITRO_DEPLOYMENT.md)
- [Changelog](CHANGELOG.md)

## Security and privacy

Redaction reduces exposure; it does not guarantee that personal data can never reach a provider or storage. If it cannot run, a request fails instead of being sent as it is. A client can choose which types of data are hidden, and can leave faces visible, but cannot switch redaction off.

Please report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). Do not include secrets, customer data or exploitable details in public issues. [SUPPORT.md](SUPPORT.md) says what to expect.

## License

Licensed under the [MIT License](LICENSE). The license does not grant rights to project names, logos or trademarks; see [TRADEMARKS.md](TRADEMARKS.md). Dependencies are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
