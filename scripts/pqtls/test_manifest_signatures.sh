#!/usr/bin/env bash
# Exercise the release scripts with local ephemeral keys and the KMS RAW message format.
set -Eeuo pipefail
umask 077
source "$(dirname "$0")/../nitro/manifest_signatures.sh"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
cd "$work"
AWS_REGION=local
EIF_SIGNING_KMS_KEY_ARN=classical
PQ_MANIFEST_SIGNING_KMS_KEY_ARN=pq
log() { :; }
die() { echo "$*" >&2; exit 1; }
require_file() { [[ -s "$1" ]] || die "Required signature missing"; }
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:secp384r1 -out classical.key
openssl genpkey -algorithm ML-DSA-65 -out pq.key
for signer in classical pq; do openssl pkey -in "$signer.key" -pubout -outform DER -out "$signer.der"; done

aws() {
  local action="$2" key="" input="" sig="" algo=""
  shift 2
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --key-id) key="$2" ;;
      --message) input="${2#fileb://}" ;;
      --message-type) [[ "$2" == RAW ]] || return 1 ;;
      --signature) sig="${2#fileb://}" ;;
      --signing-algorithm) algo="$2" ;;
    esac
    shift 2
  done
  if [[ "$action" == get-public-key ]]; then openssl base64 -A -in "$key.der"; return; fi
  local options=(-rawin)
  case "$key:$algo" in
    classical:ECDSA_SHA_384) options+=(-digest sha384) ;;
    pq:ML_DSA_SHAKE_256) ;;
    *) return 1 ;;
  esac
  case "$action" in
    sign) openssl pkeyutl -sign "${options[@]}" -inkey "$key.key" -in "$input" | openssl base64 -A ;;
    verify)
      if openssl pkeyutl -verify "${options[@]}" -pubin -keyform DER -inkey "$key.der" -in "$input" -sigfile "$sig" >/dev/null 2>&1; then
        echo True
      else
        echo False
      fi ;;
    *) return 1 ;;
  esac
}

reject() {
  if (verify_manifest_signatures manifest.json release-manifest.sig) 2>/dev/null; then
    die "Unexpected signature-policy acceptance"
  fi
}

echo '{"kms":{"artifactSigningKeyArn":"classical","manifestSigningAlgorithm":"ECDSA_SHA_384","pqManifestSigner":{"keyArn":"pq"}}}' > manifest.json
sign_manifest classical ECDSA_SHA_384 release-manifest.sig manifest.json signer.der
sign_manifest pq ML_DSA_SHAKE_256 release-manifest.mldsa.sig manifest.json signer.der
verify_manifest_signatures manifest.json release-manifest.sig
PQ_MANIFEST_SIGNING_KMS_KEY_ARN=wrong reject
mv release-manifest.mldsa.sig good.sig
reject
cp release-manifest.sig release-manifest.mldsa.sig
reject
mv -f good.sig release-manifest.mldsa.sig
echo ' ' >> manifest.json
reject
jq 'del(.kms.pqManifestSigner)' manifest.json > classical.json
mv classical.json manifest.json
rm release-manifest.sig
sign_manifest classical ECDSA_SHA_384 release-manifest.sig manifest.json signer.der
reject
PQ_MANIFEST_SIGNING_KMS_KEY_ARN='' verify_manifest_signatures manifest.json release-manifest.sig
echo 'Manifest signature and downgrade checks passed'
