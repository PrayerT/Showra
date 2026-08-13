# Showra 本地 InvenTree

这是一个与 Showra PostgreSQL、Redis 和 Growth 完全分离的 InvenTree 实例，作为首个可用 WMS 权威库存源。部署固定到 InvenTree `1.5.0`，结构遵循官方 Docker Compose 方案：PostgreSQL、Redis、InvenTree Server、Worker 和 Caddy。

## 一键启动

前置条件：Docker Desktop / Docker Engine、Docker Compose、OpenSSL 和 curl。

```bash
cd infra/inventree
./bootstrap.sh
```

脚本会生成被 Git 忽略的 `.env`、初始化独立数据库、创建本地管理员并启动全部容器。不会连接或修改 Showra 的 PostgreSQL。

- Web：<http://localhost:8123>
- API 根路径：<http://localhost:8123/api/>
- API 文档：<http://localhost:8123/api-doc/>
- 健康与版本：<http://localhost:8123/api/>（`/api/version/` 在 1.5.0 中需要认证）
- 管理员用户名：`showra_admin`
- 管理员密码：仅保存在本地 `infra/inventree/.env`

读取本地管理员密码：

```bash
cd infra/inventree
awk -F= '$1 == "INVENTREE_ADMIN_PASSWORD" {print substr($0, index($0, "=") + 1)}' .env
```

## 健康检查

```bash
cd infra/inventree
docker compose ps
curl --fail --silent --show-error http://localhost:8123/api/
```

查看日志：

```bash
docker compose logs --tail=100 server worker proxy
```

## 获取 Showra 对接令牌

InvenTree 官方 API 支持 Basic Auth 换取用户令牌。下面的命令会创建/轮换一个名为 `showra-catalog` 的令牌，并把令牌 JSON 输出到终端：

```bash
cd infra/inventree
set -a
source .env
set +a
curl --fail --silent --show-error \
  --user "${INVENTREE_ADMIN_USER}:${INVENTREE_ADMIN_PASSWORD}" \
  "${INVENTREE_SITE_URL}/api/user/me/token/?name=showra-catalog"
```

Showra 连接参数：

```text
base_url = http://localhost:8123
authorization = Token <返回的 token>
```

## 接入 Showra（仅平台运维）

InvenTree 是 Showra 的托管实现细节。企业老板不需要知道它的部署方式，也不会在
Showra 日常界面中填写地址、Token、时区或仓库编号。平台运维完成本节配置后，企业侧只会看到
“启用仓库管理”“同步库存”和库存明细。

首次接入由平台运维保存服务地址和 API Token。Showra 的托管库存接口会自动完成健康检查、选择
可用仓库、激活连接、按相同 SKU 建立映射并执行首次同步；日常同步不依赖老板理解或操作底层 WMS。
页面只展示在库、预留、可用数量及来源更新时间。

将以下配置注入 Catalog API 的服务端环境（不要交给浏览器）：

```text
SHOWRA_MANAGED_INVENTORY_ORGANIZATION=<企业 UUID 或 slug>
SHOWRA_MANAGED_INVENTORY_BASE_URL=http://127.0.0.1:8123
SHOWRA_MANAGED_INVENTORY_API_TOKEN=<服务端 Token>
SHOWRA_MANAGED_INVENTORY_SOURCE_TIMEZONE=Asia/Shanghai
SHOWRA_MANAGED_INVENTORY_VERIFY_SSL=false
```

本地 HTTP 使用 `VERIFY_SSL=false`；生产环境应使用 HTTPS 并设为 `true`。每套托管运行配置只绑定一个
Showra 企业，避免不同企业共享同一库存源。

将以下配置注入 Showra API 服务端环境；`ORGANIZATION` 必须是 Pilot 企业的 UUID 或 slug，避免多个
Showra 租户读取同一套托管库存：

```dotenv
SHOWRA_MANAGED_INVENTORY_ORGANIZATION=<organization-uuid-or-slug>
SHOWRA_MANAGED_INVENTORY_BASE_URL=http://inventree-server:8000
SHOWRA_MANAGED_INVENTORY_API_TOKEN=<server-side-token>
SHOWRA_MANAGED_INVENTORY_SOURCE_TIMEZONE=Asia/Shanghai
SHOWRA_MANAGED_INVENTORY_VERIFY_SSL=true
```

排障时，平台运维也可以执行：

```bash
cd ../..
uv run --project services/api python services/api/manage.py \
  sync_inventree_inventory \
  --organization <organization-slug-or-uuid> \
  --connection <connection-name-or-uuid> \
  --auto-map-sku \
  --check-only
```

首次同步建议保留 `--auto-map-sku`：只有 InvenTree Part `IPN` 与 Showra `ProductVariant.sku` 完全一致时才自动建立映射。去掉 `--check-only` 后执行仓库、库位和库存快照同步；`--dry-run` 用于拉取并校验但不写入快照。

## 日常操作

```bash
cd infra/inventree
docker compose up -d
docker compose stop
docker compose down
docker compose pull
```

持久数据位于 Compose 命名卷中。`docker compose down` 不删除数据；只有显式增加 `--volumes` 才会删除 InvenTree 数据库与文件。

如果 `8123` 被占用，同时修改 `.env` 中的 `INVENTREE_HTTP_PORT` 和 `INVENTREE_SITE_URL`，再重启服务。

## 版本与来源

- InvenTree Docker 安装：<https://docs.inventree.org/en/stable/start/docker_install/>
- InvenTree API 鉴权：<https://docs.inventree.org/en/stable/api/>
- 固定镜像：`inventree/inventree:1.5.0`

PostgreSQL、Redis 和 Caddy 默认走仓库已有的 DaoCloud 镜像前缀。InvenTree 本身使用官方镜像，因为该镜像当前不在 DaoCloud 公共镜像白名单；可通过 `.env` 的 `INVENTREE_IMAGE` 覆盖为企业镜像仓库地址。

`1.5.0` 是部署当天（2026-08-12）通过 GitHub 官方 Releases 和 Docker manifest 核验的最新正式版本。这里固定版本而不使用浮动的 `stable`，确保本地与 Pilot 环境可复现。升级时先备份命名卷，再修改 `.env` 和 `.env.example` 的 `INVENTREE_TAG`，执行：

```bash
docker compose pull server worker
docker compose run --rm server invoke update
docker compose up -d
curl --fail --silent --show-error http://localhost:8123/api/
```
