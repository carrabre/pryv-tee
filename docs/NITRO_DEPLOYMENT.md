# Attested Nitro release and deployment guide

This is the only supported production deployment model. It keeps HTTP plaintext, TLS private keys, and application credentials out of the parent EC2 instance.

**How far this is tested.** Every push rehearses the steps of this guide with stand-ins (`tests/test_nitro_guide.py`). When a file that decides about the start changes, `.github/workflows/enclave-boot.yml` also carries them out on one Linux machine: it builds the image and the EIF with AWS's Nitro CLI, kernel and `kmstool_enclave_cli`, deploys them with `deploy.sh`, and starts the enclave in QEMU, which emulates the Nitro hypervisor and its security module. There the enclave gets its secrets, serves over TLS within a minute of its start, and is replaced after a crash. This does not cover AWS's signature on attestation documents (the emulator signs nothing), the real KMS, Secrets Manager, IAM and `vsock-proxy`, or Nitro hardware. Plan a staging run before the first release.

- [1. Prepare separate KMS keys and roles](#1-prepare-separate-kms-keys-and-roles)
- [2. Store the enclave secret bundle](#2-store-the-enclave-secret-bundle)
- [3. Build in isolated CI](#3-build-in-isolated-ci): settings, build, signatures, limits, media parsers, TLS, outgoing connections
- [4. Approve the measured release](#4-approve-the-measured-release)
- [5. Deploy the immutable release](#5-deploy-the-immutable-release)
- [6. Cutover behavior](#6-cutover-behavior)
- [7. Feature impact](#7-feature-impact)
- [8. Mandatory post-cutover work](#8-mandatory-post-cutover-work)

AWS describes this KMS flow as a recipient-attested request: `kmstool_enclave_cli` obtains a Nitro attestation document, KMS validates its measurements, and KMS encrypts its response to an ephemeral key held only by the enclave. See the AWS documentation for [connecting an enclave to KMS](https://docs.aws.amazon.com/enclaves/latest/user/connect-enclave-kms.html), [attested KMS calls](https://docs.aws.amazon.com/kms/latest/developerguide/attested-calls.html), and [Nitro condition keys](https://docs.aws.amazon.com/kms/latest/developerguide/conditions-nitro-enclave.html).

## 1. Prepare separate KMS keys and roles

Create:

1. A symmetric KMS key for the encrypted runtime data key (the recipient key).
2. An ECC NIST P-384 `SIGN_VERIFY` KMS key for EIF and release-manifest signing.
3. An `ML_DSA_65` `SIGN_VERIFY` KMS key for the second signature of the release manifest.
4. An isolated build role that can sign with keys 2 and 3.
5. A deployment role that can encrypt with key 1 and verify with keys 2 and 3, but cannot decrypt or sign. Besides the KMS actions in the templates, `deploy.sh` needs `secretsmanager:GetSecretValue` for the bundle, `iam:ListRolePolicies`, `iam:ListAttachedRolePolicies`, `iam:GetPolicy` and `iam:GetPolicyVersion` to check the parent's role, and `ec2:DescribeInstances` if you name the parent by its instance id.
6. A dedicated parent instance role whose only application permission is `kms:Decrypt` and `kms:DescribeKey` on key 1, as its only managed policy and without inline policies.
7. A KMS administrator role without cryptographic use permissions.

Start from:

- `deployment/nitro/kms/enclave-recipient-key-policy.json.tmpl`
- `deployment/nitro/kms/artifact-signing-key-policy.json.tmpl`, for keys 2 and 3
- `deployment/nitro/iam/enclave-instance-role-policy.json.tmpl`

Only named administrators may hold `kms:PutKeyPolicy`: whoever can replace the policy can allow themselves everything it forbids. Do not add an account-root `kms:*` statement, `kms:CreateGrant`, `kms:ReEncryptFrom`, `kms:ReplicateKey`, a KMS grant, or any second decrypt path to the recipient key. Use a single-region symmetric key with non-exportable AWS KMS or CloudHSM material. `deploy.sh` rejects broad or unmeasured decrypt allowances, key/grant configurations that permit those bypasses, and any live grant on the recipient key.

The parent instance role can supply its temporary credentials to the enclave, but those credentials cannot obtain plaintext without a valid Nitro `Recipient` attestation matching the current PCRs.

## 2. Store the enclave secret bundle

Store a JSON object in Secrets Manager. It carries secrets only: its `env` accepts the names in `SECRET_ENV_VARS` (`scripts/nitro/secret_bundle.py`) and rejects every other name, because the bundle is not measured. URLs and behaviour settings, such as `PNT_GATEWAY_HOST`, the Stripe price ids and the plan limits, are build settings (section 3). Add the TLS files and leave deployment metadata to `deploy.sh`:

```json
{
  "env": {
    "PNT_JWT": "...",
    "OPENAI_API_KEY": "...",
    "XAI_API_KEY": "...",
    "CLAUDE_API_KEY": "...",
    "GOOGLE_API_KEY": "...",
    "STRIPE_SECRET_KEY": "...",
    "STRIPE_WEBHOOK_SECRET": "...",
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

These are all the secrets the app needs to start. `MCP_INTERNAL_SHARED_SECRET` and `MPP_INTERNAL_SHARED_SECRET` are optional: without them the internal MCP and MPP routes answer 500, and this deployment runs neither service (section 7).

If the build turns on Apple in-app purchases (section 3), the bundle also needs the App Store Connect key, as a third entry of `files`. Without it the enclave stops at start:

```json
{
  "apple_iap_private_key": {
    "path": "apple/apple_iap_key.p8",
    "encoding": "base64",
    "mode": "0600",
    "content": "BASE64_P8_KEY"
  }
}
```

If the app does not start, its error goes to `/dev/null`, so check the bundle before you store it in Secrets Manager, and delete the local copy afterwards:

```sh
python3 scripts/nitro/validate_secret_bundle.py --require-enclave-tls bundle.json
aws secretsmanager create-secret --region "$AWS_REGION" --name pryv/prod/nitro/enclave-config --secret-string file://bundle.json
```

A bundle may contain only these three files, each at its fixed path below the enclave’s secret root. Any other file id or path is rejected, so a bundle cannot plant runtime state.

Use a newly generated TLS private key that has never existed on the parent, in a parent snapshot, or in Caddy storage. Reusing the old parent-held key defeats the cutover even if it is later deleted. The certificate must cover `DOMAIN_NAME`. Its public key must be the key clients pin. Calculate curl’s pin format with:

```bash
pin="sha256//$(openssl x509 -in fullchain.pem -pubkey -noout \
  | openssl pkey -pubin -outform DER \
  | openssl dgst -sha256 -binary \
  | openssl base64 -A)"
```

Distribute that pin independently to every trusted client or gateway before sending sensitive traffic. Normal CA/hostname verification remains required in addition to the pin. The parent answers for the host name and could obtain a certificate of its own, so without the pin, or the [sealed channel](SEALED_INFERENCE.md), a client cannot tell it from the enclave:

- the web app's server checks the pin in `TEE_TLS_SPKI_PIN`, and the developer platform the pins in `PRIVATE_*_TLS_SPKI_PIN`. Set them, and change them with every new key;
- browsers and phones that connect directly cannot check a pin. They are protected only by the sealed channel.

## 3. Build in isolated CI

The builder is a Linux machine with Go 1.25 or newer, Docker, Nitro CLI 1.4 or newer, `syft`, AWS CLI, `jq`, `file`, Python 3, OpenSSL 3.5 or newer, AWS's `kmstool_enclave_cli` and `libnsm.so`, built from [its source](https://github.com/aws/aws-nitro-enclaves-sdk-c) as in `.github/workflows/enclave-boot.yml`, AWS's [kernel for enclaves](#the-enclaves-kernel), and access to the non-exportable signing KMS key. It must use a clean commit and a digest-pinned base image.

First write the settings file, a JSON object of strings. It is measured into the image and public, because anyone with the image can read it:

```json
{
  "PUBLIC_WEB_APP_URL": "https://www.example.com",
  "PRYV_ALLOWED_REDIRECT_ORIGINS": "https://www.example.com",
  "PRYV_ALLOWED_CORS_ORIGINS": "https://www.example.com",
  "RPC_URL": "https://rpc.example.com",
  "APPLE_IAP_ENABLED": "true",
  "APPLE_ISSUER_ID": "00000000-0000-0000-0000-000000000000",
  "APPLE_KEY_ID": "ABCDE12345",
  "APPLE_BUNDLE_ID": "com.example.app",
  "APPLE_APP_ID": "1234567890"
}
```

| Setting | Needed | Meaning |
|---|---|---|
| `PUBLIC_WEB_APP_URL` | always | The web app. Pages after a purchase, a cancellation or the billing portal link to it. For Pryv: `https://www.pryv.ai` |
| `PRYV_ALLOWED_REDIRECT_ORIGINS` | always | Origins that a payment may return to, separated by commas. Must include `PUBLIC_WEB_APP_URL` |
| `PRYV_ALLOWED_CORS_ORIGINS` | always | Origins whose pages may call the enclave from a browser, separated by commas |
| `APPLE_IAP_ENABLED` and the four other `APPLE_*` names | for Apple purchases | All five, plus `APPLE_ROOT_CERTS_PATH` below and the key file in the bundle (section 2). Leave all of them out if you sell nothing through Apple |
| `CLERK_ISSUER`, `CLERK_JWT_PUBLIC_KEY` | for sign-in in the mobile app | Measured, so nobody can swap the key. If Clerk's key is replaced, mobile sign-in stops until a release with the new key is approved |
| `RPC_URL` | for contract wallets | Trusted completely for their signatures: whoever controls it can authenticate as any wallet (`docs/SEALED_INFERENCE.md`) |

Without the first three the backend would refuse the web app and send buyers to `http://127.0.0.1:8743`, so the builder stops. It also refuses an incomplete set of Apple settings, any name with `SECRET` in it, `NITRO_*`, `AWS_*`, `LD_*`, `SSL_*` and similar names, a `*_URL` that is not `https://`, and the sandbox storage switches (`PNT_SANDBOX_*`, `PNT_ALLOW_CLIENT_SANDBOX_HEADER`): enclave storage is always production storage. [Configuration](CONFIGURATION.md) lists every further setting with its default; its last column says which ones belong here. Whatever is not in this file, the build variables below or the secret bundle keeps its default, and nothing on the parent can change it.

For Apple purchases, also download Apple's public root certificates (`.cer`) from <https://www.apple.com/pki/> into one directory and compare their fingerprints with the published ones. The builder copies them into the measured image. They are neither in this repository nor in the secret bundle.

After the `export` lines below and before the last command, check in the same shell that the release will reach every outside server ([what it checks](#outgoing-connections)). Do not build if it exits with 1:

```sh
python3 scripts/pqtls/check_dependencies.py
```

```bash
export PRYV_TRUSTED_BUILDER=1
export AWS_REGION=us-east-1
export DOMAIN_NAME=api.example.com
export PYTHON_BASE_IMAGE='python:3.12-slim-trixie@sha256:<digest>'
export NITRO_TLS_PROFILE=strict
export KMSTOOL_ENCLAVE_CLI_PATH=/secure/input/kmstool_enclave_cli
export LIBNSM_SO_PATH=/secure/input/libnsm.so
export NITRO_CLI_BLOBS=/secure/input/enclaves-blobs/build-X64/x86_64  # on Graviton: build-ARM64/aarch64
export EIF_SIGNING_CERT_PATH=/secure/input/eif-signing-cert.pem
export ENCLAVE_CONFIG_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/11111111-1111-1111-1111-111111111111'
export EIF_SIGNING_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/22222222-2222-2222-2222-222222222222'
export PQ_MANIFEST_SIGNING_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/33333333-3333-3333-3333-333333333333'
export EIF_BUILD_ROLE_ARN='arn:aws:iam::123456789012:role/pryv-isolated-eif-builder'
export TLS_SPKI_PIN_SHA256='sha256//<pin from section 2>'
export RELEASE_SECURITY_EPOCH="$(openssl rand -hex 16)"
export BUILD_IDENTITY='github-actions:release.yml@refs/heads/main'
export BUILD_WORKFLOW_URI='https://github.com/ORG/REPO/actions/runs/RUN_ID'
export SOURCE_REPOSITORY='https://github.com/ORG/REPO.git'
export ARTIFACT_OUTPUT_DIR=/secure/output/pryv-nitro
# Measured settings, written into deployment/nitro/release/enclave-runtime.json in the image:
export PNT_GATEWAY_HOST='gateway.example.com' STRIPE_PRICE_ID_BASIC='price_basic' STRIPE_PRICE_ID_PRO='price_pro'
export PLAN_MAX_USD_SPENT_FREE=1 PLAN_MAX_USD_SPENT_BASIC=10 PLAN_MAX_USD_SPENT_PRO=20
export ENCLAVE_SETTINGS_FILE=/secure/input/enclave-settings.json
# Only with APPLE_IAP_ENABLED:
export APPLE_ROOT_CERTS_PATH=/secure/input/apple-root-certs

./scripts/nitro/build_release_artifacts.sh
```

The image installs Python packages only from `requirements-enclave.lock`: 124 wheels, each with its version and hashes, with the versions that the tests run with. pip refuses a wheel with any other hash. After changing `requirements-enclave.txt`, run `python3 scripts/nitro/lock_requirements.py` and review the difference like code.

**The models are part of the image.** The build downloads the two [local text models](TEXT_PII_REDACTION_README.md#the-local-text-models) and the eleven [picture models](IMAGE_PII_REDACTION_README.md#what-it-needs), about 1.1 GB, from `huggingface.co` at the revisions named in `pii_model_files.py`, checks their SHA-256, and converts one of them to 8 bits, which needs about 2 GB of memory. The result has a fixed SHA-256 too, so a changed file stops the build. Then `scripts/nitro/check_detector.py` runs in the finished image without network, and the build stops unless names that only the models find are hidden. The enclave does not start without the models. `"PII_LOCAL_MODEL": "off"` in the settings file builds a release that works with the rules alone. It misses far more.

To use [Nym FT4 Q4](TEXT_PII_REDACTION_README.md#nym-ft4-q4), set `NYM_MODEL_PATH` on the build machine to the checkpoint directory and omit `PII_LOCAL_MODEL` from the settings file. The release builder copies only the three required files into the measured image and selects them in the runtime settings. The offline detector check verifies their digests before signing. The standard model downloads still run. Anyone who receives this image can extract the weights, so keep the image and build cache private.

The builder emits:

- `pryv-tee.eif`
- `describe-eif.json`
- `sbom.cdx.json`
- `release-manifest.json`
- `release-manifest.sig`
- `release-manifest.mldsa.sig`

The build refuses credentials that are not an STS session for `EIF_BUILD_ROLE_ARN`. The manifest binds that role, the clean source commit, unique release security epoch, EIF SHA-384/size, base-image digest, SBOM digest, `kmstool_enclave_cli`/`libnsm.so` digests, PCR0/PCR1/PCR2/PCR8, KMS key ARNs, build identity, and TLS SPKI pin. The EIF and manifest are signed with the KMS-held P-384 key; no private signing key is exported. Generate a new epoch for every release or secret/TLS rotation. Reuse an epoch only for the exact same release inputs. A rebuild does not give the same measurements today, because `apt` picks the Debian packages on the day of the build. Because the epoch is baked into the EIF, changing it creates new measurements and prevents a new envelope from being replayed to an older same-commit enclave.

### The enclave's kernel

An enclave runs AWS's Linux 6.6.79 of February 2025, with AWS's `init` and NSM driver. Download [`enclaves-blobs.txz`](https://github.com/aws/aws-nitro-enclaves-sdk-bootstrap/releases/tag/v6.6.79) and unpack it into `/secure/input`. The builder compares each file that the Nitro CLI takes from there with `deployment/nitro/enclave-kernel.sha256`, and accepts no other. AWS does not sign the set, but anyone can rebuild it: on 23 December 2026 the build of AWS's own workflow, run again on that tag, gave the same files, byte for byte. The Nitro CLI's own set, up to version 1.5.5 at least, is Linux 4.14.256 of January 2022.

**Nothing updates this kernel by itself.** Look for a newer release of AWS's set before each release of yours. To use one, replace the list of SHA-256 values, let `.github/workflows/enclave-boot.yml` start an enclave with it, and approve the new measurements: PCR0 and PCR1 change. How an enclave with this kernel ends after a crash has been seen only in the emulator, so [check it once](#8-mandatory-post-cutover-work) on a real parent.

### Required ML-DSA-65 manifest signature

Provision an independent, KMS-generated `ML_DSA_65` signing key under the isolated build-role policy. Configure its exact ARN as `PQ_MANIFEST_SIGNING_KMS_KEY_ARN` on both the builder and trusted operator. The builder needs OpenSSL 3.5+ for offline ML-DSA verification. Place `release-manifest.mldsa.sig` alongside the manifest when transferring artifacts to the operator.

Both signers sign the same raw manifest bytes. The operator authenticates both signatures against its configured KMS keys before provisioning secrets. A missing second signature, unexpected signer, failed verification, disabled signer, or unexpected grant blocks deployment. Rotate the operator's independently provisioned expected ARN with the signed release. Keep the old authorized release inputs available for rollback. Approve the exact release epoch through an independent channel before deployment. The operator must pin that value in `EXPECTED_RELEASE_SECURITY_EPOCH`, never derive it from the incoming manifest. The EIF itself always uses the Nitro-supported P-384 signature. Real KMS signing, key rotation and revocation require a staging rehearsal. [AWS KMS post-quantum keys](https://docs.aws.amazon.com/kms/latest/developerguide/pqkeys.html)

### Verified-only releases

Set `PRYV_REQUIRE_VERIFIED_INFERENCE=true` at build time for a verified-only service. Plaintext inference, PII preview and prompt-job routes then return `403 VERIFIED_INFERENCE_REQUIRED`, and inference is served only through the attested sealed channel (`POST /v3/sealed`, see `docs/SEALED_INFERENCE.md`). Omission or literal `false` permits ordinary inference. The secret bundle cannot override the measured value. Verified-only builds also refuse every legacy plaintext chat route and accept sealed previews and prompts only as encrypted chat V2 with `noSave: true`; `/v2` storage routes stay open.

Sealed-inference state starts empty on every boot: after materializing the bundle, the bootstrap creates `/tmp/nitro/sealed-<boot id>` (mode 0700, outside the secret root) for a fresh `NITRO_SEALED_BOOT_ID` and refuses to start if it exists. The enclave supervisor checks the sealed-inference key there every second and rotates or retires it when due. The two attestation endpoints (`/.well-known/pryv-sealed-key` and `/.well-known/pryv-attestation`) together run at most 4 NSM calls at a time per worker but have no request budget, because every connection reaches the enclave from 127.0.0.1 and one client could use it up.

### Limits before authentication

Inside the enclave, on every route:

- **Headers:** the TLS handshake and the headers must be complete 15 seconds after a request's first byte (`scripts/nitro/gunicorn_worker.py`), or the connection is closed.
- **Speed:** a body that stays below 32 KiB/s after its first 5 seconds, or completes no 16 KiB step for 10 seconds, is cut (`408`).
- **Size:** 1 MiB, except on the routes that take attachments (up to 105 MiB) and encrypted documents (17 MiB for a chat, 9 MiB for the history and the epoch inventory). A verified-only release takes attachments only through `/v3/sealed` (96 MiB) and reads none elsewhere.
- **Memory:** a worker holds at most 192 MiB of the parts of bodies beyond their first MiB, and refuses more with `503` after 10 seconds. Small requests need none of it. A JSON body may hold 250,000 values plus one for every 32 bytes, and a sealed request a few hundred, because a body of tiny values takes 30 to 50 times its size once parsed.

These limits are global, because every connection reaches the enclave from 127.0.0.1. They protect memory and bound how long one request can hold one of the 64 threads. They cannot tell one client from another. Limits per client belong at the edge:

- **Direct clients:** the parent's HAProxy (`deployment/nitro/haproxy/pryv-tls-passthrough.cfg.tmpl`) passes TLS through and cannot see paths, so it limits connections: 32 open and 100 new in ten seconds per address, and only connections that send a TLS client hello within 5 seconds reach the enclave. The template explains the numbers. Several addresses together can still occupy the enclave; that needs protection in front of the parent.
- **Servers that speak for many users**, above all the web app's own proxy (`TEE_ENCLAVE_URL` in `pryv-chat-ui`), would share one address's 32 connections. Before the cutover, put their addresses into `/etc/haproxy/pryv-trusted-sources.lst` on the parent, one per line, and run `systemctl reload haproxy`. The deploy creates the file empty and never changes it. A host without fixed outgoing addresses cannot be listed. Then choose higher numbers in the template, or accept that heavy web traffic from one address is refused.
- **Web proxy:** `lib/tee/sealed-proxy.ts` in `pryv-chat-ui` (routes `/api/tee/sealed-key` and `/api/tee/sealed`) applies per-wallet limits before contacting the enclave. Keep them.

The parent controls HAProxy, so these limits are about availability; no confidentiality property depends on them.

### Media parsers

Pictures, PDFs and videos are opened by programs of their own, never by the app: `media_decoder.py` (Pillow, PDFium, pypdf), `picture_reader.py` (OpenCV, ONNX Runtime), exiftool, ffprobe and ffmpeg. The image has 16 users for them, the members of the group `pryvmedia`. Each file that is worked on gets one of them to itself, in a root-owned sandbox without network, access to other processes or the NSM, and with limits for memory, time and output. The two workers take at most two pictures and two PDFs each at once, so 16 users leave room for videos and metadata. With more than four workers, raise the number of users in `Dockerfile.nitro` too: a file that finds no free user within 20 seconds gets `503 MEDIA_UNAVAILABLE`.

`GET /health/presidio` must show `mediaIsolated: true` and `mediaDisabled: false`. If a job leaves a process behind, media processing stays off (`503 MEDIA_UNAVAILABLE`, `mediaDisabled: true`) until the enclave restarts. When you change `Dockerfile.nitro`, keep the users and the sudo rule in `/etc/sudoers.d/pryv-media`, `/usr/bin/sudo` at mode 4750 `root:appuser` as the only setuid file, `NITRO_MEDIA_GROUP`, and the packages `sudo` and `procps`: in enclave mode the app opens no file rather than open it outside the sandbox. The builder lets a hostile program try to get out of every image before it is signed. The same by hand:

```sh
docker run --rm --security-opt seccomp=unconfined --volume "$PWD/tests:/tests:ro" <image> python3 /tests/media_isolation.py
```

The bootstrap closes `/dev/nsm` to everyone but root and the app group, and the app refuses to start if it is open. In the emulated enclave, with AWS's own driver, `ls -l /dev/nsm` shows `crw-rw---- 1 root appuser`, and the sandbox holds there too (`tests/enclave_boot.py`).

**What remains:** the sandbox relies on [the enclave's kernel](#the-enclaves-kernel). [Media parsers](SEALED_INFERENCE.md#media-parsers) has the details.

### TLS profiles

The public connection passes through HAProxy and vsock to Gunicorn inside the EIF. Python must link to OpenSSL 3.5.6 or newer. The release builder probes both profiles with an independent Go client inside the container before signing. Manifest schema 2 records the selected profile, preferred group, image ID, Python version and linked OpenSSL version.

| Measured profile | Fresh connection from a hybrid-capable client | Classical client |
|---|---|---|
| `compatibility` (explicit legacy cohort) | Prefers TLS 1.3 with `X25519MLKEM768` (group 4588) | Accepts X25519 and supported TLS 1.2 clients |
| `strict` (default) | Requires TLS 1.3 with group 4588 and disables session tickets | Rejects the handshake. That includes iPhones and iPads before iOS 26 |

Keep any compatibility cohort on a separate DNS name and release. Set `NITRO_TLS_PROFILE=strict` on the isolated builder and `EXPECTED_NITRO_TLS_PROFILE=strict` on its operator. Both default to `strict`. The profile is measured into the EIF. Changing it requires new PCR approval. The secret bundle cannot select or override it.

#### Outgoing connections

The app applies the same profile to every connection it opens. In a strict release every server below must offer TLS 1.3 with `X25519MLKEM768`, or the feature fails; TLS 1.2 is off completely. One server is exempt: [Pinata's API](#pinatas-api). In a compatibility release the enclave prefers the hybrid group, and TLS 1.3 is the minimum for the model, storage and Stripe clients (`PRYV_OUTBOUND_MIN_TLS_VERSION=TLSv1.2` as a measured setting lowers it).

The last column says what each server answered on 2026-12-22 to a client that offers only `X25519MLKEM768`. This can change on any day, in both directions.

| Host | Used for | Receives | Hybrid |
|---|---|---|---|
| `api.openai.com`, `api.anthropic.com`, `generativelanguage.googleapis.com`, `api.x.ai` | Answers | Redacted prompts, pictures and tables | Yes |
| `uploads.pinata.cloud` | Saving | Encrypted chats, older plaintext chats, account records | Yes |
| `PNT_GATEWAY_HOST` | Loading | The same | Yes for `gateway.pinata.cloud` and four `*.mypinata.cloud` gateways. Check your own |
| `api.pinata.cloud` | Finding, opening and deleting what is stored | The storage token, ids and file names. [No contents](#pinatas-api) | **No.** Exempt |
| `api.stripe.com` | Prices, checkout, billing portal, subscriptions | Price, customer and subscription ids, the salted account id | Yes |
| `api.storekit.apple.com`, `api.storekit-sandbox.apple.com` | Apple purchases | Transaction ids | Yes |
| `ocsp.apple.com`, plain HTTP on port 80 | Whether Apple revoked a certificate of a purchase | Serial numbers of Apple's certificates. The answers are signed | No TLS |
| The host of `RPC_URL` | Sign-in with contract wallets | Wallet address, message hash, signature | Yes for Alchemy, Ankr, Cloudflare, PublicNode and thirdweb. **No for Infura** |
| `openaipublic.blob.core.windows.net` | Tokenizer tables of OpenAI models, downloaded on first use | Nothing | **No.** An enclave does not ask for it, because its image already contains the table |
| `api.pinata.cloud`, `gateway.pinata.cloud` and `PNT_GATEWAY_HOST`, the only hosts whose pictures a client may link to | Downloading the picture before redaction | The picture's address | As above. Pictures are not exempt |

**An enclave asks for no other server.** Its own end of the way out (`scripts/nitro/vsock_forwarder.py`) compares each request with the list in `scripts/nitro/outgoing.py`, plus the gateway and the RPC server of the measured settings, and refuses the rest with 403. So a library cannot report to its maker. Whoever adds a server to the code has to add it there, or the tests fail. This stops ordinary programs. One that was written against this enclave could open vsock itself.

All of them go through the parent's proxy (`scripts/nitro/http_connect_proxy.py`). It connects only to public addresses on ports 80 and 443, passes TLS through, and forwards unencrypted requests to `ocsp.apple.com` alone. `tests/enclave_boot.py` fails if an enclave that starts and redacts a text asks for any other server.

**Check every server before each strict build,** in the shell with the settings of the build. Any machine will do whose Python links to OpenSSL 3.5 or newer:

```sh
python3 scripts/pqtls/check_dependencies.py
```

It opens one or a few TLS connections to each server as the strict profile does, and sends nothing. Exit status 1 means that the release could not reach a server it needs. Add other hosts as arguments. The tests of this repository never leave the machine, so nothing else notices when a server changes. Also use each enabled integration once in staging before you promote a release.

##### Pinata's API

**You can do without Pinata:** [storage/cloudflare](../storage/cloudflare/README.md) offers the same API with post-quantum key exchange, so put `"PRYV_CLASSICAL_TLS_HOSTS": ""` into the settings file with it. The rest of this section is about Pinata itself.

On 2026-12-22 `api.pinata.cloud` refused a client that offers only `X25519MLKEM768`, and chose X25519 on TLS 1.3 when it had the choice. A strict release that insisted could neither save nor load a chat, so this host is exempt by default, as narrowly as possible:

- Only the storage client's connections to this one host are exempt. Uploads, downloads, linked pictures, model providers and sign-in still refuse classical key exchange.
- The enclave asks for the hybrid group first. If that fails, it uses X25519 for the next ten minutes. So it changes to hybrid by itself once Pinata can. Whoever can block the first attempt can keep the connection classical.
- TLS 1.3 and a valid certificate are required either way.
- `/.well-known/pryv-capabilities` names the exempt hosts in `classicalTlsHosts`.

When the check reports `hybrid` for `api.pinata.cloud`, switch the exemption off: put `"PRYV_CLASSICAL_TLS_HOSTS": ""` into the settings file.

Someone who records these connections today and has a quantum computer later can read:

- the storage token (`PNT_JWT`), which goes with every request;
- account ids (salted hashes), ids of chats, prompt jobs, requests and account keys, revisions, the ids and peppered hashes of API keys, the months of billing records, and for buyers through Apple the transaction ids and Apple's random account token;
- file names, sizes, times and content ids, which are hashes of the stored file. The names are the same for every user, except that a prompt job's name holds its id;
- links that each open one file for 30 minutes. They have long expired by then.

No contents of a file are among them. But **the token opens everything in storage for as long as it is valid**: whoever has it can list, read, change and delete. Encrypted chats stay encrypted. Account records and older plaintext chats are readable. A token that was revoked before somebody decrypts the recording gives them nothing. So:

- **Replace the token with every release, and at least every three months.** Create the new key at Pinata, put it into the secret bundle, release with a new epoch as for every secret, check that a chat loads, then revoke the old key at Pinata.
- Give it only the scopes `org:files:write` and `org:groups:write`. According to [Pinata's documentation](https://docs.pinata.cloud/account-management/api-keys) they include reading. This was not tried with a real key, so test it in staging. An admin key could also create further keys, and those would survive its own revocation.

##### Stripe

A strict release reaches Stripe: since 2026-12-22 at the latest, `api.stripe.com` accepts clients that offer only the hybrid group. It needs no exemption, and none is on. Should Stripe go back, `"PRYV_CLASSICAL_TLS_HOSTS": "api.pinata.cloud,api.stripe.com"` exempts it too, in the same way. The value replaces the default, so name every exempt host. The builder and the app refuse all other hosts. Someone who records exempt connections to Stripe could one day read the Stripe key and the ids in the table, but no chats or files, because Stripe never receives them.

##### AWS KMS at boot

KMS accepts hybrid key exchange (`kms.us-east-1.amazonaws.com` and `kms.us-west-2.amazonaws.com`, measured on 2026-12-22). But `kmstool_enclave_cli` has its own TLS stack, so the profile does not apply to it. In its current source it uses classical key exchange, and KMS wraps the data key for the enclave with RSA-2048. Someone who records that connection and keeps the envelope file from the parent could one day recover the secret bundle. No chat depends on it, because the sealing key is made inside the enclave. Rotate the bundle's secrets, and look at `tlsDetails.keyExchange` in CloudTrail.

#### Checking the public connection

The operator needs Go 1.25 or newer. The deploy procedure builds the probe for the operator and the parent. The parent tests its loopback ingress before cleanup and the operator tests the public endpoint. Both verify the certificate chain, hostname and signed SPKI pin, then check default, forced hybrid and forced classical offers on separate connections. Only the forced hybrid connection sends the health request. To repeat from a trusted staging client:

```sh
(cd scripts/pqtls && go run . -url "https://${DOMAIN_NAME}/health/presidio" \
  -pin "$TLS_SPKI_PIN_SHA256" -profile "${EXPECTED_NITRO_TLS_PROFILE:-strict}")
```

Public discovery at `/.well-known/pryv-capabilities` reports the configured profile, the hosts exempt from it, online encrypted archive writer versions and whether client-verified inference is available. Discovery is advisory. Clients must decide their required policy independently and authenticate their own handshake.

For a private staging CA, configure `SSL_CERT_FILE` with the independently supplied CA bundle. Run each probe against the intended terminator. A TLS policy or SPKI pin alone cannot establish fresh client-verified Nitro identity. That comes from the attested sealed channel (`/v3/sealed`, see `docs/SEALED_INFERENCE.md`), not from TLS. Nitro evidence, P-384 release signatures, WebPKI, wallet signatures, and AWS KMS recipient wrapping retain their existing authentication and key-management dependencies.

[OpenSSL group selection](https://docs.openssl.org/3.5/man3/SSL_CTX_set1_curves/) · [AWS KMS recipient wrapping](https://docs.aws.amazon.com/kms/latest/APIReference/API_RecipientInfo.html)

## 4. Approve the measured release

Review the artifact, SBOM, provenance, and all four PCRs. Replace `__PCR0__`, `__PCR1__`, `__PCR2__`, and `__PCR8__` in the recipient-key policy with the manifest values. Replace the role placeholders and apply the policy through the separately controlled infrastructure process. Sealed-inference clients accept the release only after you sign a release policy for its PCRs and epoch (`docs/SEALED_INFERENCE.md`). The policy tool reads only manifests whose `release-manifest.sig` and `release-manifest.mldsa.sig` verify against the pinned manifest signer keys.

Do not deploy until the live policy contains exactly one `kms:Decrypt` allowance, for the dedicated enclave instance role, with all five comparisons (`ImageSha384`, PCR0, PCR1, PCR2, and PCR8), and the key has zero grants. `deploy.sh` fetches and validates the live default policy and grant list before uploading anything.

## 5. Deploy the immutable release

The parent is a dedicated Amazon Linux 2023 instance that was launched with Nitro Enclaves enabled. It needs at least 6 vCPUs, 4 of them for the enclave, and the enclave's `ENCLAVE_MEMORY_MIB` (10240 by default) besides its own memory. The Nitro CLI starts no enclave with less than four times the size of its EIF, which is not compressed. This one has about 2,190 MiB, so the least is about 8,800, and `deploy.sh` checks it before it uploads anything. The enclave's memory holds the unpacked image, about 2.3 GB, and two workers of up to 1.4 GB each with the text models. Right after the start 5 GB are in use. Photos and uploads come on top. The installer adds the Nitro CLI, HAProxy and socat. Ubuntu 22.04 and 24.04 work only after you build and install `nitro-cli` and `vsock-proxy` from source, because Ubuntu does not package them.

Give the parent an [Elastic IP address](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/elastic-ip-addresses-eip.html) and point `DOMAIN_NAME` to it. A public address that AWS assigned by itself goes back to AWS when the instance stops. To retire a server, delete its DNS records first, wait until their time to live has passed, and only then release the address. Whoever holds an address that a name still points to can get a valid certificate for that name. Clients that neither pin the TLS key nor verify the enclave would send their API keys, tokens and messages there.

The trusted operator needs AWS CLI, Go 1.25 or newer, `jq`, OpenSSL, `curl`, `ssh`, `scp`, and a Python with the `cryptography` package, either as `.venv/bin/python` in this checkout or named in `DEPLOY_PYTHON`. Run from the same clean, reviewed commit represented in the manifest:

```bash
export AWS_REGION=us-east-1
export EC2_HOST=ec2-12-34-56-78.compute-1.amazonaws.com
# or: export EC2_INSTANCE_ID=i-0123456789abcdef0
export SSH_USER=ec2-user
export SSH_IDENTITY_FILE="$HOME/.ssh/pryv-nitro.pem"
export DOMAIN_NAME=api.example.com
export ENCLAVE_SECRET_ID=pryv/prod/nitro/enclave-config
export ENCLAVE_CONFIG_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/11111111-1111-1111-1111-111111111111'
export ENCLAVE_INSTANCE_ROLE_ARN='arn:aws:iam::123456789012:role/pryv-enclave'
export ENCLAVE_INSTANCE_ROLE_POLICY_ARN='arn:aws:iam::123456789012:policy/pryv-enclave-kms-only'
export EIF_SIGNING_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/22222222-2222-2222-2222-222222222222'
export PQ_MANIFEST_SIGNING_KMS_KEY_ARN='arn:aws:kms:us-east-1:123456789012:key/33333333-3333-3333-3333-333333333333'
export EIF_BUILD_ROLE_ARN='arn:aws:iam::123456789012:role/pryv-isolated-eif-builder'
export EXPECTED_NITRO_TLS_PROFILE=strict
export EXPECTED_RELEASE_SECURITY_EPOCH='<independently-approved-32-hex-release-epoch>'
export EIF_ARTIFACT_PATH=/secure/output/pryv-nitro/pryv-tee.eif
export EIF_MANIFEST_PATH=/secure/output/pryv-nitro/release-manifest.json
export EIF_MANIFEST_SIGNATURE_PATH=/secure/output/pryv-nitro/release-manifest.sig
export EIF_DESCRIBE_PATH=/secure/output/pryv-nitro/describe-eif.json
export EIF_SBOM_PATH=/secure/output/pryv-nitro/sbom.cdx.json
export PRYV_DEDICATED_HOST=1

aws login
./deploy.sh
```

`deploy.sh` also reads an `.env` file in this checkout, and a value in it, even an empty one, wins over an exported one. Deploy from a checkout without a development `.env`, or point `PRYV_DOTENV_PATH` to a file that holds only deployment values.

`PRYV_DEDICATED_HOST=1` is an explicit authorization for the successful cutover to remove old Pryv releases, Caddy certificate storage/configuration, legacy service environments, old staging trees, and Docker images/volumes. Do not set it on a shared host.

Before upload, the operator also verifies that the live signing key is an enabled non-exportable P-384 key, that exactly the approved isolated build role can sign, and that the signing key has no grants. The operator fetches the secret only into a mode-0700 temporary directory, adds release binding metadata, validates it, encrypts it with AES-256-GCM under a random local data key, and uses KMS only to encrypt that 32-byte key. Plaintext and the local data key are erased before upload. The parent receives only the authenticated envelope.

The parent runtime archive contains only the bridge/proxy/install scripts and service templates. It does not contain `app.py`, MCP/MPP source, tests, docs, dotenv files, or credentials.

## 6. Cutover behavior

The remote installer:

1. Rejects symlinks and unsafe/predictable staging inputs.
2. Verifies that the parent has the expected dedicated instance role, and installs the Nitro CLI, HAProxy and socat if the Nitro CLI is missing.
3. Verifies the EIF digest, size, signed manifest fields, and PCRs using the parent Nitro CLI.
4. Installs the prebuilt EIF without Docker or signing material.
5. Disables Caddy and the parent MCP/MPP services.
6. Starts KMS/egress/bridge services, then the enclave.
7. Starts HAProxy as TCP pass-through on port 443.
8. Requires a CA-valid, hostname-valid health response with the KMS-signed SPKI pin.
9. Fails closed by stopping public ingress if cutover fails; it does not restore parent TLS.
10. Scrubs legacy host material only after the pinned health check succeeds.

**If the enclave stops later:** the app's end is the enclave's end. `pryv-enclave.service` notices within about 30 seconds, and systemd starts a new enclave after another 10. In the emulator the next one served about 90 seconds after a crash. Requests that were running are lost, and sealed-inference clients fetch a new key. `systemctl status pryv-enclave` shows the state and `journalctl -u pryv-enclave` every stop, also of an enclave that cannot start and is tried again and again. The app's own error is not there, because the enclave discards all output. Watch the health address from outside as well (`scripts/pqtls`, section 3): nothing here sends an alert.

The pinned health response is also proof that the enclave obtained the TLS private key. Since that key is inside the authenticated envelope, success requires KMS to have accepted the measured recipient attestation.

## 7. Feature impact

This deployment disables the [MCP sidecar](MCP_REMOTE_SIDECAR.md) and the [machine-payment gateway](MPP_README.md), and it is the only supported production deployment. Neither is available in production today. Requests for those surfaces must remain unavailable until the services are moved into the measured enclave behind its TLS endpoint. Re-enabling their old systemd units or Caddy routes reopens the critical plaintext boundary.

## 8. Mandatory post-cutover work

The host script cannot reach external backups or safely rotate account identifiers. After a successful production-equivalent cutover:

- if `DOMAIN_NAME` is new, point Stripe's webhook to `https://<DOMAIN_NAME>/stripe/webhook` and Apple's server notifications (version 2) to `https://<DOMAIN_NAME>/apple-iap/notifications`. **A strict release never receives Stripe's events directly:** on 2026-12-29 Stripe's sender offered no hybrid key exchange, and every delivery failed with a TLS error. Point the webhook to a server that offers classical TLS and passes the body and the `Stripe-Signature` header on unchanged. The enclave checks the signature, so that server need not be trusted. The web app has such a relay at `/api/tee/stripe-webhook`. `STRIPE_WEBHOOK_SECRET` in the bundle must be the secret of that webhook;
- make one real purchase of each kind, and check that the web app can open the billing portal and comes back;
- stop the enclave once with `nitro-cli terminate-enclave --all` on the parent, and confirm that the health check succeeds again within a few minutes;
- after a change of the [enclave's kernel](#the-enclaves-kernel), check on a real parent that an enclave ends together with its program. Only then does systemd replace one whose app has crashed. Build an EIF from any small image whose command ends after a few seconds, with the same `NITRO_CLI_BLOBS`, start it, and see it disappear from `nitro-cli describe-enclaves` within a minute;
- delete old EC2 snapshots, AMIs, host backups, CI artifacts, and copied staging bundles that may contain dotenv data;
- rotate model-provider, Pinata, Stripe, Apple, OAuth, internal-service, and TLS credentials exposed by the old path;
- coordinate `WALLET_HASH_SALT` migration so account identifiers remain resolvable;
- coordinate `API_KEY_INDEX_PEPPER` migration and reissue or reindex API keys;
- count the answers that earlier versions kept in job records with `python scripts/ops/clean_prompt_jobs.py`, and delete them with `--apply` once the count looks right. Deleting a chat or an account removes them too, but chats deleted before this version left theirs behind;
- remove the old decrypt policy;
- confirm CloudTrail decrypt events include the expected recipient measurements;
- verify the live endpoint from at least one production client using both CA/hostname validation and the signed SPKI pin.

The tests in this repository do not replace these checks. A deployment is finished only after the live KMS-policy check, a production-equivalent cutover, the inspection of storage, and the rotation of credentials.
