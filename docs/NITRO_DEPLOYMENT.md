# Direct AWS Nitro Enclaves Deployment

This repo now has a direct AWS Nitro Enclaves deployment path that replaces the older Marlin/Oyster-specific flow.

This document covers two real operator flows:

- Deploying from scratch onto a new EC2 parent instance.
- Deploying onto an already prepared Nitro parent instance.

The parent EC2 instance is the public entrypoint. The enclave itself does not get a public IP. DNS, HTTPS, and Caddy all terminate on the parent, which then forwards traffic into the enclave over vsock.

## What `deploy.sh` does

`./deploy.sh` runs from your MacBook and will:

1. Validate local tools and required environment variables.
2. Validate the local AWS CLI session with `aws sts get-caller-identity`.
3. Fetch the runtime secret bundle from Secrets Manager.
4. Validate the secret bundle and encrypt it with KMS.
5. Upload the repo snapshot, encrypted bundle, and signing material to the parent instance.
6. On a fresh host, install Docker, Nitro CLI packages, `vsock-proxy`, and `socat`.
7. Write `/etc/nitro_enclaves/allocator.yaml` and install the managed systemd units.
8. Build the Docker image and signed EIF on the parent instance.
9. Verify the EIF with `nitro-cli describe-eif` and `nitro-cli pcr --signing-certificate`.
10. Resize the allocator reservation if the EIF requires more enclave memory than configured.
11. Restart the managed Nitro services and parent-side bridge.
12. If Caddy is installed, keep it running after the deploy and reload it when the managed snippet changes.
13. Run a live health check unless you explicitly disable it.

## What `deploy.sh` does not do

These must exist before the first real deploy:

- The EC2 instance itself.
- Nitro Enclaves enabled on that instance.
- An attached IAM instance profile for the parent.
- The KMS key used for the encrypted runtime bundle.
- The Secrets Manager secret referenced by `ENCLAVE_SECRET_ID`.
- Caddy installation, if you want this box to terminate HTTPS directly.
- DNS pointing your API hostname at the parent host.

## Required operator environment

Export these before running `./deploy.sh`:

```bash
export AWS_REGION=us-east-1
export EC2_HOST=ec2-12-34-56-78.compute-1.amazonaws.com
# or: export EC2_INSTANCE_ID=i-0123456789abcdef0
export SSH_USER=ec2-user
export SSH_IDENTITY_FILE="$HOME/Downloads/alex finc.pem"
export DOMAIN_NAME=api.pryv.ai
export ENCLAVE_SECRET_ID=pryv/prod/nitro/enclave-config
export ENCLAVE_CONFIG_KMS_KEY_ARN=arn:aws:kms:us-east-1:123456789012:key/...
export SIGNING_CERT_PATH="$HOME/.config/pryv/nitro-signing-cert.pem"
export SIGNING_PRIVATE_KEY_PATH="$HOME/.config/pryv/nitro-signing-key.pem"
export KMSTOOL_ENCLAVE_CLI_PATH="$PWD/deployment/nitro/release/kmstool_enclave_cli"
```

Required variables:

- `AWS_REGION`
- `EC2_HOST` or `EC2_INSTANCE_ID`
- `SSH_USER`
- `DOMAIN_NAME`
- `ENCLAVE_SECRET_ID`
- `ENCLAVE_CONFIG_KMS_KEY_ARN`
- `SIGNING_CERT_PATH`
- `SIGNING_PRIVATE_KEY_PATH`
- `KMSTOOL_ENCLAVE_CLI_PATH`

Optional overrides:

- `REMOTE_BASE_DIR` default: `/opt/pryv`
- `DOCKER_IMAGE_NAME` default: `pryv-tee-nitro`
- `EIF_OUTPUT_NAME` default: `pryv-tee.eif`
- `ENCLAVE_CID` default: `16`
- `APP_PORT` default: `5000`
- `PARENT_PROXY_PORT` default: `5000`
- `PARENT_EGRESS_PROXY_PORT` default: `3128`
- `PARENT_CREDENTIALS_VSOCK_PORT` default: `7000`
- `PARENT_RUNTIME_LOG_VSOCK_PORT` default: `7100`
- `KMS_PROXY_PORT` default: `8000`
- `ENCLAVE_CPU_COUNT` default: `4`
- `ENCLAVE_MEMORY_MIB` default: `4096`
- `SKIP_LIVE_HEALTHCHECK` default: `0`
- `LIVE_HEALTHCHECK_URL` default: `https://$DOMAIN_NAME/health/presidio`

