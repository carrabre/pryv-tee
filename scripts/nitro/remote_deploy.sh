#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

usage() { echo "Usage: remote_deploy.sh --staging-dir <dir>"; }
die() { echo "remote deploy failed: $*" >&2; exit 1; }

STAGING_DIR=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --staging-dir) STAGING_DIR="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

[[ "${EUID}" -eq 0 ]] || die "remote_deploy.sh must run as root."
[[ "$STAGING_DIR" == /tmp/pryv-nitro.* ]] || die "staging directory is outside the fixed deployment namespace."
[[ -d "$STAGING_DIR" && ! -L "$STAGING_DIR" ]] || die "staging directory is invalid."
[[ -f "$STAGING_DIR/deployment.json" && ! -L "$STAGING_DIR/deployment.json" ]] || die "deployment.json is missing or unsafe."
if [[ -n "$(find "$STAGING_DIR" -xdev -type l -print -quit)" ]]; then
  die "symbolic links are forbidden in staging."
fi
chown -R root:root "$STAGING_DIR"
chmod -R go-rwx "$STAGING_DIR"

DEPLOYMENT_JSON="$STAGING_DIR/deployment.json"
json_string() { jq -er --arg key "$1" '.[$key] | select(type == "string" and length > 0)' "$DEPLOYMENT_JSON"; }
json_integer() { jq -er --arg key "$1" '.[$key] | select(type == "number" and floor == .)' "$DEPLOYMENT_JSON"; }

[[ "$(jq -er '.schemaVersion' "$DEPLOYMENT_JSON")" == "1" ]] || die "unsupported deployment schema."
[[ "$(jq -er '.dedicatedHost' "$DEPLOYMENT_JSON")" == "true" ]] || die "legacy scrubbing requires an explicitly dedicated host."
AWS_REGION="$(json_string awsRegion)"
DOMAIN_NAME="$(json_string domainName)"
ENCLAVE_NAME="$(json_string enclaveName)"
REMOTE_BASE_DIR="$(json_string remoteBaseDir)"
REMOTE_RELEASE_NAME="$(json_string releaseName)"
SOURCE_COMMIT="$(json_string sourceCommit)"
RELEASE_SECURITY_EPOCH="$(json_string releaseSecurityEpoch)"
EIF_OUTPUT_NAME="$(json_string eifOutputName)"
ENCLAVE_CID="$(json_integer enclaveCid)"
APP_PORT="$(json_integer appPort)"
PARENT_PROXY_PORT="$(json_integer parentProxyPort)"
PARENT_EGRESS_PROXY_PORT="$(json_integer parentEgressProxyPort)"
PARENT_CREDENTIALS_VSOCK_PORT="$(json_integer parentCredentialsVsockPort)"
PARENT_SECRET_BUNDLE_VSOCK_PORT="$(json_integer parentSecretBundleVsockPort)"
KMS_PROXY_PORT="$(json_integer kmsProxyPort)"
ENCLAVE_CPU_COUNT="$(json_integer enclaveCpuCount)"
ENCLAVE_MEMORY_MIB="$(json_integer enclaveMemoryMib)"
ENCLAVE_CONFIG_KMS_KEY_ARN="$(json_string recipientKeyArn)"
ENCLAVE_INSTANCE_ROLE_ARN="$(json_string enclaveInstanceRoleArn)"
ENCLAVE_INSTANCE_ROLE_NAME="${ENCLAVE_INSTANCE_ROLE_ARN##*/}"
EIF_SIGNING_KMS_KEY_ARN="$(json_string artifactSigningKeyArn)"
EIF_BUILD_ROLE_ARN="$(json_string artifactBuildRoleArn)"
TLS_SPKI_PIN_SHA256="$(json_string tlsSpkiSha256)"

