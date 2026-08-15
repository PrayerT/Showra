#!/usr/bin/env bash
# Showra Pilot 阿里云自动部署（安全、可复现、不展开运行时密钥）。
#
# 流程：本地构建 ARM64 镜像 → podman save 成 tarball → 上传 Release OSS Bucket
# → 云助手在 ECS 上下载并 podman load → podman-compose up -d → migrate → 健康探针。
#
# 安全约束（与 docs/infra/SHOWRA_ALIBABA_CLOUD_DEPLOYMENT.md §5 一致）：
#   - 镜像内不含密钥；运行时密钥只存在于 ECS /opt/showra/runtime/.env（0600）。
#   - 云助手命令体不内插任何 secret/env 值，杜绝把凭据写入账号私有执行结果。
#   - 默认 --check-only：只构建+校验，不触碰任何阿里云资源。
#   - 正式部署必须显式 --deploy，且只能在代码已提交、门禁全绿后由操作员执行。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
IMAGES_DIR="$ROOT/infra/images"
COMPOSE_DIR="$ROOT/infra/deploy/pilot"

REGION="${ALIYUN_REGION:-cn-beijing}"
ECS_INSTANCE_ID="${SHOWRA_PILOT_ECS_INSTANCE_ID:-}"
RELEASE_BUCKET="${SHOWRA_PILOT_RELEASE_BUCKET:-showra-pilot-release-cn-beijing-example}"
IMAGE_TAG="${SHOWRA_PILOT_IMAGE_TAG:-pilot-arm64}"
RELEASE_PREFIX="releases/$(date +%Y-%m-%d-%H%M%S)"

log() { printf "\033[1;34m[deploy]\033[0m %s\n" "$*"; }
die() { printf "\033[1;31m[deploy] ERROR\033[0m %s\n" "$*" >&2; exit 1; }

usage() {
  cat <<EOF
用法:
  $0 --check-only          # 只本地构建+校验 compose 展开，零云副作用（默认）
  $0 --deploy              # 构建+上传+云助手部署（需要 SHOWRA_PILOT_ECS_INSTANCE_ID 与
                           #   aliyun CLI 已配置、Release Bucket 可写、代码已提交）

环境变量:
  ALIYUN_REGION                默认 cn-beijing
  SHOWRA_PILOT_ECS_INSTANCE_ID ECS 实例 ID（--deploy 必填，例如 <REDACTED_ECS_ID>）
  SHOWRA_PILOT_RELEASE_BUCKET  Release OSS Bucket（默认 showra-pilot-release-cn-beijing-example）
  SHOWRA_PILOT_IMAGE_TAG       镜像 tag（默认 pilot-arm64）
EOF
}

MODE="${1:---check-only}"
case "$MODE" in
  --check-only|--deploy) ;;
  -h|--help) usage; exit 0 ;;
  *) usage; die "unknown mode: $MODE" ;;
esac

command -v podman >/dev/null 2>&1 || die "podman is required"
command -v podman-compose >/dev/null 2>&1 || die "podman-compose is required"

# 1) 构建 ARM64 镜像（镜像内无密钥）。
log "building ARM64 images (tag=$IMAGE_TAG)"
build_image() {
  local dockerfile="$1" image="$2"
  shift 2
  podman build \
    --platform linux/arm64 \
    -f "$IMAGES_DIR/$dockerfile" \
    -t "showra/$image:$IMAGE_TAG" \
    "$@" \
    "$ROOT"
}

build_image catalog-api.Dockerfile catalog-api
build_image growth-api.Dockerfile growth-api
build_image showroom-web.Dockerfile showroom-web
build_image static-web.Dockerfile admin-web \
  --build-arg APP_DIRECTORY=admin_web --build-arg APP_WORKSPACE=@showra/admin-web
build_image static-web.Dockerfile growth-web \
  --build-arg APP_DIRECTORY=growth_web --build-arg APP_WORKSPACE=@showra/growth-web