Important notes:

- `SIGNING_PRIVATE_KEY_KMS_ARN` is not implemented in this script. Use `SIGNING_PRIVATE_KEY_PATH`.
- `deploy.sh` honors `SSH_IDENTITY_FILE` and passes it to both `ssh` and `scp`.
- The current code supports a `boto3` fallback for in-enclave KMS decrypt when `KMSTOOL_ENCLAVE_CLI_PATH` points at the repo placeholder script. That is enough for first deploys while the KMS key is still only role-scoped. Once you harden the KMS key policy with Nitro attestation PCR conditions, replace it with the real Linux `kmstool_enclave_cli` binary.

## One-time AWS setup for a brand-new instance

### 1. Launch a supported EC2 instance

Use a Nitro Enclaves-supported instance family. A practical minimum for this repo is `m6i.2xlarge`.

Recommended parent-instance settings:

- Amazon Linux 2023
- `x86_64`
- public subnet with an internet gateway
- EC2 key pair for SSH
- IMDSv2 required
- security group allowing:
  - TCP `22` from your current operator IP
  - TCP `80` and `443` from the internet if the parent will terminate public HTTPS

Important:

- If you use an auto-assigned public IP, the IP can change on any stop/start cycle.
- Nitro Enclaves enablement requires a stop/start flow.
- Use an Elastic IP if you want `api.pryv.ai` to stay stable.

### 2. Enable Nitro Enclaves on the instance

Nitro Enclaves is an EC2 instance attribute, not just a package install.

- Enable the enclave option on the instance.
- Stop/start or reboot as required by EC2.
- After it comes back, `/dev/nitro_enclaves` must exist on the parent.

### 3. Create and attach the parent IAM instance profile

The parent instance needs an instance profile because the enclave bootstrap fetches short-lived parent-role credentials through IMDSv2 and uses them for KMS decrypt.

Minimum inline role policy:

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

Recommended naming:

- role: `pryv-nitro-parent-role`
- instance profile: `pryv-nitro-parent-role`

### 4. Create the KMS key for the encrypted runtime bundle

Create a customer-managed symmetric KMS key in the same region as the instance.

Recommended alias:

- `alias/pryv-nitro-enclave-config`

Use the full key ARN as `ENCLAVE_CONFIG_KMS_KEY_ARN`.

For example:

```bash
export ENCLAVE_CONFIG_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/12345678-90ab-cdef-1234-567890abcdef'
```

Security note:

- The current deploy path works with a normal role-scoped `kms:Decrypt`.
- For hardened production, tighten the KMS key policy later using Nitro attestation conditions such as `PCR3` and `PCR8`.

### 5. Create the Secrets Manager runtime bundle

The deploy script expects a single JSON secret in Secrets Manager.

Recommended name:

- `pryv/prod/nitro/enclave-config`

Use that as:

```bash
export ENCLAVE_SECRET_ID='pryv/prod/nitro/enclave-config'
```

### 6. Install Caddy if this host will serve the public domain

The script can manage a Caddy snippet and reload Caddy, but it does not install Caddy for you.

If you want the parent to serve `https://api.pryv.ai` directly, Caddy must already be installed and able to obtain a valid certificate for the hostname.

### 7. Point DNS to the parent host

Point `api.pryv.ai` at the parent instance, not the enclave.

Best practice:

- attach an Elastic IP to the parent
- point `api.pryv.ai` to that Elastic IP

If you skip the Elastic IP, expect to update DNS after any stop/start cycle.

## Secret bundle schema

`ENCLAVE_SECRET_ID` must contain a JSON string with this shape:

