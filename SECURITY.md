# Security Policy

## Supported versions

Security fixes are applied to the latest commit on `main`. This project does not currently maintain supported release branches or guarantee production support for tagged versions.

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability. Private
vulnerability reporting is not enabled on this repository yet; until it is,
the repository owner must publish a security contact before accepting reports.
Once it is enabled, use the repository's **Security → Report a vulnerability**
form.

Include:

- the affected component and configuration
- reproduction steps or a minimal proof of concept
- likely impact
- any suggested mitigation

Do not include live credentials, private keys, customer data, or data copied from a production system. Maintainers will acknowledge reports when available and coordinate disclosure after a fix is ready.

## Scope notes

Authentication, billing, PII redaction, encrypted storage, MCP internals, and Nitro deployment boundaries are security-sensitive. PII redaction and enclave deployment are defense-in-depth controls, not absolute guarantees. Operators remain responsible for provider configuration, network policy, secrets management, data retention, and independent review appropriate to their risk level.
