# AWS Nitro Deployment README

This is the practical operator README for deploying this repo directly to AWS Nitro Enclaves.

Use this when you want to:

- bring up a brand-new Nitro parent EC2 instance
- redeploy onto an already prepared Nitro host
- understand which files in this repo own the deployment flow

The main command is still:

```bash
./deploy.sh
```

That command runs from your MacBook, uploads a source snapshot to the parent EC2 instance, builds and signs the EIF on the parent, verifies it, rotates the release, restarts the managed services, and then health-checks the live endpoint.

Companion docs:

- [docs/NITRO_DEPLOYMENT.md](../../docs/NITRO_DEPLOYMENT.md): longer narrative deployment guide
- [docs/guides/NITRO_THINKING_MODEL_DEBUGGING.md](../../docs/guides/NITRO_THINKING_MODEL_DEBUGGING.md): production thinking-model debugging workflow
- [docs/README.md](../../docs/README.md): docs index

## Architecture

The public server is the parent EC2 instance, not the enclave.

- Caddy runs on the parent
- HTTPS and custom-domain termination happen on the parent
- the app runs inside the enclave
- the parent bridges TCP traffic to the enclave over vsock
- outbound enclave traffic goes through the parent egress proxy
- runtime secrets are encrypted before deploy and decrypted inside the enclave

This replaces the older Marlin/Oyster flow. Marlin previously hid parts of the enclave lifecycle, networking, and secret wiring. Those responsibilities now live in this repo.

## Repo files that matter

Main entrypoints:

- [deploy.sh](../../deploy.sh)
- [scripts/nitro/remote_deploy.sh](../../scripts/nitro/remote_deploy.sh)
- [scripts/nitro/bootstrap_parent.sh](../../scripts/nitro/bootstrap_parent.sh)

Parent-side services:

- [deployment/nitro/systemd/pryv-enclave.service](./systemd/pryv-enclave.service)
- [deployment/nitro/systemd/pryv-parent-bridge.service](./systemd/pryv-parent-bridge.service)
- [deployment/nitro/systemd/pryv-egress-proxy.service](./systemd/pryv-egress-proxy.service)
- [deployment/nitro/systemd/pryv-runtime-log-bridge.service](./systemd/pryv-runtime-log-bridge.service)
- [deployment/nitro/systemd/pryv-kms-proxy.service](./systemd/pryv-kms-proxy.service)

Runtime assets:

- [deployment/nitro/run-enclave.json.tmpl](./run-enclave.json.tmpl)
- [deployment/nitro/caddy/pryv-nitro-proxy.caddy.tmpl](./caddy/pryv-nitro-proxy.caddy.tmpl)
- [scripts/nitro/enclave_bootstrap.py](../../scripts/nitro/enclave_bootstrap.py)
- [scripts/nitro/vsock_forwarder.py](../../scripts/nitro/vsock_forwarder.py)
- [scripts/nitro/http_connect_proxy.py](../../scripts/nitro/http_connect_proxy.py)
- [scripts/nitro/parent_credential_server.py](../../scripts/nitro/parent_credential_server.py)
- [scripts/nitro/validate_secret_bundle.py](../../scripts/nitro/validate_secret_bundle.py)

Fallback `kmstool` placeholder:

- [deployment/nitro/release/kmstool_enclave_cli](./release/kmstool_enclave_cli)

## Practical minimum host

Use a Nitro Enclaves-supported instance family.

For this repo, a practical minimum is:

- `m6i.2xlarge`

That is the smallest instance type that gives enough headroom for:

- the parent OS
- Docker image build
- EIF build
- Caddy
- the parent bridge and proxies
- a `4 vCPU / 4096 MiB` enclave

Do not use `t3.*`. `t3` is not a Nitro Enclaves parent family.

Supported bootstrap OS targets in this repo:

- Amazon Linux 2023
- Ubuntu 22.04
- Ubuntu 24.04

## What must already exist

`./deploy.sh` does not create the whole AWS account setup for you.

Before the first real deploy, you need:

- a Nitro Enclaves-capable EC2 instance
- Nitro Enclaves enabled on that instance
- an attached IAM instance profile
- a KMS key for the encrypted runtime bundle
- a Secrets Manager secret for the enclave config bundle
- an SSH key pair and reachable SSH
- Caddy installed on the parent if this host serves the public domain directly
- DNS pointed at the parent EC2 host or, preferably, an Elastic IP

