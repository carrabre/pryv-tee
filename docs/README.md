# Pryv TEE Docs

This is the curated docs index for the current codebase. Legacy Marlin, minting, duplicate frontend-auth, and one-off troubleshooting guides were removed so the remaining docs map cleanly to active runtime paths.

## Start here

- `docs/root/README.md`: backend overview, architecture, auth, billing, jobs, deployment, and security caveats.
- `docs/NITRO_DEPLOYMENT.md`: direct AWS Nitro Enclaves deployment from scratch and repeat deploys.
- `deployment/nitro/README.md`: operator-focused AWS Nitro deployment README tied to the actual deployment assets and scripts.
- `docs/PRYV_TEE_API.md`: route-level API reference for the current server surface.
- `docs/PUBLIC_API_README.md`: public API keys, prepaid credits, and OpenAI-compatible endpoints.

## Frontend and client integration

- `docs/guides/FRONTEND_ACCOUNT_GUIDE.md`: canonical account, wallet-auth, chat, subscription, billing, and account-deletion flow for frontend clients.
- `docs/guides/TEMPO_WALLET_SETUP.md`: Tempo wallet adapter pattern for Pryv's existing EVM wallet-auth flow.
- `docs/guides/NEXTJS_SIGNIN_CONFIRMATION_FIX.md`: focused Next.js/TypeScript fix for frontend flows that treat successful `/user-hash` auth as an unconfirmed session.
- `docs/api/FRONTEND_API_GUIDE.md`: canonical frontend integration for the main app routes.
- `docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md`: provider mapping and Responses API behavior.
- `docs/guides/EXPO_MOBILE_AUTH_GUIDE.md`: current mobile wallet-auth contract.
- `docs/guides/EXPO_REACT_NATIVE_SUBSCRIPTIONS.md`: Expo mobile subscription flow.
- `docs/guides/APPLE_IAP_SERVER_INTEGRATION.md`: Apple IAP server-side integration notes.
- `docs/STRIPE_BILLING_FRONTEND.md`: Stripe checkout and portal integration.
- `docs/ENCRYPTED_CHAT_V2.md`: encrypted chat storage, export, signing, and plaintext exposure notes.
- `docs/CROSS_DEVICE_CHAT_HISTORY.md`: desktop/mobile chat-history sync contract and verification steps.

## Model and redaction behavior

- `docs/SUPPORTED_MODELS.md`: active model catalog and expectations.
- `docs/TEXT_PII_REDACTION_README.md`: text redaction behavior.
- `docs/IMAGE_PII_REDACTION_README.md`: image redaction behavior.
- `docs/PDF_PII_REDACTION_README.md`: PDF redaction behavior.
- `docs/OPENAI_INFERENCE_PII_README.md`: OpenAI-path privacy controls and caveats.
- `docs/PRIVATE_AGENT_SECURITY.md`: private MCP agent command security boundaries and proxy requirements.
- `docs/guides/WEB_SEARCH_GUIDE.md`: web-search behavior across supported providers.

## Testing and operations

- `docs/tests/README.md`: current automated test surface.
- `docs/test_data/README.md`: fixtures used by the redaction tests.
- `docs/guides/testing/RUN_PII_TESTS.md`: focused PII test workflow.
- `docs/guides/network-hardening-playbook.md`: current parent/proxy transport hardening notes.

## Security review

Before making strong privacy or TEE claims, read `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md`.

## Local development

```bash
python -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python -m spacy download en_core_web_lg
python run_local.py
```

If you work on image/PDF redaction, install Tesseract locally as well.
