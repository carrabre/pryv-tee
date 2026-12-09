# Architecture

Pryv TEE is a Flask application with optional payment, storage, model-provider,
Apple subscription, MCP, MPP, and Nitro Enclave adapters.

## Request flow

1. The HTTP layer validates request shape, origin, authentication, and size.
2. Text and supported attachments pass through the PII-redaction pipeline,
   unless the client skips it (see below).
3. The provider adapter sends the prepared request to the configured model
   provider.
4. Billing and storage adapters persist state when explicitly configured.

Clients can ask to skip redaction for a request with `skipPiiRedaction`, for
all content or per type. `noPiiRedaction` is an alias for it on the public
chat-completions API and agent commands; on `/prompt` it skips only text and CSV
redaction. Skipped content reaches the provider unredacted, though images and
PDFs still lose most of their metadata (see the
[metadata privacy notes](METADATA_PRIVACY.md)), so keep these flags away from
untrusted callers.

## Trust boundaries

- The Flask process handles unredacted request data and is trusted.
- Model providers receive redacted payloads unless redaction was skipped,
  subject to the limitations in the [metadata privacy notes](METADATA_PRIVACY.md).
- Storage and billing services are optional external systems and require
  operator-supplied credentials.
- `mpp-gateway/` is a separate Node.js process. Its internal calls use a shared
  secret and replay-resistant request metadata.
- Nitro deployment inputs are operator supplied. Apple's public root CA
  certificates are included under `apple-secrets/root_certs/`.

## Local defaults

The container image runs Gunicorn bound to `127.0.0.1:5000`. Provider, billing,
storage, and Apple integrations stay inactive until their credentials are
configured.

See [configuration](CONFIGURATION.md), [deployment](NITRO_DEPLOYMENT.md), and
[security policy](../SECURITY.md).