[[ "$REMOTE_BASE_DIR" == "/opt/pryv-tee" ]] || die "remoteBaseDir must be /opt/pryv-tee."
[[ "$REMOTE_RELEASE_NAME" =~ ^[A-Za-z0-9._-]+$ ]] || die "unsafe release name."
[[ "$SOURCE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "invalid source commit."
[[ "$RELEASE_SECURITY_EPOCH" =~ ^[0-9a-f]{32}$ ]] || die "invalid release security epoch."
[[ "$EIF_OUTPUT_NAME" =~ ^[A-Za-z0-9._-]+\.eif$ ]] || die "unsafe EIF filename."
[[ "$DOMAIN_NAME" =~ ^[A-Za-z0-9.-]+$ ]] || die "unsafe domain name."
[[ "$AWS_REGION" =~ ^[a-z0-9-]+$ ]] || die "unsafe AWS region."
[[ "$ENCLAVE_INSTANCE_ROLE_ARN" =~ ^arn:(aws|aws-us-gov|aws-cn):iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$ ]] || die "invalid enclave instance role ARN."
[[ "$ENCLAVE_INSTANCE_ROLE_NAME" =~ ^[A-Za-z0-9+=,.@_-]+$ ]] || die "instance role paths are not supported."
[[ "$ENCLAVE_CONFIG_KMS_KEY_ARN" =~ ^arn:(aws|aws-us-gov|aws-cn):kms:[a-z0-9-]+:[0-9]{12}:key/[0-9a-f-]+$ ]] || die "invalid recipient KMS key ARN."
[[ "$EIF_SIGNING_KMS_KEY_ARN" =~ ^arn:(aws|aws-us-gov|aws-cn):kms:[a-z0-9-]+:[0-9]{12}:key/[0-9a-f-]+$ ]] || die "invalid signing KMS key ARN."
[[ "$EIF_BUILD_ROLE_ARN" =~ ^arn:(aws|aws-us-gov|aws-cn):iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$ ]] || die "invalid isolated build role ARN."
[[ "$TLS_SPKI_PIN_SHA256" =~ ^sha256//[A-Za-z0-9+/]{43}=$ ]] || die "invalid TLS pin."
for numeric_value in \
  "$ENCLAVE_CID" "$APP_PORT" "$PARENT_PROXY_PORT" "$PARENT_EGRESS_PROXY_PORT" \
  "$PARENT_CREDENTIALS_VSOCK_PORT" "$PARENT_SECRET_BUNDLE_VSOCK_PORT" "$KMS_PROXY_PORT"; do
  (( numeric_value >= 1 && numeric_value <= 65535 )) || die "port or CID is outside its accepted range."
done
(( ENCLAVE_CPU_COUNT >= 2 && ENCLAVE_CPU_COUNT <= 64 )) || die "invalid enclave CPU count."
(( ENCLAVE_MEMORY_MIB >= 1024 && ENCLAVE_MEMORY_MIB <= 262144 )) || die "invalid enclave memory."

RUNTIME_SRC="$STAGING_DIR/runtime"
EIF_STAGING_PATH="$STAGING_DIR/$EIF_OUTPUT_NAME"
MANIFEST_STAGING_PATH="$STAGING_DIR/release-manifest.json"
SIGNATURE_STAGING_PATH="$STAGING_DIR/release-manifest.sig"
BUILDER_DESCRIBE_PATH="$STAGING_DIR/describe-eif.builder.json"
SBOM_STAGING_PATH="$STAGING_DIR/sbom.cdx.json"
SECRET_ENVELOPE_STAGING_PATH="$STAGING_DIR/enclave-secrets.envelope.json"
for required_path in \
  "$RUNTIME_SRC/scripts/nitro/remote_deploy.sh" "$EIF_STAGING_PATH" \
  "$MANIFEST_STAGING_PATH" "$SIGNATURE_STAGING_PATH" "$BUILDER_DESCRIBE_PATH" \
  "$SBOM_STAGING_PATH" "$SECRET_ENVELOPE_STAGING_PATH"; do
  [[ -e "$required_path" && ! -L "$required_path" ]] || die "missing or unsafe deployment input."
done

RELEASES_DIR="$REMOTE_BASE_DIR/releases"
RELEASE_DIR="$RELEASES_DIR/$REMOTE_RELEASE_NAME"
CURRENT_LINK="$REMOTE_BASE_DIR/current"
ARTIFACTS_DIR="$RELEASE_DIR/artifacts"
RENDERED_DIR="$RELEASE_DIR/deployment/nitro/rendered"
EIF_PATH="$CURRENT_LINK/artifacts/$EIF_OUTPUT_NAME"
RUN_ENCLAVE_CONFIG_PATH="$CURRENT_LINK/deployment/nitro/rendered/run-enclave.json"
ENCLAVE_ID_FILE="/run/pryv-tee/enclave-id"
NITRO_ENV_FILE="/etc/pryv-tee/nitro.env"
PUBLIC_CUTOVER_STARTED=0

fail_closed_cleanup() {
  local exit_code=$?
  if [[ "$exit_code" -ne 0 && "$PUBLIC_CUTOVER_STARTED" -eq 1 ]]; then
    systemctl stop haproxy.service 2>/dev/null || true
    systemctl stop pryv-enclave.service 2>/dev/null || true
    systemctl stop pryv-parent-bridge.service 2>/dev/null || true
  fi
  exit "$exit_code"
}
trap fail_closed_cleanup EXIT

verify_release_inputs() {
  local sbom_expected sbom_actual envelope_commit envelope_pin envelope_epoch
  [[ "$(jq -er '.source.commit' "$MANIFEST_STAGING_PATH")" == "$SOURCE_COMMIT" ]] || die "manifest source mismatch."
  [[ "$(jq -er '.release.securityEpoch' "$MANIFEST_STAGING_PATH")" == "$RELEASE_SECURITY_EPOCH" ]] || die "manifest security epoch mismatch."
  [[ "$(jq -er '.artifact.fileName' "$MANIFEST_STAGING_PATH")" == "$EIF_OUTPUT_NAME" ]] || die "manifest filename mismatch."
  [[ "$(jq -er '.kms.recipientKeyArn' "$MANIFEST_STAGING_PATH")" == "$ENCLAVE_CONFIG_KMS_KEY_ARN" ]] || die "recipient KMS key mismatch."
  [[ "$(jq -er '.kms.artifactSigningKeyArn' "$MANIFEST_STAGING_PATH")" == "$EIF_SIGNING_KMS_KEY_ARN" ]] || die "signing KMS key mismatch."
  [[ "$(jq -er '.kms.artifactBuildRoleArn' "$MANIFEST_STAGING_PATH")" == "$EIF_BUILD_ROLE_ARN" ]] || die "isolated build role mismatch."
  [[ "$(jq -er '.transport.tlsSpkiSha256' "$MANIFEST_STAGING_PATH")" == "$TLS_SPKI_PIN_SHA256" ]] || die "TLS pin mismatch."
  envelope_commit="$(jq -er '.metadata.sourceCommit' "$SECRET_ENVELOPE_STAGING_PATH")"
  envelope_pin="$(jq -er '.metadata.tlsSpkiSha256' "$SECRET_ENVELOPE_STAGING_PATH")"
  envelope_epoch="$(jq -er '.metadata.releaseSecurityEpoch' "$SECRET_ENVELOPE_STAGING_PATH")"
  [[ "$envelope_commit" == "$SOURCE_COMMIT" && \
     "$envelope_pin" == "$TLS_SPKI_PIN_SHA256" && \
     "$envelope_epoch" == "$RELEASE_SECURITY_EPOCH" ]] || \
    die "secret envelope is not bound to this release."

  python3 "$RUNTIME_SRC/scripts/nitro/verify_release_artifact.py" \
    --manifest "$MANIFEST_STAGING_PATH" \
    --eif "$EIF_STAGING_PATH" \
    --expected-source-commit "$SOURCE_COMMIT" \
    --expected-recipient-key-arn "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
    --expected-signing-key-arn "$EIF_SIGNING_KMS_KEY_ARN" \
    --expected-build-role-arn "$EIF_BUILD_ROLE_ARN"
  sbom_expected="$(jq -er '.builder.sbomSha384' "$MANIFEST_STAGING_PATH" | tr '[:upper:]' '[:lower:]')"
  sbom_actual="$(openssl dgst -sha384 "$SBOM_STAGING_PATH" | awk '{print $NF}')"
  [[ "$sbom_expected" == "$sbom_actual" ]] || die "SBOM digest mismatch."
}

fetch_imds_token() {
  curl -fsS -X PUT http://169.254.169.254/latest/api/token \
    -H 'X-aws-ec2-metadata-token-ttl-seconds: 21600'
}

verify_parent_instance_role() {
  local token role_name expected_role_name
  token="$(fetch_imds_token)"
  role_name="$(curl -fsS http://169.254.169.254/latest/meta-data/iam/security-credentials/ \
    -H "X-aws-ec2-metadata-token: ${token}")"
  expected_role_name="${ENCLAVE_INSTANCE_ROLE_ARN##*/}"
  [[ "$role_name" == "$expected_role_name" ]] || die "parent instance profile is not the approved enclave role."
}

[[ -e /dev/nitro_enclaves ]] || die "Nitro Enclaves is not enabled on this instance."
verify_parent_instance_role
# A new parent has no Nitro CLI yet, and the checks below need it.
if ! command -v nitro-cli >/dev/null 2>&1 || ! command -v vsock-proxy >/dev/null 2>&1; then
  bash "$RUNTIME_SRC/scripts/nitro/bootstrap_parent.sh" --packages-only
fi
verify_release_inputs
"$STAGING_DIR/parent-tlscheck" -h >/dev/null 2>&1 || die "The staged TLS client cannot run on this parent."

install -d -m 0755 "$RELEASES_DIR" /run/pryv-tee
install -d -m 0700 /etc/pryv-tee
[[ ! -e "$RELEASE_DIR" ]] || die "release directory already exists; refusing to overwrite."
install -d -m 0755 "$RELEASE_DIR" "$ARTIFACTS_DIR" "$RENDERED_DIR"
cp -a "$RUNTIME_SRC"/. "$RELEASE_DIR"/
chmod 0755 "$RELEASE_DIR"/scripts/nitro/*.sh "$RELEASE_DIR"/scripts/nitro/*.py
install -m 0444 "$EIF_STAGING_PATH" "$ARTIFACTS_DIR/$EIF_OUTPUT_NAME"
install -m 0444 "$MANIFEST_STAGING_PATH" "$ARTIFACTS_DIR/release-manifest.json"
install -m 0444 "$SIGNATURE_STAGING_PATH" "$ARTIFACTS_DIR/release-manifest.sig"
install -m 0444 "$STAGING_DIR/release-manifest.mldsa.sig" "$ARTIFACTS_DIR/release-manifest.mldsa.sig"
install -m 0444 "$BUILDER_DESCRIBE_PATH" "$ARTIFACTS_DIR/describe-eif.builder.json"
install -m 0444 "$SBOM_STAGING_PATH" "$ARTIFACTS_DIR/sbom.cdx.json"
install -m 0400 "$SECRET_ENVELOPE_STAGING_PATH" "$RELEASE_DIR/enclave-secrets.envelope.json"

sed \
  -e "s|__ENCLAVE_NAME__|${ENCLAVE_NAME}|g" \
  -e "s|__EIF_PATH__|${EIF_PATH}|g" \
  -e "s|__ENCLAVE_CPU_COUNT__|${ENCLAVE_CPU_COUNT}|g" \
  -e "s|__ENCLAVE_MEMORY_MIB__|${ENCLAVE_MEMORY_MIB}|g" \
  -e "s|__ENCLAVE_CID__|${ENCLAVE_CID}|g" \
  "$RELEASE_DIR/deployment/nitro/run-enclave.json.tmpl" > "$RENDERED_DIR/run-enclave.json"
[[ "$(jq -er '.debug_mode' "$RENDERED_DIR/run-enclave.json")" == "false" ]] || die "debug enclaves are forbidden."

write_nitro_env() {
  local vsock_proxy_bin
  vsock_proxy_bin="$(command -v vsock-proxy 2>/dev/null || true)"
  [[ -n "$vsock_proxy_bin" ]] || die "vsock-proxy is missing."
  cat > "$NITRO_ENV_FILE" <<EOF
AWS_REGION="${AWS_REGION}"
DOMAIN_NAME="${DOMAIN_NAME}"
TLS_SPKI_PIN_SHA256="${TLS_SPKI_PIN_SHA256}"
ENCLAVE_NAME="${ENCLAVE_NAME}"
ENCLAVE_INSTANCE_ROLE_NAME="${ENCLAVE_INSTANCE_ROLE_NAME}"
ENCLAVE_CID="${ENCLAVE_CID}"
ENCLAVE_CPU_COUNT="${ENCLAVE_CPU_COUNT}"
ENCLAVE_MEMORY_MIB="${ENCLAVE_MEMORY_MIB}"
ALLOCATOR_CPU_COUNT="${ENCLAVE_CPU_COUNT}"
ALLOCATOR_MEMORY_MIB="${ENCLAVE_MEMORY_MIB}"
APP_PORT="${APP_PORT}"
APP_VSOCK_PORT="${APP_PORT}"
PARENT_PROXY_PORT="${PARENT_PROXY_PORT}"
PARENT_EGRESS_PROXY_PORT="${PARENT_EGRESS_PROXY_PORT}"
PARENT_EGRESS_VSOCK_PORT="${PARENT_EGRESS_PROXY_PORT}"
PARENT_CREDENTIALS_VSOCK_PORT="${PARENT_CREDENTIALS_VSOCK_PORT}"
PARENT_SECRET_BUNDLE_VSOCK_PORT="${PARENT_SECRET_BUNDLE_VSOCK_PORT}"
ENCLAVE_SECRET_CIPHERTEXT_PATH="${CURRENT_LINK}/enclave-secrets.envelope.json"
KMS_PROXY_PORT="${KMS_PROXY_PORT}"
PRYV_DEPLOY_USER="${SUDO_USER:-root}"
EIF_PATH="${EIF_PATH}"
RUN_ENCLAVE_CONFIG_PATH="${RUN_ENCLAVE_CONFIG_PATH}"
ENCLAVE_ID_FILE="${ENCLAVE_ID_FILE}"
PRYV_NITRO_ENV_FILE="${NITRO_ENV_FILE}"
VSOCK_PROXY_BIN="${vsock_proxy_bin}"
PRYV_DEPLOY_PARENT="1"
EOF
  chmod 0640 "$NITRO_ENV_FILE"
}

write_nitro_env
bash "$RELEASE_DIR/scripts/nitro/bootstrap_parent.sh" "$NITRO_ENV_FILE"
write_nitro_env

install_units() {
  local unit
  for unit in pryv-enclave pryv-egress-proxy pryv-parent-bridge pryv-kms-proxy; do
    install -m 0644 "$RELEASE_DIR/deployment/nitro/systemd/${unit}.service" "/etc/systemd/system/${unit}.service"
  done
  systemctl disable --now pryv-mcp.service pryv-mpp-gateway.service pryv-runtime-log-bridge.service 2>/dev/null || true
  rm -f \
    /etc/systemd/system/pryv-mcp.service \
    /etc/systemd/system/pryv-mpp-gateway.service \
    /etc/systemd/system/pryv-runtime-log-bridge.service \
    /etc/pryv-tee/local-dotenv.env \
    /etc/pryv-tee/mcp.env \
    /etc/pryv-tee/mpp-gateway.env
  systemctl daemon-reload
  systemctl enable pryv-enclave.service pryv-egress-proxy.service pryv-parent-bridge.service pryv-kms-proxy.service
}

configure_haproxy() {
  local candidate="/etc/haproxy/haproxy.cfg.pryv-new"
  install -d -m 0755 /etc/haproxy
  # The operator's list of addresses without per-address limits. Created empty once, never changed.
  [[ -e /etc/haproxy/pryv-trusted-sources.lst ]] || install -m 0644 /dev/null /etc/haproxy/pryv-trusted-sources.lst
  sed "s|__PARENT_PROXY_PORT__|${PARENT_PROXY_PORT}|g" \
    "$RELEASE_DIR/deployment/nitro/haproxy/pryv-tls-passthrough.cfg.tmpl" > "$candidate"
  chmod 0644 "$candidate"
  haproxy -c -f "$candidate" >/dev/null
  mv "$candidate" /etc/haproxy/haproxy.cfg
}

install_units
configure_haproxy
ln -sfn "$RELEASE_DIR" "$CURRENT_LINK"
PUBLIC_CUTOVER_STARTED=1

systemctl disable --now caddy.service 2>/dev/null || true
systemctl stop haproxy.service 2>/dev/null || true
systemctl stop pryv-enclave.service 2>/dev/null || true
systemctl stop pryv-parent-bridge.service 2>/dev/null || true
systemctl stop pryv-egress-proxy.service 2>/dev/null || true
systemctl restart nitro-enclaves-allocator.service
systemctl restart pryv-kms-proxy.service
systemctl restart pryv-egress-proxy.service
systemctl restart pryv-parent-bridge.service
systemctl start pryv-enclave.service
systemctl enable --now haproxy.service

wait_for_pinned_health() {
  local profile
  profile="$(jq -er '.transport.profile' "$MANIFEST_STAGING_PATH")"
  for _attempt in $(seq 1 45); do
    if "$STAGING_DIR/parent-tlscheck" -loopback -url "https://${DOMAIN_NAME}/health/presidio" \
        -pin "$TLS_SPKI_PIN_SHA256" -profile "$profile"; then
      return 0
    fi
    sleep 2
  done
  die "the pinned enclave TLS health check did not succeed."
}

wait_for_pinned_health

scrub_legacy_parent_material() {
  local candidate resolved
  rm -f /etc/pryv-tee/local-dotenv.env /etc/pryv-tee/mcp.env /etc/pryv-tee/mpp-gateway.env
  find "$REMOTE_BASE_DIR" -xdev -type f \( -name '.env' -o -name '.env.*' -o -name '*.pem' -o -name '*.key' -o -name '*.p8' -o -name '*.p12' \) -delete

  for candidate in "$RELEASES_DIR"/*; do
    [[ -e "$candidate" ]] || continue
    resolved="$(readlink -f "$candidate")"
    [[ "$resolved" == "$RELEASE_DIR" ]] || rm -rf -- "$candidate"
  done
  rm -rf -- "$REMOTE_BASE_DIR/build-work"
  rm -rf -- "$REMOTE_BASE_DIR/artifacts"

  # This deploy path requires an explicitly confirmed dedicated host.
  rm -rf -- /var/lib/caddy /etc/caddy
  if command -v docker >/dev/null 2>&1; then
    docker system prune --all --force --volumes >/dev/null 2>&1 || true
    systemctl disable --now docker.service 2>/dev/null || true
  fi

  for candidate in /tmp/pryv-nitro-* /tmp/pryv-nitro.*; do
    [[ -d "$candidate" ]] || continue
    [[ "$candidate" == "$STAGING_DIR" ]] || rm -rf -- "$candidate"
  done
}

scrub_legacy_parent_material
PUBLIC_CUTOVER_STARTED=0
