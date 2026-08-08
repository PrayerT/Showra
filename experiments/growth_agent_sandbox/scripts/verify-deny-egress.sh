#!/bin/sh

set -eu

unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy

SANDBOX_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
EGRESS_IMAGE=showra-growth-agent-egress:local

docker build \
  --file "$SANDBOX_DIR/Dockerfile.egress" \
  --tag "$EGRESS_IMAGE" \
  "$SANDBOX_DIR"

exec docker run \
  --rm \
  --network none \
  --read-only \
  --tmpfs /tmp:rw,nosuid,nodev,size=512m \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 256 \
  -e HTTP_PROXY= \
  -e HTTPS_PROXY= \
  -e ALL_PROXY= \
  -e NO_PROXY=127.0.0.1,localhost \
  "$EGRESS_IMAGE"
