# Pryv TEE Docs

This is the curated documentation index for the current codebase.

## Start here

- `docs/ARCHITECTURE.md`: components, request flow, and trust boundaries.
- `docs/CONFIGURATION.md`: safe local defaults and production configuration.
- `docs/NITRO_DEPLOYMENT.md`: direct AWS Nitro Enclaves deployment from scratch and repeat deploys.
- `deployment/nitro/README.md`: operator-focused AWS Nitro deployment README tied to the actual deployment assets and scripts.
- `docs/PRYV_TEE_API.md`: route-level API reference for the current server surface.
- `docs/PUBLIC_API_README.md`: public API keys, prepaid credits, and OpenAI-compatible endpoints.
- `../SUPPORT.md`: public support boundary.
- `../THIRD_PARTY_NOTICES.md`: dependency licensing overview.

## Frontend and client integration

- `docs/guides/FRONTEND_ACCOUNT_GUIDE.md`: canonical account, wallet-auth, chat, subscription, billing, and account-deletion flow for frontend clients.
- `docs/guides/TEMPO_WALLET_SETUP.md`: Tempo wallet adapter pattern for Pryv's existing EVM wallet-auth flow.
- `docs/guides/EXPO_MOBILE_AUTH_GUIDE.md`: current mobile wallet-auth contract.
- `docs/guides/EXPO_REACT_NATIVE_SUBSCRIPTIONS.md`: Expo mobile subscription flow.
- `docs/STRIPE_BILLING_FRONTEND.md`: Stripe checkout and portal integration.
- `docs/ENCRYPTED_CHAT_V2.md`: encrypted chat storage, export, signing, and plaintext exposure notes.

## Model and redaction behavior

- `docs/SUPPORTED_MODELS.md`: active model catalog and expectations.
- `docs/TEXT_PII_REDACTION_README.md`: text redaction behavior.
- `docs/IMAGE_PII_REDACTION_README.md`: image redaction behavior.
- `docs/PDF_PII_REDACTION_README.md`: PDF redaction behavior.
- `docs/OPENAI_INFERENCE_PII_README.md`: OpenAI-path privacy controls and caveats.
- `docs/PRIVATE_AGENT_SECURITY.md`: private MCP agent command security boundaries and proxy requirements.
- `docs/METADATA_PRIVACY.md`: transport and request metadata controls and caveats.

## Testing and operations

- `docs/tests/README.md`: current automated test surface.
- `docs/test_data/README.md`: tracked synthetic fixture policy.

## Security review

Read `SECURITY.md`, `docs/PRIVATE_AGENT_SECURITY.md`, and
`docs/METADATA_PRIVACY.md` before making privacy or TEE claims. The repository
has not received an independent security audit.

## Local development

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env
python -m flask --app wsgi run --host 127.0.0.1 --port 5000
```

If you work on image/PDF redaction, install Tesseract locally as well.
