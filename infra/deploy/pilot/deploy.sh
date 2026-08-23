#!/usr/bin/env bash
# Showra Pilot 阿里云自动部署（安全、可复现、不展开运行时密钥）。
#
# 流程：本地构建 ARM64 镜像 → docker save 成 tarball → 上传 Release OSS Bucket
# → 云助手在 ECS 上下载并 docker load → docker compose up -d → migrate → 健康探针。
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

command -v docker >/dev/null 2>&1 || die "docker is required"
docker compose version >/dev/null 2>&1 || die "docker compose is required"

# 1) 构建 ARM64 镜像（镜像内无密钥）。
log "building ARM64 images (tag=$IMAGE_TAG)"
build_image() {
  local dockerfile="$1" image="$2"
  shift 2
  docker build \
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
build_image tanchi-api.Dockerfile tanchi-api
build_image tanchi-web.Dockerfile tanchi-web \
  --build-arg VITE_API_URL=https://tanchi-api.yisuitec.com

# 2) 校验 docker compose 展开（不联网）。本地没有运行时密钥，用占位值只做
#    结构校验；真实密钥只存在于 ECS 的 runtime/.env（0600），在远端 up 时生效。
log "validating docker compose config"
(
  cd "$COMPOSE_DIR"
  DUMMY_ENV="$(mktemp)"
  trap 'rm -f "$DUMMY_ENV"' EXIT
  grep -oE '\$\{[A-Z0-9_]+' compose.yaml | sed 's/\${//' | sort -u | while IFS= read -r var; do
    printf '%s=placeholder\n' "$var" >> "$DUMMY_ENV"
  done
  docker compose --env-file "$DUMMY_ENV" config --quiet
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
docker save -o "$TARBALL" \
  "showra/catalog-api:$IMAGE_TAG" \
  "showra/growth-api:$IMAGE_TAG" \
  "showra/showroom-web:$IMAGE_TAG" \
  "showra/admin-web:$IMAGE_TAG" \
  "showra/growth-web:$IMAGE_TAG" \
  "showra/temporal-server:$IMAGE_TAG" \
  "showra/tanchi-api:$IMAGE_TAG" \
  "showra/tanchi-web:$IMAGE_TAG"

log "uploading tarball to oss://$RELEASE_BUCKET/$RELEASE_PREFIX/$TARBALL"
aliyun oss cp "$TARBALL" "oss://$RELEASE_BUCKET/$RELEASE_PREFIX/$TARBALL" \
  --region "$REGION" \
  --endpoint oss-cn-beijing.aliyuncs.com

log "generating short-lived signed download URL"
DOWNLOAD_URL=$(aliyun oss sign "oss://$RELEASE_BUCKET/$RELEASE_PREFIX/$TARBALL" \
  --timeout 900 \
  --endpoint oss-cn-beijing.aliyuncs.com | head -n 1)

# 4) 云助手：下载 + docker load + compose up + migrate + 健康探针。
#    命令体只携带短时签名 URL，不写入长期 OSS 凭据。
REMOTE_SCRIPT=$(cat <<REMOTE
set -euo pipefail
cd /opt/showra/runtime
curl -fsSL "$DOWNLOAD_URL" -o "$TARBALL"
docker load -i "$TARBALL" > /tmp/showra-load.log 2>&1
rm -f "$TARBALL"
# docker save 会写入 docker.io/ 命名空间，而 podman-compose 短名解析为 localhost/；
# 显式重打标签，避免 compose 命中旧镜像。
for image in catalog-api growth-api showroom-web admin-web growth-web tanchi-api tanchi-web; do
  docker tag "docker.io/showra/\$image:$IMAGE_TAG" "localhost/showra/\$image:$IMAGE_TAG" 2>/dev/null || true
done
# podman-compose 会把 podman run/exec 的完整命令行（含 -e SECRET=...）打到
# 执行结果里，因此把 up 和 migrate 输出重定向到文件，只保留不含密钥的 ps 摘要。
docker compose up -d > /tmp/showra-compose-up.log 2>&1
docker compose exec -T growth-api python manage.py migrate --noinput > /tmp/showra-migrate-growth.log 2>&1
docker compose exec -T catalog-api python manage.py migrate --noinput > /tmp/showra-migrate-catalog.log 2>&1
# LIVE 模式隔离门禁：迁移若回退了冻结触发器（如 0057 回退 0035/0036），
# 这里会立刻失败，而不是等 live worker 启动后才崩溃。
GROWTH_LIVE_DATABASE_URL="\$(grep -E '^GROWTH_LIVE_DATABASE_URL=' .env | head -n1 | cut -d= -f2-)"
docker exec --env GROWTH_DATABASE_URL="\$GROWTH_LIVE_DATABASE_URL" showra-pilot_growth-api_1 \
  python manage.py check_growth_mode_isolation \
  --expected-mode LIVE --expected-role showra_growth_live > /tmp/showra-live-isolation.log 2>&1
docker compose ps
REMOTE
)

log "invoking Cloud Assistant RunCommand on $ECS_INSTANCE_ID"
RUN_RESULT=$(aliyun ecs RunCommand   --RegionId "$REGION"   --InstanceId.1 "$ECS_INSTANCE_ID"   --Type RunShellScript   --WorkingDir /opt/showra/runtime   --Timeout 600   --CommandContent "$REMOTE_SCRIPT")
COMMAND_ID=$(printf '%s' "$RUN_RESULT" | jq -r '.CommandId')
INVOKE_ID=$(printf '%s' "$RUN_RESULT" | jq -r '.InvokeId')

log "deploy command submitted (CommandId=$COMMAND_ID, InvokeId=$INVOKE_ID)"
# 远端 RunCommand 超时为 600s；轮询窗口需覆盖它，避免误报 "did not reach Success"。
for _ in $(seq 1 150); do
  RESULT_JSON=$(aliyun ecs DescribeInvocationResults     --RegionId "$REGION"     --InvokeId "$INVOKE_ID" 2>/dev/null || true)
  STATUS=$(printf '%s' "$RESULT_JSON" | jq -r '.Invocation.InvocationResults.InvocationResult[0].InvocationStatus // empty' 2>/dev/null || true)
  [[ "$STATUS" == "Success" ]] && break
  [[ "$STATUS" == "Failed" ]] && die "Cloud Assistant invocation failed"
  sleep 5
done

[[ "$STATUS" == "Success" ]] || die "deploy did not reach Success (last status: ${STATUS:-unknown})"
log "deploy completed; verify the six public surfaces and container health"
log "done (release prefix: $RELEASE_PREFIX)"
