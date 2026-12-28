#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

# This script is intentionally for an isolated CI builder, never the deploy host.
# It emits a signed EIF, SBOM, KMS-signed manifest, and detached manifest signature.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
AWS_REGION="${AWS_REGION:-us-east-1}"
ARTIFACT_OUTPUT_DIR="${ARTIFACT_OUTPUT_DIR:-${REPO_ROOT}/artifacts/nitro}"
EIF_OUTPUT_NAME="${EIF_OUTPUT_NAME:-pryv-tee.eif}"
DOCKER_IMAGE_NAME="${DOCKER_IMAGE_NAME:-pryv-tee-nitro-builder}"
PYTHON_BASE_IMAGE="${PYTHON_BASE_IMAGE:-}"
KMSTOOL_ENCLAVE_CLI_PATH="${KMSTOOL_ENCLAVE_CLI_PATH:-}"
LIBNSM_SO_PATH="${LIBNSM_SO_PATH:-}"
NITRO_CLI_BLOBS="${NITRO_CLI_BLOBS:-}"
EIF_SIGNING_CERT_PATH="${EIF_SIGNING_CERT_PATH:-}"
EIF_SIGNING_KMS_KEY_ARN="${EIF_SIGNING_KMS_KEY_ARN:-}"
EIF_BUILD_ROLE_ARN="${EIF_BUILD_ROLE_ARN:-}"
PQ_MANIFEST_SIGNING_KMS_KEY_ARN="${PQ_MANIFEST_SIGNING_KMS_KEY_ARN:-}"
ENCLAVE_CONFIG_KMS_KEY_ARN="${ENCLAVE_CONFIG_KMS_KEY_ARN:-}"
TLS_SPKI_PIN_SHA256="${TLS_SPKI_PIN_SHA256:-}"
RELEASE_SECURITY_EPOCH="${RELEASE_SECURITY_EPOCH:-}"
BUILD_WORKFLOW_URI="${BUILD_WORKFLOW_URI:-${GITHUB_SERVER_URL:-}/${GITHUB_REPOSITORY:-}/actions/runs/${GITHUB_RUN_ID:-}}"
BUILD_IDENTITY="${BUILD_IDENTITY:-${GITHUB_WORKFLOW_REF:-}}"
SOURCE_REPOSITORY="${SOURCE_REPOSITORY:-$(git -C "$REPO_ROOT" remote get-url origin 2>/dev/null || true)}"
DOMAIN_NAME="${DOMAIN_NAME:-}"
APP_PORT="${APP_PORT:-5000}"
NITRO_TLS_PROFILE="${NITRO_TLS_PROFILE:-strict}"
PARENT_EGRESS_PROXY_PORT="${PARENT_EGRESS_PROXY_PORT:-3128}"
PARENT_CREDENTIALS_VSOCK_PORT="${PARENT_CREDENTIALS_VSOCK_PORT:-7000}"
PARENT_SECRET_BUNDLE_VSOCK_PORT="${PARENT_SECRET_BUNDLE_VSOCK_PORT:-7001}"
KMS_PROXY_PORT="${KMS_PROXY_PORT:-8000}"
# Measured settings: the secret bundle carries only secrets, so every endpoint, price, limit and
# behaviour setting is fixed here and becomes part of the image (enclave-runtime.json).
PNT_GATEWAY_HOST="${PNT_GATEWAY_HOST:-}"
STRIPE_PRICE_ID_BASIC="${STRIPE_PRICE_ID_BASIC:-}"
STRIPE_PRICE_ID_PRO="${STRIPE_PRICE_ID_PRO:-}"
PLAN_MAX_USD_SPENT_FREE="${PLAN_MAX_USD_SPENT_FREE:-}"
PLAN_MAX_USD_SPENT_BASIC="${PLAN_MAX_USD_SPENT_BASIC:-}"
PLAN_MAX_USD_SPENT_PRO="${PLAN_MAX_USD_SPENT_PRO:-}"
# JSON object of further non-secret settings (string values): the web app's address and origins, and
# optional ones such as RPC_URL or Apple IAP (validate_release_settings in secret_bundle.py).
ENCLAVE_SETTINGS_FILE="${ENCLAVE_SETTINGS_FILE:-}"
# Directory with Apple's public root certificates (.cer), measured into the image. Required for Apple IAP.
APPLE_ROOT_CERTS_PATH="${APPLE_ROOT_CERTS_PATH:-}"

