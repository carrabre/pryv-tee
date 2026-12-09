# Configuration

Copy `.env.example` to an untracked `.env` file for local development, and fill
in only the integrations you use. Never commit an environment file, private
key, certificate, service-account document, database, or production export.

## Runtime

- The container image runs Gunicorn bound to `127.0.0.1:5000`. Inside a Nitro
  enclave, `scripts/nitro/enclave_bootstrap.py` also reads `APP_PORT` and
  `DOMAIN_NAME`.
- Allowed browser origins are fixed in `app.py` (`allowed_origins` and
  `allowed_origin_patterns`): local development ports plus `pryv.ai`,
  `pryv.xyz`, and `hostedapp.work` hosts. They are not read from the
  environment.
- `SYSTEM_PROMPT`, `TITLE_SYSTEM_PROMPT`, and `SUMMARY_SYSTEM_PROMPT` override
  the default prompts.
- `PII_TEXT_REDACTION_ENGINE` selects Presidio (the default) or the optional
  model-based text redactor, which needs `requirements-pii-model.txt`.

## Secrets

Generate unique, high-entropy values in a secret manager for every secret in
`.env.example`, and never reuse a value between environments. These are
separate trust domains and must use distinct values:

- wallet hashing (`WALLET_HASH_SALT`);
- user authentication;
- PII draft approval (`PII_APPROVAL_HMAC_SECRET`);
- API-key indexing (`API_KEY_INDEX_PEPPER`);
- MCP internal authentication (`MCP_INTERNAL_SHARED_SECRET`);
- MPP internal authentication (`MPP_INTERNAL_SHARED_SECRET`).

Provider, storage, payment, and Apple settings are optional. Configure only the
integrations you intend to operate.

## Public-client variables

Variables prefixed with `NEXT_PUBLIC_` or `EXPO_PUBLIC_` are public by design.
Never place a secret in one of these variables.