```json
{
  "env": {
    "PNT_GATEWAY_HOST": "gateway.pinata.cloud",
    "PNT_JWT": "....",
    "OPENAI_API_KEY": "....",
    "XAI_API_KEY": "....",
    "CLAUDE_API_KEY": "....",
    "GOOGLE_API_KEY": "....",
    "STRIPE_SECRET_KEY": "....",
    "STRIPE_WEBHOOK_SECRET": "....",
    "STRIPE_PRICE_ID_BASIC": "price_....",
    "STRIPE_PRICE_ID_PRO": "price_....",
    "PLAN_MAX_USD_SPENT_FREE": "1",
    "PLAN_MAX_USD_SPENT_BASIC": "10",
    "PLAN_MAX_USD_SPENT_PRO": "20",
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

Notes:

- Keep multiline secrets in `files.*.content` using `base64`.
- Use relative file paths that land under `/tmp` inside the enclave.
- If `APPLE_IAP_ENABLED=true`, `APPLE_APP_ID` is required by the current app startup path.
- The validator expects canonical Apple keys:
  - `APPLE_ISSUER_ID`
  - `APPLE_KEY_ID`
  - `APPLE_BUNDLE_ID`
  - `APPLE_APP_ID`
- If your current local `.env` uses:
  - `APPLE_IAP_ISSUER_ID`
  - `APPLE_IAP_KEY_ID`
  - `APPLE_APP_BUNDLE_ID`
  - `APPLE_IAP_PRIVATE_KEY`
  translate them into the canonical secret-bundle shape before storing the secret.

## Fresh instance: first deploy

Once the AWS-side setup above is done, the first deploy looks like this:

```bash
export AWS_REGION=us-east-1
export EC2_INSTANCE_ID=i-0123456789abcdef0
export EC2_HOST=ec2-12-34-56-78.compute-1.amazonaws.com
export SSH_USER=ec2-user
export SSH_IDENTITY_FILE="$HOME/Downloads/alex finc.pem"
export DOMAIN_NAME=api.pryv.ai
export ENCLAVE_SECRET_ID=pryv/prod/nitro/enclave-config
export ENCLAVE_CONFIG_KMS_KEY_ARN=arn:aws:kms:us-east-1:123456789012:key/...
export SIGNING_CERT_PATH="$HOME/.config/pryv/nitro-signing-cert.pem"
export SIGNING_PRIVATE_KEY_PATH="$HOME/.config/pryv/nitro-signing-key.pem"
export KMSTOOL_ENCLAVE_CLI_PATH="$PWD/deployment/nitro/release/kmstool_enclave_cli"
./deploy.sh
```

If DNS and TLS are not ready yet, skip the external HTTPS check on the bootstrap deploy:

```bash
SKIP_LIVE_HEALTHCHECK=1 ./deploy.sh
```

If you want a different health URL:

```bash
LIVE_HEALTHCHECK_URL='https://api.pryv.ai/health/presidio' ./deploy.sh
```

On a fresh instance, the script will:

- install parent packages
- write the allocator config
- install the managed systemd units
- build and verify the EIF
- start the enclave and parent bridge

On a fresh instance, the script will still fail if these are missing:

- Nitro Enclaves not enabled on the EC2 instance
- no IAM instance profile
- no reachable SSH
- missing Secrets Manager secret
- missing local signing materials

## Already deployed instance: repeat deploy

For repeat deploys, the AWS resources and host packages should already exist.

Normal redeploy flow:

1. Make sure the instance is running and SSH-reachable.
2. If you are not using an Elastic IP, confirm that the current public IP or DNS still matches `EC2_HOST`.
3. Confirm the parent still has:
   - Nitro Enclaves enabled
   - the IAM instance profile attached
   - enough reserved CPU and memory
4. Run:

```bash
./deploy.sh
```

On an already prepared instance, the script will:

- skip over already-installed packages
- refresh allocator sizing if the new EIF is larger
- replace the release symlink under `/opt/pryv/current`
- restart only the managed Nitro services
- leave Caddy untouched unless the managed snippet changed

### Prepared host fallback when local AWS access is unavailable

`./deploy.sh` is the normal path and still requires local AWS access for:

- `sts:GetCallerIdentity`
- `secretsmanager:GetSecretValue`
- `kms:Encrypt`

If the parent host is already prepared and the current release still contains:

- `/opt/pryv/current/deployment/nitro/release/enclave-secrets.bin`
- `/opt/pryv/current/deployment/nitro/release/kmstool_enclave_cli`

you can still do a host-side redeploy without local AWS credentials by:

1. creating a fresh signing cert and key locally if you do not already have one
2. uploading a new source snapshot plus `deploy.env`, `signing-cert.pem`, and `signing-key.pem` to a remote staging directory
3. copying the existing `enclave-secrets.bin` and `kmstool_enclave_cli` from the current release into that staging directory
4. running:

```bash
sudo bash /opt/pryv/current/scripts/nitro/remote_deploy.sh --staging-dir <staging-dir>
```

That path still:

- builds a fresh EIF
- signs it
- verifies it with `nitro-cli describe-eif` and `nitro-cli pcr --signing-certificate`
- rotates `/opt/pryv/current`
- restarts the managed Nitro services

Use this only on an already prepared host. It is a recovery or operator-fallback path, not the primary documented workflow.

## Operator IAM permissions

The MacBook running `./deploy.sh` needs AWS permissions for:

- `sts:GetCallerIdentity`
- `secretsmanager:GetSecretValue` on `ENCLAVE_SECRET_ID`
- `kms:Encrypt` on `ENCLAVE_CONFIG_KMS_KEY_ARN`
- `ec2:DescribeInstances` if you use `EC2_INSTANCE_ID` instead of `EC2_HOST`

## Signing materials

You need a local EIF signing certificate and private key.

Example generation flow:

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

## Current parent-side services

The deploy installs and manages these units on the parent:

- `pryv-enclave.service`
- `pryv-egress-proxy.service`
- `pryv-parent-bridge.service`
- `pryv-kms-proxy.service`

These replace the Marlin-managed runtime pieces.

## Troubleshooting

### SSH times out before authentication

Usually one of:

- security group does not allow TCP `22` from your current public IP
- the instance is not in a public subnet
- the public IP changed after a stop/start
- you are still pointing `EC2_HOST` or DNS at the old IP

### The instance restarts and the public IP changes

This is normal if you are using an auto-assigned public IP.

Fix:

- attach an Elastic IP
- or update `EC2_HOST`
- or use `EC2_INSTANCE_ID` and let the script resolve the current host

### `/dev/nitro_enclaves` is missing

Nitro Enclaves is not enabled on the EC2 instance, regardless of whether the Nitro packages are installed.

### The script fails at the final HTTPS health check

The script checks `https://$DOMAIN_NAME/health/presidio` by default.

