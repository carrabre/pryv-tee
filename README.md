# Pryv TEE

Pryv TEE is a self-hosted Flask backend for privacy-aware AI applications. It provides wallet and API-key authentication, text and media PII redaction, streaming model access, encrypted chat storage, subscription billing, an MCP sidecar, and an optional payment gateway.

The production deployment path targets AWS Nitro Enclaves, but the repository can also run locally for development and testing.

> [!IMPORTANT]
> This project handles authentication, payments, and sensitive user data. It
> has not received an independent security audit. Review the
> [security policy](SECURITY.md), [security model](docs/PRIVATE_AGENT_SECURITY.md),
> and [privacy limitations](docs/METADATA_PRIVACY.md) before exposing it to
> untrusted traffic.

## What is included

- OpenAI-compatible chat and model endpoints
- OpenAI, xAI, Anthropic, and Gemini provider adapters
- Text, image, PDF, CSV, and video PII processing
- Wallet signatures, API keys, rate limits, and prepaid credit accounting
- Stripe subscriptions and Apple in-app purchase verification
- Pinata-backed persistence and encrypted chat v2 envelopes
- MCP and machine-payment sidecars
- Nitro enclave TLS with hybrid X25519MLKEM768 key exchange and optional ML-DSA-65 release-manifest co-signing
- Offline V2 archive migration and V3 recovery rehearsal

```mermaid
flowchart LR
    C["Web, mobile, and MCP clients"] --> A["Flask API"]
    A --> P["PII preview and redaction"]
    P --> M["Model providers"]
    A --> S["Pinata storage"]
    A --> B["Stripe and Apple billing"]
    A --> N["Optional MCP and payment gateways"]
```

## Requirements

- Python 3.12
- Tesseract OCR
- A spaCy English model
- Node.js 20 or newer for `mpp-gateway/`
- Provider and infrastructure credentials for the features you enable

On macOS, install the native OCR dependency with `brew install tesseract`. Debian and Ubuntu users can install `tesseract-ocr` with `apt`.

## Quick start

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env
python -m flask --app wsgi run --host 127.0.0.1 --port 5000
```

Populate `.env` for the integrations you intend to use. At minimum, production deployments should set unique values for `WALLET_HASH_SALT`, `PII_APPROVAL_HMAC_SECRET`, `API_KEY_INDEX_PEPPER`, and the applicable internal shared secrets. Never commit `.env` or private key material.

The health endpoint is available at `GET /health/presidio`. Features backed by model providers, Pinata, Stripe, or Apple remain unavailable until their credentials are configured.

For a containerized local run:

```bash
cp .env.example .env
docker compose up --build
```

## Development

Run the complete Python test suite:

```bash
python -m pytest -q
```

Check the Node gateway:

```bash
cd mpp-gateway
npm ci
npm audit --omit=dev
node --check src/server.mjs
```

Additional commands are available through `make help`. See [CONTRIBUTING.md](CONTRIBUTING.md) for the contribution workflow.

## Documentation

- [Documentation index](docs/README.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Configuration](docs/CONFIGURATION.md)
- [Route overview](docs/PRYV_TEE_API.md)
- [Public API reference](docs/PUBLIC_API_README.md)
- [MCP sidecar](docs/MCP_REMOTE_SIDECAR.md)
- [AWS Nitro deployment](docs/NITRO_DEPLOYMENT.md)
- [Encrypted chat v2](docs/ENCRYPTED_CHAT_V2.md)
- [Test suite](docs/tests/README.md)
- [Support](SUPPORT.md)
- [Third-party notices](THIRD_PARTY_NOTICES.md)
- [Changelog](CHANGELOG.md)

## Security and privacy

PII redaction reduces exposure; it is not a guarantee that sensitive data can never reach an upstream provider or persistence layer. Deployment choices, provider behavior, recognizer coverage, and application-level storage all affect the final privacy boundary. Clients can skip redaction for a request; see the [architecture notes](docs/ARCHITECTURE.md).

Please report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). Do not include secrets, customer data, or exploitable details in public issues.

## License

Licensed under the [MIT License](LICENSE). The license does not grant rights to project names, logos, or trademarks; see [TRADEMARKS.md](TRADEMARKS.md).
