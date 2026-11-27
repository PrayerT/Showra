# Showra

Showra 是面向仓库现场的产品资产、专业图册和落地页平台。用户通过手机照片、视频和语音把仓库实物建立为可信、可追溯、可审核的产品档案与销售资产，并将其发布为公开目录或客户专属询价页面。Showra 可连接已有 WMS/ERP，但库存权威数据仍由外部系统管理。

当前仓库已完成 MVP 三端页面重构与核心业务闭环：移动采集、供应商管理、买家展厅、平台运营、异步生成任务和证据审计均已接入真实 API。实现边界以 [产品需求文档](docs/prd.md) 为准。

## 技术栈

- `apps/mobile_flutter`：Flutter 移动采集端
- `apps/admin_web`：React + Vite 供应商管理后台
- `apps/showroom_web`：Next.js 买家公开页与客户专属页
- `apps/growth_web`：React + Vite 产品组合自主增长端（Growth 独立部署单元）
- `services/api`：Python 3.12、Django 5、DRF、Channels、Celery
- `services/growth_api`：Python 3.12、Django 5、DRF、Celery（独立数据库与迁移）
- `domains/integrations`：外部系统连接、SKU 映射、只读库存快照、CSV 导入导出与展示策略
- PostgreSQL：业务数据、证据链和事件数据
- Redis：任务队列、Channel Layer、缓存与幂等锁
- OSS/CDN：原始素材和派生资产；通过 `StorageAdapter` 隔离实现
- DashScope：仅由后端 `ModelGateway` 与实时语音中继调用；测试通过显式配置使用 `MockProvider`

## 本地启动

要求：Python 3.12+、`uv`、Node.js 22+、Flutter 3.32+、Docker。构建 Android 还需要 JDK 17 和 Android SDK 36（最低运行版本为 Android 7.0 / API 24）。

```bash
cp .env.example .env
make infra-up
make bootstrap
uv run --project services/api python services/api/manage.py migrate
make api-dev
```

English accelerator demo (MCP + skills, no DashScope key): [docs/demo-quickstart-en.md](docs/demo-quickstart-en.md).

分别启动 Web 端：

```bash
make web-dev-admin
make web-dev-showroom
```

Showra Growth 与 Catalog 位于同一 Monorepo，但保持独立服务和数据边界。首次创建基础设施卷时会同时建立 `showra` 与 `showra_growth` 数据库：

```bash
make growth-dev
```

`make growth-dev` 会同步 Growth 后端与 Web 依赖、启动 PostgreSQL、Redis、Temporal，执行迁移，并统一启动 API、Celery/Beat、独立 Growth Agent Worker 和 Growth Web。Growth 本地端口为 API `8001`、Web `5174`，通过版本化 Product Fact 契约与 Catalog 联调，不直接访问 Catalog 数据表。

另一个终端可以执行 Growth 运行态冒烟与质量门禁：

```bash
make growth-smoke
make growth-check
make growth-mode-isolation-check
make growth-runtime-smoke
make growth-runtime-replay
make growth-agent-worker-recovery-check
```

`growth-agent-worker-recovery-check` 是会强杀本地 Agent Worker 的专用故障门禁；成功后它会停止为
恢复验收拉起的替代 Worker，随后 Make target 再 Replay 全部未过保留期的 binding history。若要继续
联调，需要重新执行 `make growth-agent-worker`。详细边界见
[Growth API README](services/growth_api/README.md)。

Phase 0 与 Slice 2 的历史验收记录仍分别保留在
[Growth Phase 0 验收记录](docs/growth/phase-0-acceptance.md)和
[Growth Slice 2 验收记录](docs/growth/slice-2-acceptance.md)。Slice 3 已完成 production-equivalent
DRY_RUN Journey 本地验收，结果见 [Growth Slice 3 验收记录](docs/growth/slice-3-acceptance.md)。Slice 4
的实验转正、第二个 GrowthProgram Campaign、Memory v2 和 Program Supervisor 已通过正式
PostgreSQL + Temporal、Replay、Worker 恢复与 deny-egress 验收，结果见
[Growth Slice 4 验收记录](docs/growth/slice-4-acceptance.md)。当前最高结论为固定模拟场景下的
`DRY_RUN_E2E_ACCEPTED`，并已完成 Slice 5A fresh 与 Slice 5B 三租户/50 产品有界 DRY_RUN 验收；
LIVE Shadow 当前仅为 `FOUNDATION_ACCEPTED`、Slice 7 未完成。它们都不证明真实买家、真实送达或
LIVE 外发能力，任何真实发送仍须独立 Campaign 授权。最新进度、数据库快照、证据边界、剩余任务和
工时统一见 [Growth 当前进度与交付计划](docs/growth/CURRENT_STATUS_AND_PLAN.md)。

默认模型提供方是 `dashscope`，缺少服务端 DashScope Secret 时会明确失败，不会静默生成 mock 数据。CI 和需要确定性结果的本地测试会显式切换到 `MockProvider`。API 必须通过 ASGI 命令启动，`make api-dev` 已包含 HTTP 与 WebSocket 支持。

## 验证与构建

```bash
make test
npm run test -w @showra/growth-web
npm run build -w @showra/admin-web
npm run build -w @showra/growth-web
npm run build -w @showra/showroom-web
cd apps/mobile_flutter && flutter analyze && flutter build apk --debug
```

页面架构见 [页面信息架构](docs/page-information-architecture.md)，Pencil 全页面原型及 29 张画板导出见 [原型索引](exports/showra-prototype/README.md)。

产品边界与库存集成分期见 [产品定位与库存系统集成方案](docs/product-positioning-and-inventory-integration.md)。

Catalog 产品从 AI 草稿、企业确认到 Growth 可读不可变快照的边界见
[推广档案与出站事实边界](docs/catalog-promotion-profile.md)。

同一 Monorepo 内独立部署的 Showra Growth 产品线，其产品与工程边界见 [Showra Growth 工程规格](docs/growth/PROJECT_SPEC.md)。

## 核心工程约束

- 事实字段携带来源、证据、置信度和确认状态；关键事实无证据时保持为空。
- 原始素材永久保留，生成资产不得覆盖或伪装为实拍证据。
- AI 使用确定性任务 DAG；业务层不直接调用厂商 API。
- 所有创建接口使用 `Idempotency-Key`，异步任务必须幂等。
- 服务端强制租户隔离；前端传入的组织 ID 不作为授权依据。
- 外部 WMS/ERP 是实时库存的唯一权威来源；Showra 只显示带来源和更新时间的只读快照。
- 3D 必须由用户明确触发，并固定通过独立北京地域配置路由。
