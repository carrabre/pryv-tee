# Security policy

## Supported versions

Security fixes are applied to the latest commit on `main`. There are no supported release branches, and no guarantee for tagged versions or forks.

## Reporting a vulnerability

Do not open a public issue, discussion or pull request for a suspected vulnerability. Use GitHub's private form: open this repository's **Security** tab and choose **Report a vulnerability** ([direct link](https://github.com/carrabre/pryv-tee/security/advisories/new)). Only the maintainers can read what you send.

Include:

- the affected component and configuration
- reproduction steps or a minimal proof of concept
- the likely impact
- any suggested mitigation

Leave out live credentials, private keys, customer data and anything copied from a production system. Test only against your own installation (`python scripts/dev/sealed_local_server.py --stub-providers` needs no accounts). Maintainers acknowledge reports when available and coordinate disclosure after a fix is ready.

## What this software promises, and what it does not

The project has had internal reviews but no independent security audit.

| It is built so that | It does not promise |
| --- | --- |
| a request stops if redaction, a signature check or storage fails | that redaction finds everything. [Measured rates and known misses](docs/TEXT_PII_REDACTION_README.md#measured-accuracy) |
| in an enclave, the parent host passes on only encrypted traffic, and the secrets open only for the approved image | that this version of the deployment was tested on real Nitro hardware. It was rehearsed with stand-ins |
| a client of the [sealed channel](docs/SEALED_INFERENCE.md) checks which code answers | the same for clients that use plain TLS. They trust the parent host not to pose as the enclave, unless they check [the pin of its key](docs/NITRO_DEPLOYMENT.md#2-store-the-enclave-secret-bundle) |
| recorded traffic of a strict release needs more than a future quantum computer to read, with [named exceptions](docs/NITRO_DEPLOYMENT.md#outgoing-connections) | post-quantum signatures everywhere: wallet, certificate and AWS attestation signatures are classical |
| saved chats of accounts on [account keys](docs/ENCRYPTED_CHAT_V2.md#account-keys) are unreadable to the server and to storage | the same for older plaintext chats, and for a prompt while it is processed |

Known limits that a report does not need to repeat:

- OpenCV works on the raw pixels of pictures with the rights of the app. The programs that open pictures and PDFs run in a sandbox ([Media parsers](docs/SEALED_INFERENCE.md#media-parsers)). A file that gets out of that sandbox is worth a report.
- Many addresses together can keep an enclave busy. That needs protection in front of the parent host.
- The payment gateway is [not ready for real payments](docs/MPP_README.md#not-ready-for-real-payments), and the MCP sidecar is not part of the enclave deployment.
- Whoever controls the RPC server in `RPC_URL` can sign in as any user, and whoever controls the Clerk instance as any user of the mobile app. Neither can decrypt encrypted chats ([Architecture](docs/ARCHITECTURE.md#who-is-trusted-with-what)).

Operators remain responsible for provider settings, network policy, secrets, retention and an independent review that fits their risk.