## Required local tools

`deploy.sh` validates these locally:

- `aws`
- `ssh`
- `scp`
- `tar`
- `jq`
- `openssl`
- `curl`
- `python3`

## Required environment variables

Export these before running `./deploy.sh`:

```bash
export AWS_REGION=us-east-1
export EC2_INSTANCE_ID=i-0123456789abcdef0
export EC2_HOST=ec2-12-34-56-78.compute-1.amazonaws.com
export SSH_USER=ec2-user
export SSH_IDENTITY_FILE="$HOME/Downloads/alex finc.pem"
export DOMAIN_NAME=api.pryv.ai
export ENCLAVE_SECRET_ID=pryv/prod/nitro/enclave-config
export ENCLAVE_CONFIG_KMS_KEY_ARN=arn:aws:kms:us-east-1:123456789012:key/12345678-90ab-cdef-1234-567890abcdef
export SIGNING_CERT_PATH="$HOME/.config/pryv/nitro-signing-cert.pem"
export SIGNING_PRIVATE_KEY_PATH="$HOME/.config/pryv/nitro-signing-key.pem"
export KMSTOOL_ENCLAVE_CLI_PATH="$PWD/deployment/nitro/release/kmstool_enclave_cli"
```

Required:

- `AWS_REGION`
- `EC2_HOST` or `EC2_INSTANCE_ID`
- `SSH_USER`
- `DOMAIN_NAME`
- `ENCLAVE_SECRET_ID`
- `ENCLAVE_CONFIG_KMS_KEY_ARN`
- `SIGNING_CERT_PATH`
- `SIGNING_PRIVATE_KEY_PATH`
- `KMSTOOL_ENCLAVE_CLI_PATH`

Important current limitation:

- `SIGNING_PRIVATE_KEY_KMS_ARN` is not implemented in `deploy.sh`
- use `SIGNING_PRIVATE_KEY_PATH`

Useful overrides:

- `REMOTE_BASE_DIR` default: `/opt/pryv`
- `DOCKER_IMAGE_NAME` default: `pryv-tee-nitro`
- `EIF_OUTPUT_NAME` default: `pryv-tee.eif`
- `ENCLAVE_NAME` default: `pryv-tee-prod`
- `ENCLAVE_CID` default: `16`
- `APP_PORT` default: `5000`
- `PARENT_PROXY_PORT` default: `5000`
- `PARENT_EGRESS_PROXY_PORT` default: `3128`
- `PARENT_CREDENTIALS_VSOCK_PORT` default: `7000`
- `KMS_PROXY_PORT` default: `8000`
- `ENCLAVE_CPU_COUNT` default: `4`
- `ENCLAVE_MEMORY_MIB` default: `4096`
- `SKIP_LIVE_HEALTHCHECK` default: `0`
- `LIVE_HEALTHCHECK_URL` default: `https://$DOMAIN_NAME/health/presidio`

## One-time setup from scratch

### 1. Launch the parent EC2 instance

Recommended:

- Amazon Linux 2023
- `m6i.2xlarge`
- public subnet with internet gateway
- IMDSv2 required
- your SSH key pair attached

Security group:

- `22/tcp` from your operator IP
- `80/tcp` from `0.0.0.0/0` if this host serves HTTP
- `443/tcp` from `0.0.0.0/0` if this host serves HTTPS

Do not expose:

- `5000`
- `3128`
- Nitro/vsock-related ports

Use an Elastic IP for production. An auto-assigned public IP can change after stop/start.

### 2. Enable Nitro Enclaves on the instance

Nitro Enclaves is an EC2 instance setting, not just a package install.

After enabling it and restarting as required:

- `/dev/nitro_enclaves` must exist on the parent

### 3. Attach the parent IAM instance profile

The parent role is needed because the enclave bootstrap pulls short-lived instance credentials from IMDSv2 and uses them for KMS decrypt.

Trust policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": { "Service": "ec2.amazonaws.com" },
      "Action": "sts:AssumeRole"
    }
  ]
}
```

Minimum permissions policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AllowNitroBundleDecrypt",
      "Effect": "Allow",
      "Action": [
        "kms:Decrypt",
        "kms:DescribeKey"
      ],
      "Resource": "arn:aws:kms:us-east-1:123456789012:key/REPLACE_ME"
    }
  ]
}
```