log() { printf '[nitro-build] %s\n' "$*"; }
die() { printf '[nitro-build] error: %s\n' "$*" >&2; exit 1; }

require_tool() {
  command -v "$1" >/dev/null 2>&1 || die "Missing required builder tool: $1"
}

require_value() {
  [[ -n "${!1:-}" ]] || die "$1 is required."
}

cleanup() {
  local exit_code=$?
  if [[ -n "${BUILD_TMP_DIR:-}" && -d "$BUILD_TMP_DIR" ]]; then
    rm -rf -- "$BUILD_TMP_DIR"
  fi
  if [[ -n "${IMAGE_TAG:-}" ]] && command -v docker >/dev/null 2>&1; then
    docker image rm "$IMAGE_TAG" >/dev/null 2>&1 || true
  fi
  exit "$exit_code"
}
trap cleanup EXIT

[[ "${PRYV_TRUSTED_BUILDER:-0}" == "1" ]] || die "Set PRYV_TRUSTED_BUILDER=1 only in the isolated release builder."
[[ "${PRYV_DEPLOY_PARENT:-0}" != "1" ]] || die "Release builds are forbidden on the deploy parent."

for tool_name in aws docker file git go jq nitro-cli openssl python3 sha256sum sha384sum syft; do
  require_tool "$tool_name"
done
for variable_name in \
  PYTHON_BASE_IMAGE \
  KMSTOOL_ENCLAVE_CLI_PATH \
  LIBNSM_SO_PATH \
  NITRO_CLI_BLOBS \
  EIF_SIGNING_CERT_PATH \
  PQ_MANIFEST_SIGNING_KMS_KEY_ARN \
  EIF_SIGNING_KMS_KEY_ARN \
  EIF_BUILD_ROLE_ARN \
  ENCLAVE_CONFIG_KMS_KEY_ARN \
  TLS_SPKI_PIN_SHA256 \
  RELEASE_SECURITY_EPOCH \
  BUILD_WORKFLOW_URI \
  BUILD_IDENTITY \
  SOURCE_REPOSITORY \
  DOMAIN_NAME \
  PNT_GATEWAY_HOST \
  STRIPE_PRICE_ID_BASIC \
  STRIPE_PRICE_ID_PRO \
  PLAN_MAX_USD_SPENT_FREE \
  PLAN_MAX_USD_SPENT_BASIC \
  PLAN_MAX_USD_SPENT_PRO \
  ENCLAVE_SETTINGS_FILE; do
  require_value "$variable_name"
done
ENCLAVE_SETTINGS_JSON="$(python3 - "$REPO_ROOT" "$ENCLAVE_SETTINGS_FILE" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1])
from scripts.nitro.secret_bundle import SecretBundleError, validate_release_settings
try:
    print(json.dumps(validate_release_settings(json.load(open(sys.argv[2], encoding="utf-8")))))
except (OSError, ValueError, SecretBundleError) as exc:
    raise SystemExit(f"[nitro-build] {exc}")
PY
)" || die "ENCLAVE_SETTINGS_FILE is invalid."
if jq -e '(.APPLE_IAP_ENABLED // "") | test("^\\s*(1|true|yes|on)\\s*$"; "i")' <<<"$ENCLAVE_SETTINGS_JSON" >/dev/null; then
  require_value APPLE_ROOT_CERTS_PATH
