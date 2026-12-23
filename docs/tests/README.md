# Tests

The suite has about 1,190 tests and runs without provider, billing or storage accounts: `tests/conftest.py` blocks every connection that leaves the computer.

## Run them

```bash
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

This takes three to five minutes. Two tests need Linux and are skipped elsewhere. The tests of pictures and PDFs need the picture models (`python pii_model_files.py --pictures`), Tesseract as a second reader, and ExifTool, those of the deployment guide OpenSSL 3.5, `jq` and `git`. One file is enough while you work:

```bash
python -m pytest tests/test_pii_preview.py -q
```

The Node and Go parts have their own:

```bash
cd mpp-gateway && npm ci && node --test test/start.test.mjs
cd scripts/pqtls && go test ./... && bash test_manifest_signatures.sh
node --test scripts/test_archive_v3.mjs
```

## What is covered

| Area | Files in `tests/` |
| --- | --- |
| Sign-in and signatures | `test_wallet_auth_messages.py`, `test_clerk_auth.py`, `test_account_status_routes.py`, `test_security_and_perf_hardening.py` |
| Redaction of text and tables | `test_pii_redaction.py`, `test_pii_restoration.py`, `test_csv_redaction.py`, `test_pii_local_model.py`, `test_pii_model_redaction.py`, `test_redaction_efficiency.py` |
| Redaction of pictures and PDFs | `test_image_redaction.py`, `test_pdf_redaction_security.py`, `test_pdf_redaction_deterministic.py`, `test_pii_preview_image_timing.py` |
| Crafted and damaged files | `test_media_decoder.py`, and inside the enclave image [`media_isolation.py`](../SEALED_INFERENCE.md#media-parsers) |
| Whole requests through the real detector | `test_redaction_requests.py`, `test_redaction_cannot_be_switched_off.py`, `test_provider_request_privacy.py` |
| Previews and drafts | `test_pii_preview.py`, `test_pii_draft_store.py` |
| Prompts and jobs | `test_prompt_job_recovery_contract.py`, `test_chat_branching_and_prompt_stream.py`, `test_reasoning_modes.py` |
| Encrypted chats and account keys | `test_encrypted_chat_v2.py`, `test_encrypted_chat_crypto.py`, `test_encrypted_chat_fixture_contract.py`, `test_account_keys_storage.py`, `test_archive_v3_vector.py` |
| Storage, deletion and shared files | `test_account_data.py`, `test_chat_pinata_groups.py`, `test_public_api_pinata_groups.py`, `test_pinata_sandbox_storage.py`, `test_state_files.py` |
| Billing | `test_billing_integrity.py`, `test_apple_iap_verify.py`, `test_pinata_subscription_persistence.py`, `test_stripe_price_details.py` |
| Public API | `test_openai_compatibility.py`, `test_pii_redact_api.py` |
| Sealed channel and release policy | `test_sealed_channel.py`, `test_sealed_policy.py` |
| Limits before sign-in | `test_request_limits.py` |
| Outgoing connections | `test_outbound_tls.py`, `test_secure_openai_client.py`, `test_nitro_proxy_config.py`, `test_http_connect_proxy_security.py`, `test_vsock_forwarder.py` |
| Build and deployment | `test_nitro_guide.py` (runs the commands of the [deployment guide](../NITRO_DEPLOYMENT.md) with stand-ins), and in a workflow of its own `enclave_boot.py` (runs them for real and starts the enclave in QEMU), `test_nitro_release_security.py`, `test_nitro_secret_bundle.py`, `test_deploy_env_propagation.py`, `test_enclave_requirements.py` |
| MCP and payment gateway | `test_pryv_mcp_server.py`, `test_pryv_mcp_access.py`, `test_mcp_internal_routes.py`, `test_mpp_internal_routes.py` |
| Logs and redirects | `test_runtime_logging.py`, `test_publication_security.py` |

**What no test covers:** real Nitro hardware, AWS's own services, and the real Pinata, Stripe, Apple, Clerk, RPC and model services. Before a release, follow [section 8 of the deployment guide](../NITRO_DEPLOYMENT.md#8-mandatory-post-cutover-work).

## Writing tests

Use fakes, temporary files and made-up identifiers. `tests/pinata_fake.py` is an in-memory stand-in for the storage service. A test must not need a secret from anybody's `.env`, and a fix needs a test that fails without it.