Recommended names:

- role: `pryv-nitro-parent-role`
- instance profile: `pryv-nitro-parent-role`

### 4. Create the KMS key

Create a customer-managed symmetric KMS key in the same region as the EC2 parent.

Recommended alias:

- `alias/pryv-nitro-enclave-config`

Use the full key ARN as `ENCLAVE_CONFIG_KMS_KEY_ARN`.

The current deployment flow works with normal role-scoped `kms:Decrypt`. After the first working deployment, you can tighten the key policy with Nitro attestation conditions such as `PCR3` and `PCR8`.

### 5. Create the runtime secret in Secrets Manager

Create one JSON secret for the enclave runtime bundle.

Recommended name:

- `pryv/prod/nitro/enclave-config`

Use that value as `ENCLAVE_SECRET_ID`.

Example shape:

```json
{
  "env": {
    "PNT_GATEWAY_HOST": "gateway.pinata.cloud",
    "PNT_JWT": "....",
    "OPENAI_API_KEY": "....",
    "XAI_API_KEY": "....",
    "CLAUDE_API_KEY": "....",
    "GOOGLE_API_KEY": "....",
    "WALLET_HASH_SALT": "....",
    "PII_APPROVAL_HMAC_SECRET": "....",
    "APPLE_IAP_ENABLED": "true",
    "APPLE_ISSUER_ID": "....",
    "APPLE_KEY_ID": "....",
    "APPLE_BUNDLE_ID": "....",
    "APPLE_APP_ID": "123456789"
  },
  "files": {
    "apple_iap_private_key": {
      "path": "tmp/nitro-secrets/apple/apple_iap_key.p8",
      "encoding": "base64",
      "mode": "0600",
      "content": "BASE64_ENCODED_P8_CONTENT"
    }
  }
}
```

Rules:

- do not bake plaintext secrets into the image
- keep multiline secrets in `files.*.content` using `base64`
- use relative file paths that materialize under `/tmp` inside the enclave
- validate the bundle locally with [scripts/nitro/validate_secret_bundle.py](../../scripts/nitro/validate_secret_bundle.py)

### 6. Generate the EIF signing certificate and key

```bash
mkdir -p "$HOME/.config/pryv"
openssl ecparam -name secp384r1 -genkey -out "$HOME/.config/pryv/nitro-signing-key.pem"
openssl req -new -x509 -sha384 \
  -key "$HOME/.config/pryv/nitro-signing-key.pem" \
  -out "$HOME/.config/pryv/nitro-signing-cert.pem" \
  -days 3650 \
  -subj "/CN=Pryv Nitro EIF Signing"
chmod 600 "$HOME/.config/pryv/nitro-signing-key.pem"
```

### 7. Provide `kmstool_enclave_cli`

The deploy flow copies `KMSTOOL_ENCLAVE_CLI_PATH` into the release bundle.

Right now this repo also ships a fallback placeholder at:

- [deployment/nitro/release/kmstool_enclave_cli](./release/kmstool_enclave_cli)

That is enough for the current role-scoped decrypt flow. Once you harden KMS with attestation conditions, replace it with the real Linux `kmstool_enclave_cli` binary.

### 8. Install Caddy and point DNS

If the parent instance will terminate the public domain:

- install Caddy on the parent yourself
- make sure `/etc/caddy/Caddyfile` exists
- point your DNS name at the parent host or Elastic IP

The deploy flow can:

- write a managed snippet under `/etc/caddy/conf.d/pryv-nitro-proxy.caddy`
- add `import /etc/caddy/conf.d/*.caddy` to the main Caddyfile if needed
- reload or start `caddy.service`

Do not point DNS at the enclave. The enclave has no public IP.

## First deploy on a fresh instance

After the one-time AWS setup is done:

```bash
./deploy.sh
```

If DNS or TLS is not ready yet:

```bash
SKIP_LIVE_HEALTHCHECK=1 ./deploy.sh
```

What happens on the first deploy:

