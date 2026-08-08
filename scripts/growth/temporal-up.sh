#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=runtime-env.sh
source "$repo_dir/scripts/growth/runtime-env.sh"
compose_file="$repo_dir/infra/docker/compose.yaml"
local_override="$repo_dir/infra/docker/compose.temporal-local.yaml"

docker compose -f "$compose_file" up -d --wait postgres

case "$GROWTH_TEMPORAL_BACKEND" in
  local-dev)
    if ! docker image inspect "$GROWTH_TEMPORAL_LOCAL_IMAGE" >/dev/null 2>&1; then
      echo "缺少固定版本本地镜像：$GROWTH_TEMPORAL_LOCAL_IMAGE" >&2
      echo "请从获准的国内镜像源安装并保留精确 tag；脚本不会自动切换后端或拉取 latest。" >&2
      exit 1
    fi
    echo "使用显式 local-dev Temporal 后端：$GROWTH_TEMPORAL_LOCAL_IMAGE"
    docker compose -f "$compose_file" -f "$local_override" up -d --wait temporal
    ;;
  postgresql)
    "$repo_dir/scripts/growth/temporal-db-init.sh"
    docker compose -f "$compose_file" up -d --wait temporal
    ;;
  *)
    echo "GROWTH_TEMPORAL_BACKEND 必须是 local-dev 或 postgresql。" >&2
    exit 2
    ;;
esac

temporal_container_id="$(docker compose -f "$compose_file" ps -q temporal)"
actual_server_version="$(
  docker exec "$temporal_container_id" temporal operator cluster describe \
    --address 127.0.0.1:7233 \
    --output json \
    | sed -n 's/.*"serverVersion": "\([^"]*\)".*/\1/p' \
    | head -n 1
)"
if [ "$actual_server_version" != "$GROWTH_TEMPORAL_SERVER_VERSION" ]; then
  echo "Temporal Server 版本不匹配：期望 $GROWTH_TEMPORAL_SERVER_VERSION，实际 $actual_server_version" >&2
  exit 1
fi
echo "✓ Temporal Server $actual_server_version"

"$repo_dir/scripts/growth/temporal-namespace-init.sh"