Common causes:

- DNS does not point to the parent host
- Caddy is not installed
- Caddy is installed but the certificate for `api.pryv.ai` is wrong

Workaround for bootstrap deploys:

```bash
SKIP_LIVE_HEALTHCHECK=1 ./deploy.sh
```

### Apple IAP startup errors

If `APPLE_IAP_ENABLED=true`, the current app startup path requires:

- `APPLE_ISSUER_ID`
- `APPLE_KEY_ID`
- `APPLE_BUNDLE_ID`
- `APPLE_APP_ID`
- `APPLE_IAP_PRIVATE_KEY_PATH` or an equivalent private key file materialized from the secret bundle

### Caddy is not installed

The deploy still works for enclave bring-up, but it skips Caddy integration entirely. Public HTTPS will not work until Caddy or another parent-side reverse proxy is installed and configured.

## What changed from Marlin

Marlin previously hid several responsibilities that are now repo-owned:

| Marlin-managed before | Direct AWS Nitro now |
| --- | --- |
| Enclave lifecycle | `pryv-enclave.service` + `nitro-cli run-enclave` |
| Networking to the enclave | `pryv-parent-bridge.service` + parent Caddy reverse proxy |
| External egress | repo-managed parent CONNECT proxy bridged over vsock |
| KMS proxy wiring | `pryv-kms-proxy.service` |
| Secret injection | encrypted bundle + in-enclave KMS decrypt in `enclave_bootstrap.py` |
| Artifact verification | explicit `describe-eif` + signed PCR verification |
| Rolling deploy orchestration | repo `deploy.sh` + `remote_deploy.sh` |

Operationally, the biggest change is that the parent EC2 instance is now part of your trusted deployment surface. Caddy, the TCP/vsock bridge, the parent egress proxy, and the KMS proxy all live on the parent, while the app still runs inside the enclave.