1. validates local env vars and tools
2. validates the local AWS session with `aws sts get-caller-identity`
3. fetches the secret bundle from Secrets Manager
4. validates it and encrypts it with KMS
5. snapshots the local repo and uploads it to the parent
6. bootstraps the parent with Docker, Nitro CLI, `vsock-proxy`, `socat`, and allocator config
7. builds the Docker image on the parent
8. builds the signed EIF on the parent
9. verifies the EIF with:
   - `nitro-cli describe-eif`
   - `nitro-cli pcr --signing-certificate`
10. installs the systemd units and runtime files
11. stops the old enclave, starts the new enclave, and starts the parent bridge/proxies
12. reloads Caddy if needed
13. runs the live health check

## Repeat deploy on an already prepared instance

Normal redeploy:

```bash
./deploy.sh
```

Prepared-host expectations:

- Nitro Enclaves already enabled
- instance profile already attached
- Caddy already installed if used
- SSH still works
- the parent has enough reserved CPU and memory

Repeat deploy behavior:

- package installs are skipped if already present
- allocator sizing is updated if the new EIF needs more memory
- the release is written under `/opt/pryv/releases/<release-id>`
- `/opt/pryv/current` is rotated to the new release
- managed systemd services are restarted
- Caddy is only reloaded when its managed snippet changes

## Important parent-side paths

Parent runtime paths:

- `/opt/pryv/releases`
- `/opt/pryv/current`
- `/etc/pryv/nitro.env`
- `/etc/nitro_enclaves/allocator.yaml`
- `/run/pryv/enclave-id`
- `/etc/caddy/Caddyfile`
- `/etc/caddy/conf.d/pryv-nitro-proxy.caddy`

Managed services:

- `pryv-enclave.service`
- `pryv-parent-bridge.service`
- `pryv-egress-proxy.service`
- `pryv-kms-proxy.service`
- `caddy.service` if installed

## How to verify a live deployment

From the parent:

```bash
sudo systemctl status pryv-enclave pryv-parent-bridge pryv-egress-proxy pryv-kms-proxy
sudo nitro-cli describe-enclaves
curl -sS http://127.0.0.1:5000/health/presidio
```

Public health:

```bash
curl -sS https://api.pryv.ai/health/presidio
```

Expected:

- enclave `RUNNING`
- parent bridge active
- Caddy active if installed
- health endpoint returns `200`

## Troubleshooting

### SSH times out

Usually one of:

- security group does not allow `22/tcp` from your IP
- wrong public IP or DNS after a stop/start
- instance is not in a public subnet

### `/dev/nitro_enclaves` is missing

Nitro Enclaves is not enabled on the EC2 instance yet.

### Deploy fails before upload

Common local blockers:

- AWS CLI not authenticated
- missing `ENCLAVE_SECRET_ID`
- missing KMS key ARN
- missing signing cert/key
- missing `kmstool_enclave_cli`

### Deploy fails after upload

Common parent blockers:

- no IAM instance profile
- no `kms:Decrypt` on the parent role
- Caddy not installed
- DNS still points at the wrong IP
- using an auto-assigned public IP instead of an Elastic IP

### HTTPS health check fails

The default health check is:

```bash
https://$DOMAIN_NAME/health/presidio
```

If DNS or TLS is still being prepared:

```bash
SKIP_LIVE_HEALTHCHECK=1 ./deploy.sh
```

### Apple IAP startup fails

If `APPLE_IAP_ENABLED=true`, the current app expects:

- `APPLE_ISSUER_ID`
- `APPLE_KEY_ID`
- `APPLE_BUNDLE_ID`
- `APPLE_APP_ID`
- a private key file materialized inside the enclave

## What changed from Marlin

Marlin previously handled:

- enclave lifecycle
- bridge networking
- egress wiring
- secret injection
- artifact lifecycle

Direct AWS Nitro in this repo now owns:

- enclave lifecycle via `nitro-cli` and `pryv-enclave.service`
- parent TCP-to-vsock bridging via `pryv-parent-bridge.service`
- parent egress proxying via `pryv-egress-proxy.service`
- KMS proxy wiring via `pryv-kms-proxy.service`
- secret bootstrap via encrypted secret bundle + in-enclave decrypt
- explicit EIF verification during deploy

Operationally, the parent EC2 instance is now part of your trusted deployment surface. That is the biggest difference from Marlin.
