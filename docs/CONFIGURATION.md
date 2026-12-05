# Configuration

Copy `.env.example` to an untracked `.env` file for local development. The
example contains placeholders only. Never commit an environment file, private
key, certificate, service-account document, database, or production export.

## Core settings

| Variable | Purpose | Safe local default |
| --- | --- | --- |
| `PRYV_ENV` | Runtime class (`development` or `production`) | `development` |
| `BIND_ADDRESS` | Listen address | `127.0.0.1` |
| `PORT` | Flask port | `5001` |
| `DOMAIN_NAME` | Public hostname for an explicit deployment | `localhost` |
| `LOCAL_WEB_APP_URL` | Local redirect target | loopback |
| `PRYV_ALLOWED_REDIRECT_ORIGINS` | Exact redirect origins | local origins |
| `PRYV_ALLOWED_CORS_ORIGINS` | Exact browser origins | local origins |
| `LOG_LEVEL` | Application log level | `INFO` |

## Security-critical production settings

Production and enclave mode fail to start unless the critical secrets listed in
`.env.example` are supplied. Generate unique, high-entropy values in a secret
manager. Do not reuse values between environments.

The following are separate trust domains and should use distinct values:

- wallet hashing;
- user authentication;
- PII draft approval;
- API-key indexing;
- MCP internal authentication;
- MPP internal authentication.

Provider, storage, payment, and Apple settings are optional. Configure only the
integrations you intend to operate. Webhook signatures and Apple signed
transactions are always verified; client requests cannot disable PII
redaction.

## Public-client variables

Variables prefixed with `NEXT_PUBLIC_` or `EXPO_PUBLIC_` are public by design.
Never place a secret in one of these variables.
