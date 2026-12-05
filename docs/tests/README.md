# Test suite

The repository contains more than 200 automated tests. They are designed to run without live provider, billing, or storage credentials.

## Coverage areas

- Authentication and account state: `test_account_status_routes.py`, `test_secure_openai_client.py`, and `test_runtime_logging.py`
- Apple and Stripe billing: `test_apple_iap_verify.py`, `test_stripe_price_details.py`, and `test_pinata_subscription_persistence.py`
- Chat and job persistence: `test_chat_branching_and_prompt_stream.py`, `test_chat_pinata_groups.py`, and `test_prompt_job_recovery_contract.py`
- Encrypted chat: `test_encrypted_chat_crypto.py`, `test_encrypted_chat_fixture_contract.py`, and `test_encrypted_chat_v2.py`
- PII behavior: `test_pii_model_redaction.py`, `test_pii_preview.py`, `test_pii_preview_image_timing.py`, `test_pii_redact_api.py`, and `test_pii_redaction.py`
- MCP and payment internals: `test_mcp_internal_routes.py`, `test_mpp_internal_routes.py`, and `test_pryv_mcp_server.py`
- Nitro deployment helpers: `test_deploy_env_propagation.py`, `test_nitro_proxy_config.py`, `test_nitro_secret_bundle.py`, and `test_vsock_forwarder.py`
- Public API and rate behavior: `test_public_api_pinata_groups.py`, `test_reasoning_modes.py`, and `test_pii_draft_store.py`

## Running tests

```bash
python -m pytest -q
```

Run a focused file while developing:

```bash
python -m pytest tests/test_pii_preview.py -q
python -m pytest tests/test_apple_iap_verify.py -q
python -m pytest tests/test_pryv_mcp_server.py -q
```

Install the packages in `requirements.txt` and `requirements-dev.txt` first. Tesseract and a spaCy English model are needed to exercise the complete media-redaction runtime, though most unit tests isolate those dependencies.

Tests must use fakes, monkeypatching, temporary files, and synthetic identifiers. They must not call production endpoints or require secrets from a contributor's `.env`.
