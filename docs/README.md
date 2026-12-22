# Documentation

Every current document of this repository, in one line each.

## Start here

- [README](../README.md): what this is, a local server that needs no accounts, and how to run the real one.
- [Architecture](ARCHITECTURE.md): the parts, the way of a prompt, and who is trusted with what.
- [API reference](PRYV_TEE_API.md): every route, who may call it, limits, errors, the prompt stream, and what is stored.
- [Public API](PUBLIC_API_README.md): the paid `/v1/*` routes, keys and credits.
- [Configuration](CONFIGURATION.md): every setting with its default, and how the enclave gets it.

## Build a client

- [Account, billing and chat](guides/FRONTEND_ACCOUNT_GUIDE.md): a small TypeScript module for signed requests, sign-in, plans and older chats.
- [Account deletion](guides/ACCOUNT_DELETION_GUIDE.md): what is deleted, what stays, and what to tell the user.
- [Sign-in in a React Native app](guides/EXPO_MOBILE_AUTH_GUIDE.md): what differs on a phone, and how Clerk sign-in works.
- [Subscriptions in a mobile app](guides/EXPO_REACT_NATIVE_SUBSCRIPTIONS.md): Apple purchases, restore, and plans bought elsewhere.
- [Tempo wallet](guides/TEMPO_WALLET_SETUP.md): connects such a wallet to the client module.
- [Stripe billing](STRIPE_BILLING_FRONTEND.md): prices, checkout, portal and webhook.
- [Encrypted chat V2](ENCRYPTED_CHAT_V2.md): storage of encrypted chats, account keys, export and the offline archive.

## Redaction and models

- [Text, tables and links](TEXT_PII_REDACTION_README.md): what is hidden, measured accuracy, what is missed, options and optional models.
- [Pictures](IMAGE_PII_REDACTION_README.md) and [PDFs](PDF_PII_REDACTION_README.md): the same for files.
- [What a model provider receives](OPENAI_INFERENCE_PII_README.md): a short account for reviewers, with wording to use and to avoid.
- [Metadata privacy](METADATA_PRIVACY.md): what providers, storage, logs and the network learn besides the content.
- [Supported models](SUPPORTED_MODELS.md): ids, reasoning levels, older names and prices.

## Operate

- [Deployment in an enclave](NITRO_DEPLOYMENT.md): keys, secrets, build, approval, deployment and the work afterwards.
- [Files of the deployment](../deployment/nitro/README.md): the security boundary and what each template is for.
- [Sealed inference](SEALED_INFERENCE.md): the attested post-quantum channel, its keys, limits and release policy.
- [Apple trust material](../apple-secrets/README.md): where certificates and keys for Apple purchases go.
- [Third-party notices](../THIRD_PARTY_NOTICES.md): licenses of the dependencies.

## Not available in production

- [MCP sidecar](MCP_REMOTE_SIDECAR.md): the enclave deployment disables it.
- [Coding agent](PRIVATE_AGENT_SECURITY.md): a tool of that sidecar, and its security boundary.
- [Machine-payment gateway](MPP_README.md): not ready for real payments, and disabled in the enclave deployment.

## Work on this repository

- [Tests](tests/README.md): what the suite covers and how to run it.
- [Test data](test_data/README.md): rules for fixtures.
- [Contributing](../CONTRIBUTING.md), [code of conduct](../CODE_OF_CONDUCT.md), [support](../SUPPORT.md), [trademarks](../TRADEMARKS.md).
- [Security policy](../SECURITY.md): how to report a vulnerability, and what is promised.
- [Changelog](../CHANGELOG.md) and the [release checklist](../OPEN_SOURCE_RELEASE.md) for the open-source repository.

The protocols that clients and server share are specified in the `pryv-chat-ui` repository: `docs/SEALED_INFERENCE.md` and `docs/ACCOUNT_KEYS.md`.
