#!/bin/bash

# Build and push ARM64 image for pryv-tee
# Usage: ./build_push_arm64.sh <dockerhub_user> [tag]

set -euo pipefail

if [ -z "${1:-}" ]; then
  echo "Usage: $0 <dockerhub_user> [tag]"
  exit 1
fi

USER="$1"
TAG_INPUT="${2:-}"
SHA_TAG=$(git rev-parse --short HEAD)
TAG=${TAG_INPUT:-$SHA_TAG}
IMAGE="$USER/pryv-tee:$TAG"

echo "Building and pushing image: $IMAGE (linux/arm64)"

docker login

# Ensure buildx exists
(docker buildx ls | grep -q pryvx) || docker buildx create --name pryvx --use || docker buildx use pryvx

docker buildx build \
  --platform linux/arm64 \
  -t "$IMAGE" \
  --push \
  .

echo "\n✅ Pushed $IMAGE"

echo "\nTo deploy with this image for 30 minutes:"
echo "export PRYV_IMAGE=$IMAGE"
echo "./deploy_30m.sh <YOUR_64_HEX_PRIVATE_KEY>"

echo "\nTo get server URLs:"
echo "./get_server_url.sh" 