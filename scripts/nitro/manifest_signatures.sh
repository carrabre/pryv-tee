#!/usr/bin/env bash
# Shared by the isolated builder and trusted deploy operator under set -Eeuo pipefail.
sign_manifest() {
  local key_arn="$1" algorithm="$2" signature="$3" manifest="$4" public_key_der="$5"
  aws kms sign --region "$AWS_REGION" --key-id "$key_arn" \
    --message "fileb://${manifest}" --message-type RAW --signing-algorithm "$algorithm" \
    --query Signature --output text | openssl base64 -d -A > "$signature"

  # The isolated builder has GetPublicKey and Sign. Verify locally with the public key.
  aws kms get-public-key --region "$AWS_REGION" --key-id "$key_arn" --query PublicKey --output text \
    | openssl base64 -d -A > "$public_key_der"
  local options=(-rawin)
  if [[ "$algorithm" == ECDSA_SHA_384 ]]; then options+=(-digest sha384); fi
  openssl pkeyutl -verify -pubin -keyform DER -inkey "$public_key_der" \
    "${options[@]}" -in "$manifest" -sigfile "$signature" >/dev/null || die "Invalid generated manifest signature."
  chmod 0444 "$signature"
}

verify_manifest_signatures() {
  local manifest="$1" signature="$2"
  [[ -n "${PQ_MANIFEST_SIGNING_KMS_KEY_ARN:-}" && "$PQ_MANIFEST_SIGNING_KMS_KEY_ARN" != "$EIF_SIGNING_KMS_KEY_ARN" ]] || \
    die "An independent ML-DSA-65 signer is required."
  local manifest_signer manifest_algorithm
  manifest_signer="$(jq -er '.kms.artifactSigningKeyArn' "$manifest")"
  manifest_algorithm="$(jq -er '.kms.manifestSigningAlgorithm' "$manifest")"
  [[ "$manifest_signer" == "$EIF_SIGNING_KMS_KEY_ARN" ]] || die "Unexpected manifest signing key."
  [[ "$manifest_algorithm" == "ECDSA_SHA_384" ]] || die "Unexpected manifest signing algorithm."

  log "Verifying the detached release signature with AWS KMS"
  aws kms verify \
    --region "$AWS_REGION" \
    --key-id "$EIF_SIGNING_KMS_KEY_ARN" \
    --message "fileb://${manifest}" \
    --message-type RAW \
    --signature "fileb://${signature}" \
    --signing-algorithm ECDSA_SHA_384 \
    --query SignatureValid \
    --output text | grep -qx 'True' || die "KMS rejected the release manifest signature."

  local signed_pq_key pq_signature
  signed_pq_key="$(jq -er '.kms.pqManifestSigner.keyArn // ""' "$manifest")"
  [[ "$signed_pq_key" == "$PQ_MANIFEST_SIGNING_KMS_KEY_ARN" ]] || die "PQ manifest signer differs from operator policy."
  pq_signature="$(dirname "$manifest")/release-manifest.mldsa.sig"
  require_file "$pq_signature"
  aws kms verify --region "$AWS_REGION" --key-id "$PQ_MANIFEST_SIGNING_KMS_KEY_ARN" \
    --message "fileb://${manifest}" --message-type RAW --signature "fileb://${pq_signature}" \
    --signing-algorithm ML_DSA_SHAKE_256 --query SignatureValid --output text \
    | grep -qx 'True' || die "KMS rejected the required ML-DSA-65 manifest signature."
}
