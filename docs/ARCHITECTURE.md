# Architecture

Pryv TEE is a Flask application with optional payment, storage, model-provider,
Apple subscription, MCP, MPP, and Nitro Enclave adapters.

## Request flow

1. The HTTP layer validates request shape, origin, authentication, and size.
2. Text and supported attachments pass through the PII-redaction pipeline.
3. The provider adapter sends only the redacted request to the configured model
   provider.
4. Billing and storage adapters persist state when explicitly configured.

Redaction cannot be disabled by a client request. Text, PDF, image, and metadata
processing fail closed when their required tooling is unavailable.

## Trust boundaries

- The Flask process handles unredacted request data and is trusted.
- Model providers receive redacted payloads, subject to the limitations in the
  privacy documentation.
- Storage and billing services are optional external systems and require
  operator-supplied credentials.
- `mpp-gateway/` is a separate Node.js process. Its internal calls use a shared
  secret and replay-resistant request metadata.
- Nitro deployment inputs and Apple trust material are operator supplied and
  are not distributed in this repository.

## Safe local default

The default configuration binds to loopback, uses local URLs, and has no
provider, billing, storage, or production credentials. External integrations
remain inactive until the operator configures them explicitly.

See [configuration](CONFIGURATION.md), [deployment](NITRO_DEPLOYMENT.md), and
[security policy](../SECURITY.md).