build_image temporal-server.Dockerfile temporal-server

# 2) 校验 podman-compose 展开（不联网）。
log "validating podman-compose config"
(
  cd "$COMPOSE_DIR"
  podman-compose config --quiet
)

if [[ "$MODE" == "--check-only" ]]; then
  log "check-only complete; images built + compose validated, zero cloud side effects"
  exit 0
fi

# 3) --deploy：需要 ECS 实例 ID 与 aliyun CLI。
[[ -n "$ECS_INSTANCE_ID" ]] || die "--deploy requires SHOWRA_PILOT_ECS_INSTANCE_ID"
command -v aliyun >/dev/null 2>&1 || die "--deploy requires the aliyun CLI"

log "saving images to tarball"
TARBALL="showra-pilot-images-$IMAGE_TAG.tar"
podman save -o "$TARBALL" \
  "showra/catalog-api:$IMAGE_TAG" \
  "showra/growth-api:$IMAGE_TAG" \
  "showra/showroom-web:$IMAGE_TAG" \
  "showra/admin-web:$IMAGE_TAG" \
  "showra/growth-web:$IMAGE_TAG" \
  "showra/temporal-server:$IMAGE_TAG"

log "uploading tarball to oss://$RELEASE_BUCKET/$RELEASE_PREFIX/$TARBALL"
ossutil cp "$TARBALL" "oss://$RELEASE_BUCKET/$RELEASE_PREFIX/$TARBALL" \
  --region "$REGION"

# 4) 云助手：下载 + podman load + compose up + migrate + 健康探针。
#    命令体不含任何 secret；凭据仍由 ECS 上的 .env（0600）提供。
REMOTE_SCRIPT=$(cat <<REMOTE
set -euo pipefail
cd /opt/showra/runtime
ossutil cp "oss://$RELEASE_BUCKET/$RELEASE_PREFIX/$TARBALL" "$TARBALL" --region "$REGION"
podman load -i "$TARBALL"
rm -f "$TARBALL"
podman-compose up -d
podman-compose exec -T growth-api python manage.py migrate --noinput
podman-compose exec -T catalog-api python manage.py migrate --noinput
podman-compose ps
REMOTE
)

log "invoking Cloud Assistant RunCommand on $ECS_INSTANCE_ID"
COMMAND_ID=$(aliyun ecs RunCommand \
  --RegionId "$REGION" \
  --InstanceId.1 "$ECS_INSTANCE_ID" \
  --Type RunShellScript \
  --WorkingDir /opt/showra/runtime \
  --Timeout 600 \
  --CommandContent "$REMOTE_SCRIPT" \
  --output cols=CommandId rows=Command.CommandId)

log "deploy command submitted (CommandId=$COMMAND_ID); poll invocation for completion"
INVOKE_ID=$(aliyun ecs InvokeCommand \
  --RegionId "$REGION" \
  --InstanceId.1 "$ECS_INSTANCE_ID" \
  --CommandId "$COMMAND_ID" \
  --output cols=InvokeId rows=Invocation.InvokeId)

log "polling invocation $INVOKE_ID (do not print raw output to avoid secret leakage)"
for _ in $(seq 1 40); do
  STATUS=$(aliyun ecs DescribeInvocationResults \
    --RegionId "$REGION" \
    --InvokeId "$INVOKE_ID" \
    --output cols=InvocationStatus rows=Invocation.InvocationResults.InvocationStatus[0] \
    2>/dev/null || true)
  [[ "$STATUS" == "Success" ]] && break
  [[ "$STATUS" == "Failed" ]] && die "Cloud Assistant invocation failed"
  sleep 5
done

[[ "$STATUS" == "Success" ]] || die "deploy did not reach Success (last status: ${STATUS:-unknown})"
log "deploy completed; verify the six public surfaces and container health"
log "done (release prefix: $RELEASE_PREFIX)"
