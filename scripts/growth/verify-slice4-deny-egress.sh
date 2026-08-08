#!/bin/sh

set -eu

unset HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY
unset http_proxy https_proxy all_proxy no_proxy

REPOSITORY_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
SERVICE_ROOT="$REPOSITORY_ROOT/services/growth_api"
IMAGE_NAME=${SHOWRA_GROWTH_SLICE4_DENY_EGRESS_IMAGE:-showra-growth-slice4-deny-egress:local}

docker build \
  --build-arg HTTP_PROXY= \
  --build-arg HTTPS_PROXY= \
  --build-arg ALL_PROXY= \
  --build-arg NO_PROXY= \
  --file "$SERVICE_ROOT/docker/deny-egress/Dockerfile" \
  --tag "$IMAGE_NAME" \
  "$SERVICE_ROOT"

exec docker run \
  --rm \
  --network none \
  --read-only \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=1536m \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 256 \
  --memory 2g \
  --cpus 2 \
  --env GROWTH_DENY_EGRESS_ACCEPTANCE_SLICE=slice4 \
  --env HTTP_PROXY= \
  --env HTTPS_PROXY= \
  --env ALL_PROXY= \
  --env NO_PROXY= \
  --env http_proxy= \
  --env https_proxy= \
  --env all_proxy= \
  --env no_proxy= \
  "$IMAGE_NAME"