fi
if [[ -n "$APPLE_ROOT_CERTS_PATH" ]]; then
  for apple_root in "$APPLE_ROOT_CERTS_PATH"/*.cer; do
    openssl x509 -inform DER -in "$apple_root" -noout -checkend 2592000 >/dev/null || die "Invalid Apple root certificate: $apple_root"
  done
  ENCLAVE_SETTINGS_JSON="$(jq -c '. + {APPLE_ROOT_CERT_DIR: "/app/deployment/nitro/release/apple-root-certs"}' <<<"$ENCLAVE_SETTINGS_JSON")"
fi

[[ "$NITRO_TLS_PROFILE" =~ ^(compatibility|strict)$ ]] || die "Unsupported NITRO_TLS_PROFILE."
[[ "$PYTHON_BASE_IMAGE" =~ @sha256:[0-9a-f]{64}$ ]] || die "PYTHON_BASE_IMAGE must be pinned by sha256 digest."
[[ "$RELEASE_SECURITY_EPOCH" =~ ^[0-9a-f]{32}$ ]] || die "RELEASE_SECURITY_EPOCH must be 32 lowercase hexadecimal characters."
[[ "$EIF_BUILD_ROLE_ARN" =~ ^arn:(aws|aws-us-gov|aws-cn):iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$ ]] || die "EIF_BUILD_ROLE_ARN must be an IAM role ARN."
[[ -f "$KMSTOOL_ENCLAVE_CLI_PATH" ]] || die "Missing kmstool_enclave_cli: $KMSTOOL_ENCLAVE_CLI_PATH"
[[ -f "$LIBNSM_SO_PATH" ]] || die "Missing libnsm.so: $LIBNSM_SO_PATH"
[[ -f "$EIF_SIGNING_CERT_PATH" ]] || die "Missing EIF signing certificate: $EIF_SIGNING_CERT_PATH"
[[ "$(od -An -t x1 -N4 "$KMSTOOL_ENCLAVE_CLI_PATH" | tr -d ' \n')" == "7f454c46" ]] || die "kmstool_enclave_cli must be a real ELF binary."
file "$KMSTOOL_ENCLAVE_CLI_PATH" | grep -Eq 'ELF 64-bit.*(x86-64|aarch64|ARM aarch64)' || die "Unsupported kmstool_enclave_cli architecture."
[[ "$(od -An -t x1 -N4 "$LIBNSM_SO_PATH" | tr -d ' \n')" == "7f454c46" ]] || die "libnsm.so must be a real ELF library."
file "$LIBNSM_SO_PATH" | grep -Eq 'ELF 64-bit.*(x86-64|aarch64|ARM aarch64)' || die "Unsupported libnsm.so architecture."
# nitro-cli reads these files. Without the variable it would take its own: Linux 4.14.256 of January 2022.
(cd "$NITRO_CLI_BLOBS" && sed -n "s|$(uname -m)/||p" "$REPO_ROOT/deployment/nitro/enclave-kernel.sha256" | sha256sum --check --quiet) || \
  die "NITRO_CLI_BLOBS must hold the files of deployment/nitro/enclave-kernel.sha256."
chmod u+x "$NITRO_CLI_BLOBS/linuxkit"  # in AWS's archive this program has lost the right to run
openssl x509 -in "$EIF_SIGNING_CERT_PATH" -noout -checkend 2592000 >/dev/null || die "EIF signing certificate expires within 30 days."

if [[ -n "$(git -C "$REPO_ROOT" status --porcelain=v1 --untracked-files=all)" ]]; then
  die "The release builder requires a clean tracked and untracked worktree."
fi
SOURCE_COMMIT="$(git -C "$REPO_ROOT" rev-parse HEAD)"
[[ "$SOURCE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "Unable to resolve a full source commit."

BUILDER_CALLER_IDENTITY="$(aws sts get-caller-identity --output json)" || die "AWS builder credentials are not valid."
BUILDER_CALLER_ARN="$(jq -er '.Arn' <<<"$BUILDER_CALLER_IDENTITY")"
BUILDER_CALLER_ACCOUNT="$(jq -er '.Account' <<<"$BUILDER_CALLER_IDENTITY")"
EXPECTED_BUILD_ACCOUNT="$(cut -d: -f5 <<<"$EIF_BUILD_ROLE_ARN")"
EXPECTED_BUILD_ROLE_NAME="${EIF_BUILD_ROLE_ARN##*/}"
[[ "$BUILDER_CALLER_ACCOUNT" == "$EXPECTED_BUILD_ACCOUNT" ]] || die "Builder caller account does not match EIF_BUILD_ROLE_ARN."
[[ "$BUILDER_CALLER_ARN" == arn:*:sts::"${EXPECTED_BUILD_ACCOUNT}":assumed-role/"${EXPECTED_BUILD_ROLE_NAME}"/* ]] || \
  die "The release build must run under the approved isolated build role."

SIGNING_KEY_METADATA="$(aws kms describe-key --region "$AWS_REGION" --key-id "$EIF_SIGNING_KMS_KEY_ARN" --output json)"
[[ "$(jq -r '.KeyMetadata.KeyUsage' <<<"$SIGNING_KEY_METADATA")" == "SIGN_VERIFY" ]] || die "EIF signing key must have SIGN_VERIFY usage."
[[ "$(jq -r '.KeyMetadata.KeySpec' <<<"$SIGNING_KEY_METADATA")" == "ECC_NIST_P384" ]] || die "EIF signing key must be ECC_NIST_P384."
[[ "$(jq -r '.KeyMetadata.Origin' <<<"$SIGNING_KEY_METADATA")" != "EXTERNAL" ]] || die "EIF signing key must be non-exportable AWS KMS/HSM material."
[[ "$(jq -r '.KeyMetadata.Enabled' <<<"$SIGNING_KEY_METADATA")" == "true" ]] || die "EIF signing key is disabled."

pq_metadata="$(aws kms describe-key --region "$AWS_REGION" --key-id "$PQ_MANIFEST_SIGNING_KMS_KEY_ARN" --output json)"
jq -e --arg arn "$PQ_MANIFEST_SIGNING_KMS_KEY_ARN" '
  .KeyMetadata | .Arn == $arn and .Enabled and .KeyUsage == "SIGN_VERIFY" and
    .KeySpec == "ML_DSA_65" and .Origin == "AWS_KMS"
' <<<"$pq_metadata" >/dev/null || die "Expected an enabled KMS-generated ML-DSA-65 signing key ARN."

RECIPIENT_KEY_METADATA="$(aws kms describe-key --region "$AWS_REGION" --key-id "$ENCLAVE_CONFIG_KMS_KEY_ARN" --output json)"
[[ "$(jq -r '.KeyMetadata.KeyUsage' <<<"$RECIPIENT_KEY_METADATA")" == "ENCRYPT_DECRYPT" ]] || die "Recipient key must have ENCRYPT_DECRYPT usage."
[[ "$(jq -r '.KeyMetadata.KeySpec' <<<"$RECIPIENT_KEY_METADATA")" == "SYMMETRIC_DEFAULT" ]] || die "Recipient key must be symmetric."
[[ "$(jq -r '.KeyMetadata.MultiRegion' <<<"$RECIPIENT_KEY_METADATA")" == "false" ]] || die "Recipient key must be single-region."
[[ "$(jq -r '.KeyMetadata.Origin' <<<"$RECIPIENT_KEY_METADATA")" =~ ^(AWS_KMS|AWS_CLOUDHSM)$ ]] || die "Recipient key must use non-exportable KMS/HSM key material."

BUILD_TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/pryv-nitro-build.XXXXXX")"
CONTEXT_DIR="${BUILD_TMP_DIR}/context"
mkdir -p "$CONTEXT_DIR" "$ARTIFACT_OUTPUT_DIR"

log "Exporting clean commit ${SOURCE_COMMIT} into an isolated build context"
# Readable for every user of the image, whatever this script's umask: the media users start /app/media_decoder.py.
git -C "$REPO_ROOT" -c tar.umask=0022 archive --format=tar "$SOURCE_COMMIT" | tar -xpf - -C "$CONTEXT_DIR"
find "$CONTEXT_DIR" -type f \( -name '.env' -o -name '.env.*' -o -name '*.pem' -o -name '*.key' -o -name '*.p8' -o -name '*.p12' -o -name '*.secret' \) -delete
if [[ -n "${NYM_MODEL_PATH:-}" ]]; then
  nym_dir="deployment/nitro/release/nym-ft4-q4"
  jq -e 'has("PII_LOCAL_MODEL") | not' <<<"$ENCLAVE_SETTINGS_JSON" >/dev/null || die "Choose NYM_MODEL_PATH or PII_LOCAL_MODEL, not both."
  install -d -m 0755 "$CONTEXT_DIR/$nym_dir"
  for file in model_q4.onnx model_q4.onnx_data tokenizer.json; do
    [[ -f "$NYM_MODEL_PATH/$file" && ! -L "$NYM_MODEL_PATH/$file" ]] || die "Missing or unsafe Nym file: $file"
    install -m 0644 "$NYM_MODEL_PATH/$file" "$CONTEXT_DIR/$nym_dir/$file"
  done
  ENCLAVE_SETTINGS_JSON="$(jq -c --arg dir "/app/$nym_dir" '. + {PII_LOCAL_MODEL: $dir}' <<<"$ENCLAVE_SETTINGS_JSON")"
fi
install -m 0755 "$KMSTOOL_ENCLAVE_CLI_PATH" "$CONTEXT_DIR/deployment/nitro/release/kmstool_enclave_cli"
install -m 0644 "$LIBNSM_SO_PATH" "$CONTEXT_DIR/deployment/nitro/release/libnsm.so"
if [[ -n "$APPLE_ROOT_CERTS_PATH" ]]; then
  install -d -m 0755 "$CONTEXT_DIR/deployment/nitro/release/apple-root-certs"
  install -m 0644 "$APPLE_ROOT_CERTS_PATH"/*.cer "$CONTEXT_DIR/deployment/nitro/release/apple-root-certs/"
fi

jq -n \
  --arg aws_region "$AWS_REGION" \
  --arg domain_name "$DOMAIN_NAME" \
  --arg app_port "$APP_PORT" \
  --arg parent_egress_proxy_port "$PARENT_EGRESS_PROXY_PORT" \
  --arg parent_credentials_vsock_port "$PARENT_CREDENTIALS_VSOCK_PORT" \
  --arg parent_secret_bundle_vsock_port "$PARENT_SECRET_BUNDLE_VSOCK_PORT" \
  --arg kms_proxy_port "$KMS_PROXY_PORT" \
  --arg source_commit "$SOURCE_COMMIT" \
  --arg require_preview "${PRYV_REQUIRE_PREVIEW-false}" \
  --arg require_verified "${PRYV_REQUIRE_VERIFIED_INFERENCE-false}" \
  --arg tls_profile "$NITRO_TLS_PROFILE" \
  --arg tls_pin "$TLS_SPKI_PIN_SHA256" \
  --arg release_security_epoch "$RELEASE_SECURITY_EPOCH" \
  --arg pnt_gateway_host "$PNT_GATEWAY_HOST" \
  --arg stripe_price_id_basic "$STRIPE_PRICE_ID_BASIC" \
  --arg stripe_price_id_pro "$STRIPE_PRICE_ID_PRO" \
  --arg plan_max_free "$PLAN_MAX_USD_SPENT_FREE" \
  --arg plan_max_basic "$PLAN_MAX_USD_SPENT_BASIC" \
  --arg plan_max_pro "$PLAN_MAX_USD_SPENT_PRO" \
  --argjson settings "$ENCLAVE_SETTINGS_JSON" \
  '{env: ($settings + {
    AWS_REGION: $aws_region,
    DOMAIN_NAME: $domain_name,
    APP_PORT: $app_port,
    APP_VSOCK_PORT: $app_port,
    PARENT_EGRESS_PROXY_PORT: $parent_egress_proxy_port,
    PARENT_CREDENTIALS_VSOCK_PORT: $parent_credentials_vsock_port,
    PARENT_SECRET_BUNDLE_VSOCK_PORT: $parent_secret_bundle_vsock_port,
    KMS_PROXY_PORT: $kms_proxy_port,
    PARENT_VSOCK_CID: "3",
    NITRO_REQUIRE_ATTESTED_KMS: "1",
    NITRO_REQUIRE_ENCLAVE_TLS: "1",
    NITRO_TLS_PROFILE: $tls_profile,
    PRYV_REQUIRE_PREVIEW: $require_preview,
    PRYV_REQUIRE_VERIFIED_INFERENCE: $require_verified,
    PRYV_BUILD_COMMIT: $source_commit,
    PRYV_RELEASE_SECURITY_EPOCH: $release_security_epoch,
    EXPECTED_TLS_SPKI_SHA256: $tls_pin,
    PNT_GATEWAY_HOST: $pnt_gateway_host,
    STRIPE_PRICE_ID_BASIC: $stripe_price_id_basic,
    STRIPE_PRICE_ID_PRO: $stripe_price_id_pro,
    PLAN_MAX_USD_SPENT_FREE: $plan_max_free,
    PLAN_MAX_USD_SPENT_BASIC: $plan_max_basic,
    PLAN_MAX_USD_SPENT_PRO: $plan_max_pro
  })}' > "$CONTEXT_DIR/deployment/nitro/release/enclave-runtime.json"

IMAGE_TAG="${DOCKER_IMAGE_NAME}:${SOURCE_COMMIT}"
log "Building the digest-pinned enclave container"
docker build \
  --pull \
  --no-cache \
  -f "$CONTEXT_DIR/Dockerfile.nitro" \
  --build-arg "PYTHON_BASE_IMAGE=${PYTHON_BASE_IMAGE}" \
  --label "org.opencontainers.image.revision=${SOURCE_COMMIT}" \
  --label "org.opencontainers.image.source=${SOURCE_REPOSITORY}" \
  -t "$IMAGE_TAG" \
  "$CONTEXT_DIR"

if [[ -n "$APPLE_ROOT_CERTS_PATH" ]]; then
  # Without them the app would stop at its first start, after the cutover.
  docker run --rm --network none --entrypoint python3 "$IMAGE_TAG" -c \
    'import glob, sys; sys.exit(not glob.glob("/app/deployment/nitro/release/apple-root-certs/*.cer"))' || \
    die "Apple's root certificates are not in the built image."
fi

log "Checking the text detector in the built image"
docker run --rm --network none --entrypoint python3 "$IMAGE_TAG" /app/scripts/nitro/check_detector.py || \
  die "The text detector does not work in the built image."

log "Checking that a hostile file cannot get out of its decoder in the built image"
docker run --rm --network none --security-opt seccomp=unconfined -v "$REPO_ROOT/tests:/tests:ro" --entrypoint python3 "$IMAGE_TAG" \
  /tests/media_isolation.py || \
  die "The sandbox of the picture and PDF decoders does not hold in the built image."

log "Checking fresh hybrid TLS and fallback policy in the built image"
(cd "$REPO_ROOT/scripts/pqtls" && CGO_ENABLED=0 go build -trimpath -o "$BUILD_TMP_DIR/tlscheck" .)
docker run --rm --network none \
  -v "$BUILD_TMP_DIR/tlscheck:/tmp/tlscheck:ro" \
  -v "$REPO_ROOT/scripts/pqtls/image_smoke.py:/tmp/image_smoke.py:ro" \
  --entrypoint python3 "$IMAGE_TAG" /tmp/image_smoke.py
TLS_RUNTIME="$(docker run --rm --network none --entrypoint python3 "$IMAGE_TAG" \
  -c 'import json, platform, ssl; print(json.dumps({"python": platform.python_version(), "openssl": ssl.OPENSSL_VERSION}))')"
IMAGE_ID="$(docker image inspect --format '{{.Id}}' "$IMAGE_TAG")"

EIF_PATH="${ARTIFACT_OUTPUT_DIR}/${EIF_OUTPUT_NAME}"
DESCRIBE_PATH="${ARTIFACT_OUTPUT_DIR}/describe-eif.json"
SBOM_PATH="${ARTIFACT_OUTPUT_DIR}/sbom.cdx.json"
MANIFEST_PATH="${ARTIFACT_OUTPUT_DIR}/release-manifest.json"
SIGNATURE_PATH="${ARTIFACT_OUTPUT_DIR}/release-manifest.sig"
PQ_SIGNATURE_PATH="${ARTIFACT_OUTPUT_DIR}/release-manifest.mldsa.sig"
rm -f "$EIF_PATH" "$DESCRIBE_PATH" "$SBOM_PATH" "$MANIFEST_PATH" "$SIGNATURE_PATH" "$PQ_SIGNATURE_PATH"

log "Generating SBOM and EIF"
syft "$IMAGE_TAG" -o cyclonedx-json="$SBOM_PATH"
nitro-cli build-enclave --docker-uri "$IMAGE_TAG" --output-file "$EIF_PATH"
nitro-cli sign-eif \
  --eif-path "$EIF_PATH" \
  --private-key "$EIF_SIGNING_KMS_KEY_ARN" \
  --signing-certificate "$EIF_SIGNING_CERT_PATH" >/dev/null
nitro-cli describe-eif --eif-path "$EIF_PATH" > "$DESCRIBE_PATH"

for pcr_name in PCR0 PCR1 PCR2 PCR8; do
  pcr_value="$(jq -er --arg name "$pcr_name" '.Measurements[$name]' "$DESCRIBE_PATH" | tr '[:upper:]' '[:lower:]')"
  [[ "$pcr_value" =~ ^[0-9a-f]{96}$ && "$pcr_value" != "$(printf '0%.0s' {1..96})" ]] || die "Invalid $pcr_name from nitro-cli."
done
[[ "$(jq -r '.IsSigned' "$DESCRIBE_PATH")" == "true" ]] || die "nitro-cli did not report a signed EIF."

EIF_SHA384="$(sha384sum "$EIF_PATH" | awk '{print $1}')"
EIF_SIZE="$(stat -c %s "$EIF_PATH")"
SBOM_SHA384="$(sha384sum "$SBOM_PATH" | awk '{print $1}')"
CERT_SHA384="$(sha384sum "$EIF_SIGNING_CERT_PATH" | awk '{print $1}')"
KMSTOOL_SHA384="$(sha384sum "$KMSTOOL_ENCLAVE_CLI_PATH" | awk '{print $1}')"
LIBNSM_SHA384="$(sha384sum "$LIBNSM_SO_PATH" | awk '{print $1}')"
BUILD_TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

jq -n \
  --arg file_name "$EIF_OUTPUT_NAME" \
  --arg sha384 "$EIF_SHA384" \
  --argjson size_bytes "$EIF_SIZE" \
  --arg repository "$SOURCE_REPOSITORY" \
  --arg commit "$SOURCE_COMMIT" \
  --arg identity "$BUILD_IDENTITY" \
  --arg workflow "$BUILD_WORKFLOW_URI" \
  --arg build_timestamp "$BUILD_TIMESTAMP" \
  --argjson tls_runtime "$TLS_RUNTIME" \
  --arg image_id "$IMAGE_ID" \
  --arg base_image "$PYTHON_BASE_IMAGE" \
  --arg sbom_sha384 "$SBOM_SHA384" \
  --arg kmstool_sha384 "$KMSTOOL_SHA384" \
  --arg libnsm_sha384 "$LIBNSM_SHA384" \
  --arg recipient_key_arn "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
  --arg pq_key_arn "$PQ_MANIFEST_SIGNING_KMS_KEY_ARN" \
  --arg signing_key_arn "$EIF_SIGNING_KMS_KEY_ARN" \
  --arg build_role_arn "$EIF_BUILD_ROLE_ARN" \
  --arg signing_certificate_sha384 "$CERT_SHA384" \
  --arg pcr0 "$(jq -r '.Measurements.PCR0' "$DESCRIBE_PATH" | tr '[:upper:]' '[:lower:]')" \
  --arg pcr1 "$(jq -r '.Measurements.PCR1' "$DESCRIBE_PATH" | tr '[:upper:]' '[:lower:]')" \
  --arg pcr2 "$(jq -r '.Measurements.PCR2' "$DESCRIBE_PATH" | tr '[:upper:]' '[:lower:]')" \
  --arg pcr8 "$(jq -r '.Measurements.PCR8' "$DESCRIBE_PATH" | tr '[:upper:]' '[:lower:]')" \
  --arg tls_profile "$NITRO_TLS_PROFILE" \
  --arg tls_pin "$TLS_SPKI_PIN_SHA256" \
  --arg release_security_epoch "$RELEASE_SECURITY_EPOCH" \
  '{
    schemaVersion: 2,
    release: {securityEpoch: $release_security_epoch},
    artifact: {fileName: $file_name, sha384: $sha384, sizeBytes: $size_bytes},
    source: {repository: $repository, commit: $commit, dirty: false},
    builder: {
      identity: $identity,
      workflow: $workflow,
      buildTimestamp: $build_timestamp,
      baseImage: $base_image,
      imageId: $image_id,
      tlsRuntime: $tls_runtime,
      sbomSha384: $sbom_sha384,
      kmstoolSha384: $kmstool_sha384,
      libnsmSha384: $libnsm_sha384
    },
    kms: {
      recipientKeyArn: $recipient_key_arn,
      artifactSigningKeyArn: $signing_key_arn,
      artifactBuildRoleArn: $build_role_arn,
      manifestSigningAlgorithm: "ECDSA_SHA_384",
      pqManifestSigner: {keyArn: $pq_key_arn, keySpec: "ML_DSA_65", algorithm: "ML_DSA_SHAKE_256"},
      signingCertificateSha384: $signing_certificate_sha384
    },
    measurements: {PCR0: $pcr0, PCR1: $pcr1, PCR2: $pcr2, PCR8: $pcr8},
    transport: {termination: "enclave", tlsSpkiSha256: $tls_pin, profile: $tls_profile, preferredGroup: "X25519MLKEM768"}
  }' > "$MANIFEST_PATH"

[[ "$(stat -c %s "$MANIFEST_PATH")" -le 4096 ]] || die "Release manifest is too large for KMS RAW signing."
source "$REPO_ROOT/scripts/nitro/manifest_signatures.sh"
log "Signing and verifying the release manifest"
sign_manifest "$EIF_SIGNING_KMS_KEY_ARN" ECDSA_SHA_384 "$SIGNATURE_PATH" "$MANIFEST_PATH" "$BUILD_TMP_DIR/signer.der"
sign_manifest "$PQ_MANIFEST_SIGNING_KMS_KEY_ARN" ML_DSA_SHAKE_256 "$PQ_SIGNATURE_PATH" "$MANIFEST_PATH" "$BUILD_TMP_DIR/signer.der"

python3 "$REPO_ROOT/scripts/nitro/verify_release_artifact.py" \
  --manifest "$MANIFEST_PATH" \
  --eif "$EIF_PATH" \
  --describe-eif-json "$DESCRIBE_PATH" \
  --expected-source-commit "$SOURCE_COMMIT" \
  --expected-recipient-key-arn "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
  --expected-signing-key-arn "$EIF_SIGNING_KMS_KEY_ARN" \
  --expected-build-role-arn "$EIF_BUILD_ROLE_ARN"

chmod 0444 "$EIF_PATH" "$DESCRIBE_PATH" "$SBOM_PATH" "$MANIFEST_PATH" "$SIGNATURE_PATH"
log "Release artifacts are ready in ${ARTIFACT_OUTPUT_DIR}"
