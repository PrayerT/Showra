#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=runtime-env.sh
source "$repo_dir/scripts/growth/runtime-env.sh"
container_address="${GROWTH_TEMPORAL_CONTAINER_ADDRESS:-127.0.0.1:7233}"
max_attempts="${GROWTH_TEMPORAL_INIT_MAX_ATTEMPTS:-60}"
retry_interval="${GROWTH_TEMPORAL_INIT_RETRY_INTERVAL:-1}"

temporal_cli() {
  docker compose -f infra/docker/compose.yaml exec -T temporal \
    temporal "$@" --address "$container_address"
}

cd "$repo_dir"

attempt=1
while [ "$attempt" -le "$max_attempts" ]; do
  if temporal_cli operator cluster health >/dev/null 2>&1; then
    break
  fi
  sleep "$retry_interval"
  attempt=$((attempt + 1))
done

if [ "$attempt" -gt "$max_attempts" ]; then
  echo "Temporal Server 在等待期内未就绪：$container_address" >&2
  exit 1
fi

if ! temporal_cli operator namespace describe \
  --namespace "$GROWTH_TEMPORAL_NAMESPACE" >/dev/null 2>&1; then
  temporal_cli operator namespace create \
    --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
    --retention "$GROWTH_TEMPORAL_NAMESPACE_RETENTION" >/dev/null
else
  temporal_cli operator namespace update \
    --namespace "$GROWTH_TEMPORAL_NAMESPACE" \
    --retention "$GROWTH_TEMPORAL_NAMESPACE_RETENTION" >/dev/null
fi

temporal_cli operator namespace describe \
  --namespace "$GROWTH_TEMPORAL_NAMESPACE" >/dev/null

echo "✓ Temporal namespace：$GROWTH_TEMPORAL_NAMESPACE"
