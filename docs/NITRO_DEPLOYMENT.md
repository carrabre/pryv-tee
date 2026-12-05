# Attested Nitro release and deployment guide

This is the only supported production deployment model. It keeps HTTP plaintext, TLS private keys, and application credentials out of the parent EC2 instance.

AWS describes this KMS flow as a recipient-attested request: `kmstool_enclave_cli` obtains a Nitro attestation document, KMS validates its measurements, and KMS encrypts its response to an ephemeral key held only by the enclave. See the AWS documentation for [connecting an enclave to KMS](https://docs.aws.amazon.com/enclaves/latest/user/connect-enclave-kms.html), [attested KMS calls](https://docs.aws.amazon.com/kms/latest/developerguide/attested-calls.html), and [Nitro condition keys](https://docs.aws.amazon.com/kms/latest/developerguide/conditions-nitro-enclave.html).

## 1. Prepare separate KMS keys and roles

Create:

1. A symmetric KMS key for the encrypted runtime data key.
2. An ECC NIST P-384 `SIGN_VERIFY` KMS key for EIF and release-manifest signing.
3. An isolated build role that can sign with key 2.
4. A deployment role that can encrypt with key 1 and verify with key 2, but cannot decrypt or sign.
5. A dedicated parent instance role whose only application permission is `kms:Decrypt` and `kms:DescribeKey` on key 1.
6. A KMS administrator role without cryptographic use permissions.

Start from:

- `deployment/nitro/kms/enclave-recipient-key-policy.json.tmpl`
- `deployment/nitro/kms/artifact-signing-key-policy.json.tmpl`
- `deployment/nitro/iam/enclave-instance-role-policy.json.tmpl`

Do not add an account-root `kms:*` statement, `kms:CreateGrant`, `kms:ReEncryptFrom`, `kms:ReplicateKey`, a KMS grant, or any second decrypt path to the recipient key. Use a single-region symmetric key with non-exportable AWS KMS or CloudHSM material. `deploy.sh` rejects broad or unmeasured decrypt allowances, key/grant configurations that permit those bypasses, and any live grant on the recipient key.

The parent instance role can supply its temporary credentials to the enclave, but those credentials cannot obtain plaintext without a valid Nitro `Recipient` attestation matching the current PCRs.

## 2. Store the enclave secret bundle

Store a JSON object in Secrets Manager. Existing required `env` values remain enclave-only. Add the TLS files and leave deployment metadata to `deploy.sh`:

```json
{
  "env": {
    "PNT_GATEWAY_HOST": "...",
    "PNT_JWT": "...",
    "OPENAI_API_KEY": "...",
    "XAI_API_KEY": "...",
    "CLAUDE_API_KEY": "...",
    "GOOGLE_API_KEY": "...",
    "STRIPE_SECRET_KEY": "...",
    "STRIPE_WEBHOOK_SECRET": "...",
    "STRIPE_PRICE_ID_BASIC": "...",
    "STRIPE_PRICE_ID_PRO": "...",
    "PLAN_MAX_USD_SPENT_FREE": "1",
    "PLAN_MAX_USD_SPENT_BASIC": "10",
    "PLAN_MAX_USD_SPENT_PRO": "20",
    "WALLET_HASH_SALT": "...",
    "PII_APPROVAL_HMAC_SECRET": "...",
    "API_KEY_INDEX_PEPPER": "..."
  },
  "files": {
    "tls_certificate_chain": {
      "path": "tls/fullchain.pem",
      "encoding": "base64",
      "mode": "0600",
      "content": "BASE64_FULLCHAIN_PEM"
    },
    "tls_private_key": {
      "path": "tls/private-key.pem",
      "encoding": "base64",
      "mode": "0600",
      "content": "BASE64_PRIVATE_KEY_PEM"
    }
  }
}
```

All file paths must be relative and remain below the enclave’s secret root. Reserved `NITRO_*`, `LD_*`, AWS credential, build-commit, TLS-pin, and path variables are rejected.

Use a newly generated TLS private key that has never existed on the parent, in a parent snapshot, or in Caddy storage. Reusing the old parent-held key defeats the cutover even if it is later deleted. The certificate must cover `DOMAIN_NAME`. Its public key must be the key clients pin. Calculate curl’s pin format with:

```bash
pin="sha256//$(openssl x509 -in fullchain.pem -pubkey -noout \
  | openssl pkey -pubin -outform DER \
  | openssl dgst -sha256 -binary \
  | openssl base64 -A)"
```

Distribute that pin independently to every trusted client or gateway before sending sensitive traffic. Normal CA/hostname verification remains required in addition to the pin.

## 3. Build in isolated CI

The builder needs Go 1.25 or newer, Docker, Nitro CLI 1.4 or newer, `syft`, AWS CLI, a real Linux `kmstool_enclave_cli` ELF, and access to the non-exportable signing KMS key. It must use a clean commit and a digest-pinned base image.

```bash
export PRYV_TRUSTED_BUILDER=1
export AWS_REGION=us-east-1
export PYTHON_BASE_IMAGE='python:3.12-slim-trixie@sha256:...'
export NITRO_TLS_PROFILE=compatibility
export KMSTOOL_ENCLAVE_CLI_PATH=/secure/input/kmstool_enclave_cli
export LIBNSM_SO_PATH=/secure/input/libnsm.so
export EIF_SIGNING_CERT_PATH=/secure/input/eif-signing-cert.pem
export EIF_SIGNING_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/...'
export EIF_BUILD_ROLE_ARN='arn:aws:iam::123456789012:role/pryv-isolated-eif-builder'
export ENCLAVE_CONFIG_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/...'
export TLS_SPKI_PIN_SHA256="$pin"
export RELEASE_SECURITY_EPOCH="$(openssl rand -hex 16)"
export BUILD_IDENTITY='github-actions:release.yml@refs/heads/main'
export BUILD_WORKFLOW_URI='https://github.com/ORG/REPO/actions/runs/RUN_ID'
export SOURCE_REPOSITORY='https://github.com/ORG/REPO.git'
export ARTIFACT_OUTPUT_DIR=/secure/output/pryv-nitro

./scripts/nitro/build_release_artifacts.sh
```

The builder emits:

- `pryv-tee.eif`
- `describe-eif.json`
- `sbom.cdx.json`
- `release-manifest.json`
- `release-manifest.sig`

The build refuses credentials that are not an STS session for `EIF_BUILD_ROLE_ARN`. The manifest binds that role, the clean source commit, unique release security epoch, EIF SHA-384/size, base-image digest, SBOM digest, `kmstool_enclave_cli`/`libnsm.so` digests, PCR0/PCR1/PCR2/PCR8, KMS key ARNs, build identity, and TLS SPKI pin. The EIF and manifest are signed with the KMS-held P-384 key; no private signing key is exported. Generate a new epoch for every release or secret/TLS rotation. Reuse an epoch only when reproducing the exact same release inputs; because it is baked into the EIF, changing it creates new measurements and prevents a new envelope from being replayed to an older same-commit enclave.

### Optional ML-DSA-65 manifest signature

To require dual signatures for a deployment, provision an independent, KMS-generated `ML_DSA_65` signing key under the isolated build-role policy. Configure its exact ARN as `PQ_MANIFEST_SIGNING_KMS_KEY_ARN` on both the builder and trusted operator. The builder needs OpenSSL 3.5+ for offline ML-DSA verification. Place `release-manifest.mldsa.sig` alongside the manifest when transferring artifacts to the operator.

Both signers sign the same raw manifest bytes. The operator authenticates both signatures against its configured KMS keys before provisioning secrets. A missing second signature, unexpected signer, failed verification, disabled signer, or unexpected grant blocks deployment. Rotate the operator's independently provisioned expected ARN with the signed release. Keep the old authorized release inputs available for rollback. The default release policy uses P-384 alone. The EIF itself always uses the Nitro-supported P-384 signature. Real KMS signing, key rotation and revocation require a staging rehearsal. [AWS KMS post-quantum keys](https://docs.aws.amazon.com/kms/latest/developerguide/pqkeys.html)

### Hybrid TLS profiles

The public connection passes through HAProxy and vsock to Gunicorn inside the EIF. Python must link to OpenSSL 3.5 or newer. The release builder probes both profiles with an independent Go client inside the container before signing. Manifest schema 2 records the selected profile, preferred group, image ID, Python version and linked OpenSSL version.

| Measured profile | Fresh connection from a hybrid-capable client | Classical client |
|---|---|---|
| `compatibility` (default) | Prefers TLS 1.3 with `X25519MLKEM768` (group 4588) | Accepts X25519 and supported TLS 1.2 clients |
| `strict` (dedicated deployment) | Requires TLS 1.3 with group 4588 and disables session tickets | Rejects the handshake |

Use a separate DNS name and release for a strict cohort. Set `NITRO_TLS_PROFILE=strict` on the isolated builder and `EXPECTED_NITRO_TLS_PROFILE=strict` on its operator. The expected operator profile defaults to `compatibility`. The profile is measured into the EIF. Changing it requires new PCR approval. The secret bundle cannot select or override it.

Gunicorn inherits the OpenSSL profile before Python initializes TLS. OpenSSL-backed provider, storage and billing clients in that process also inherit its group configuration unless a client supplies its own. A classical-only upstream can therefore be unreachable from a strict release. Exercise each enabled outbound integration separately before promoting it. KMS and other independent TLS stacks need separate evidence.

The operator needs Go 1.25 or newer. The deploy procedure builds the probe for the operator and the parent. The parent tests its loopback ingress before cleanup and the operator tests the public endpoint. Both verify the certificate chain, hostname and signed SPKI pin, then check default, forced hybrid and forced classical offers on separate connections. Only the forced hybrid connection sends the health request. To repeat from a trusted staging client:

```sh
(cd scripts/pqtls && go run . -url "https://${DOMAIN_NAME}/health/presidio" \
  -pin "$TLS_SPKI_PIN_SHA256" -profile "${EXPECTED_NITRO_TLS_PROFILE:-compatibility}")
```

Public discovery at `/.well-known/pryv-capabilities` reports the configured profile, online encrypted archive writer versions and whether client-verified inference is available. Discovery is advisory. Clients must decide their required policy independently and authenticate their own handshake.

For a private staging CA, configure `SSL_CERT_FILE` with the independently supplied CA bundle. Run each probe against the intended terminator. A TLS policy or SPKI pin alone cannot establish fresh client-verified Nitro identity. This release still requires a separately verified, nonce-bound attestation channel before advertising that capability. Nitro evidence, P-384 release signatures, WebPKI, wallet signatures, and AWS KMS recipient wrapping retain their existing authentication and key-management dependencies.

[OpenSSL group selection](https://docs.openssl.org/3.5/man3/SSL_CTX_set1_curves/) · [AWS KMS recipient wrapping](https://docs.aws.amazon.com/kms/latest/APIReference/API_RecipientInfo.html)

## 4. Approve the measured release

Review the artifact, SBOM, provenance, and all four PCRs. Replace `__PCR0__`, `__PCR1__`, `__PCR2__`, and `__PCR8__` in the recipient-key policy with the manifest values. Replace the role placeholders and apply the policy through the separately controlled infrastructure process.

Do not deploy until the live policy contains exactly one `kms:Decrypt` allowance, for the dedicated enclave instance role, with all five comparisons (`ImageSha384`, PCR0, PCR1, PCR2, and PCR8), and the key has zero grants. `deploy.sh` fetches and validates the live default policy and grant list before uploading anything.

## 5. Deploy the immutable release

Run from the same clean, reviewed commit represented in the manifest:

```bash
export AWS_REGION=us-east-1
export EC2_HOST=ec2-12-34-56-78.compute-1.amazonaws.com
# or: export EC2_INSTANCE_ID=i-0123456789abcdef0
export SSH_USER=ec2-user
export SSH_IDENTITY_FILE="$HOME/.ssh/pryv-nitro.pem"
export DOMAIN_NAME=api.example.com
export ENCLAVE_SECRET_ID=pryv/prod/nitro/enclave-config
export ENCLAVE_CONFIG_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/...'
export ENCLAVE_INSTANCE_ROLE_ARN='arn:aws:iam::123456789012:role/pryv-enclave'
export ENCLAVE_INSTANCE_ROLE_POLICY_ARN='arn:aws:iam::123456789012:policy/pryv-enclave-kms-only'
export EIF_SIGNING_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/...'
export EIF_BUILD_ROLE_ARN='arn:aws:iam::123456789012:role/pryv-isolated-eif-builder'
export EIF_ARTIFACT_PATH=/secure/output/pryv-nitro/pryv-tee.eif
export EIF_MANIFEST_PATH=/secure/output/pryv-nitro/release-manifest.json
export EIF_MANIFEST_SIGNATURE_PATH=/secure/output/pryv-nitro/release-manifest.sig
export EIF_DESCRIBE_PATH=/secure/output/pryv-nitro/describe-eif.json
export EIF_SBOM_PATH=/secure/output/pryv-nitro/sbom.cdx.json
export PRYV_DEDICATED_HOST=1

aws login
./deploy.sh
```

`PRYV_DEDICATED_HOST=1` is an explicit authorization for the successful cutover to remove old Pryv releases, Caddy certificate storage/configuration, legacy service environments, old staging trees, and Docker images/volumes. Do not set it on a shared host.

Before upload, the operator also verifies that the live signing key is an enabled non-exportable P-384 key, that exactly the approved isolated build role can sign, and that the signing key has no grants. The operator fetches the secret only into a mode-0700 temporary directory, adds release binding metadata, validates it, encrypts it with AES-256-GCM under a random local data key, and uses KMS only to encrypt that 32-byte key. Plaintext and the local data key are erased before upload. The parent receives only the authenticated envelope.

The parent runtime archive contains only the bridge/proxy/install scripts and service templates. It does not contain `app.py`, MCP/MPP source, tests, docs, dotenv files, or credentials.

## 6. Cutover behavior

The remote installer:

1. Rejects symlinks and unsafe/predictable staging inputs.
2. Verifies the EIF digest, size, signed manifest fields, and PCRs using the parent Nitro CLI.
3. Verifies that the parent has the expected dedicated instance role.
4. Installs the prebuilt EIF without Docker or signing material.
5. Disables Caddy and the parent MCP/MPP services.
6. Starts KMS/egress/bridge services, then the enclave.
7. Starts HAProxy as TCP pass-through on port 443.
8. Requires a CA-valid, hostname-valid health response with the KMS-signed SPKI pin.
9. Fails closed by stopping public ingress if cutover fails; it does not restore parent TLS.
10. Scrubs legacy host material only after the pinned health check succeeds.

The pinned health response is also proof that the enclave obtained the TLS private key. Since that key is inside the authenticated envelope, success requires KMS to have accepted the measured recipient attestation.

## 7. Feature impact

Parent-hosted MCP and MPP are intentionally disabled. Requests for those surfaces must remain unavailable until the services are moved into the measured enclave behind its TLS endpoint. Re-enabling their old systemd units or Caddy routes reopens the critical plaintext boundary.

## 8. Mandatory post-cutover work

The host script cannot reach external backups or safely rotate account identifiers. After a successful production-equivalent cutover:

- delete old EC2 snapshots, AMIs, host backups, CI artifacts, and copied staging bundles that may contain dotenv data;
- rotate model-provider, Pinata, Stripe, Apple, OAuth, internal-service, and TLS credentials exposed by the old path;
- coordinate `WALLET_HASH_SALT` migration so account identifiers remain resolvable;
- coordinate `API_KEY_INDEX_PEPPER` migration and reissue or reindex API keys;
- remove the old decrypt policy before considering C-03 closed;
- confirm CloudTrail decrypt events include the expected recipient measurements;
- verify the live endpoint from at least one production client using both CA/hostname validation and the signed SPKI pin.

Do not mark the deployment findings closed based only on repository tests. Closure requires the live KMS-policy check, production-equivalent cutover, storage inspection, and credential rotation.
