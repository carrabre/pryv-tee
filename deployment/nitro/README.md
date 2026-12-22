# Nitro deployment security boundary

This directory defines the production Nitro path. The deploy parent is treated as untrusted for request bodies, responses, TLS private keys, provider credentials, and plaintext runtime configuration.

The enforced data path is:

```text
client (pinned HTTPS)
  -> HAProxy on parent (opaque TCP only)
  -> loopback TCP/vsock bridge (TLS ciphertext)
  -> Gunicorn TLS endpoint inside the measured enclave
  -> application
```

The TLS certificate and private key are stored in the encrypted secret bundle. KMS releases the envelope data key only to the exact PCR0/PCR1/PCR2/PCR8 values approved in the live key policy. The parent has the ciphertext and temporary role credentials, but a non-attested KMS request does not satisfy that policy.

## Non-negotiable invariants

- Caddy must be disabled; it must not terminate production TLS.
- HAProxy port 443 remains in TCP mode and has no certificate or private key.
- Gunicorn must receive `--certfile` and `--keyfile` only from materialized enclave secrets.
- Clients and health checks must use the `sha256//...` SPKI pin in the KMS-signed release manifest: the web app's server through `TEE_TLS_SPKI_PIN`, the developer platform through `PRIVATE_*_TLS_SPKI_PIN`. Without the pin a client cannot tell the enclave from the parent, unless it uses the [sealed channel](../../docs/SEALED_INFERENCE.md).
- `kmstool_enclave_cli` must be a real ELF binary. The repository no longer contains a fallback placeholder.
- No boto3/ordinary KMS decrypt fallback is permitted.
- The deploy host receives a prebuilt EIF. It never receives the EIF signing key, signing certificate, Docker context, application source, or build toolchain.
- Release manifests and EIFs are signed with an asymmetric, non-exportable KMS key in an isolated builder.
- The live signing-key policy and grants are checked so only the approved isolated build role can sign.
- A unique signed release security epoch is baked into the EIF and secret envelope, preventing same-commit envelope replay across rotations.
- The recipient KMS policy must match all four approved PCRs exactly. A PCR8-only policy is rejected.
- Dirty or untracked production worktrees are rejected.
- The parent runtime archive is an explicit tracked-file allowlist. It contains no application source or dotenv.
- Parent service configuration is non-secret. Provider, Pinata, Stripe, Apple, and TLS secrets remain only inside the authenticated envelope.
- Debug enclaves and automatic rollback to the old parent-TLS architecture are forbidden.

## Files

- `haproxy/pryv-tls-passthrough.cfg.tmpl`: public TCP pass-through
- `caddy/pryv-nitro-proxy.caddy.tmpl`: intentionally not runnable, a reminder that Caddy must not come back
- `kms/enclave-recipient-key-policy.json.tmpl`: attested decrypt-only key policy
- `kms/artifact-signing-key-policy.json.tmpl`: isolated build signing and deploy verification policy
- `iam/enclave-instance-role-policy.json.tmpl`: minimal parent/enclave bootstrap role
- `systemd/`: enclave, bridge, KMS proxy, and restricted egress units. The enclave's unit ends when the enclave does, and systemd starts a new one
- `tls/`: the OpenSSL profiles for the listener and for the app's outgoing connections
- `run-enclave.json.tmpl`: production launch config with debug mode disabled
- `../../scripts/nitro/build_release_artifacts.sh`: isolated build, KMS signing, SBOM, and manifest generation
- `../../requirements-enclave.lock` and `../../scripts/nitro/lock_requirements.py`: the image's Python packages with their hashes
- `../../scripts/nitro/verify_release_artifact.py`: artifact/digest/PCR verification
- `../../scripts/nitro/verify_kms_key_policy.py`: live key-policy gate
- `../../scripts/nitro/secret_envelope.py`: AES-256-GCM envelope format
- `../../scripts/nitro/enclave_bootstrap.py`: attested decrypt, TLS validation, and app startup
- `../../scripts/nitro/remote_deploy.sh`: prebuilt artifact install and fail-closed cutover
- `../../deploy.sh`: operator-side verification and deployment entrypoint

## Disabled surfaces

The parent-hosted [MCP](../../docs/MCP_REMOTE_SIDECAR.md) and [MPP](../../docs/MPP_README.md) services are disabled and their environment files are removed during cutover. They cannot be re-enabled on the parent without restoring plaintext access. Restore those features only after they are packaged behind the enclave TLS endpoint and included in the measured EIF.

## Scrubbing

On an explicitly confirmed dedicated host, successful cutover removes legacy dotenv files, old releases, parent Caddy certificates/configuration, old Docker images/volumes, and obsolete staging directories. External snapshots, AMIs, backups, CI artifacts, and previously copied credentials are outside the host script and still require manual deletion and rotation.

See [docs/NITRO_DEPLOYMENT.md](../../docs/NITRO_DEPLOYMENT.md) for the release and cutover procedure.
