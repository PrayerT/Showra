# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 仓库概览

Showra 是面向仓库现场的产品资产、专业图册和落地页平台（详见 `README.md`）。本仓库是 Monorepo，包含三个**独立部署单元**：

- **Catalog**（产品事实真源）：`services/api`（Python 3.12 / Django 5 / DRF / Channels / Celery）、`apps/admin_web`（React+Vite）、`apps/showroom_web`（Next.js）、`apps/mobile_flutter`（Flutter 采集端）。数据库 `showra`。
- **Growth**（产品组合自主增长，**迁移中**）：`services/growth_api`（Python 3.12 / Django 5 / DRF / Celery / Temporal / PydanticAI）、`apps/growth_web`（React+Vite）。数据库 `showra_growth`。自 2026-08-22 起其自研轮询编排（Temporal + Celery beat）已废弃，正被 tanchi 取代。
- **Tanchi**（新 Growth 替换）：`services/tanchi`（Bun / Hono / PostgreSQL raw-SQL / Redis+BullMQ，AGPL-3.0 上游 fork）。数据库 `tanchi`。见 `services/tanchi/README-demo.md` 与 `services/tanchi/CLAUDE.md`。

**Growth/Tanchi 不得导入 Catalog 的 Python 模块、连接其数据表或复用其 ORM 模型。** 跨域数据只通过版本化 HTTP API 和 `packages/contracts`（TS DTO/Schema/事件 Envelope）传递。共享的只有基础 UI、契约、本地 PostgreSQL/Redis/Temporal 与工程工具链。

动手改任何模块前，先读根目录 `AGENTS.md`（详细业务约束，同时会被自动加载），并按领域读对应文档（见下方"文档地图"）。保留用户未提交或与当前任务无关的改动。

## 常用命令

基础设施（Docker：PostgreSQL `showra`/`showra_growth`、Redis DB 0/1、Temporal）：

```bash
make infra-up        # 启动 Postgres/Redis/Temporal 并初始化 Growth 数据库与 role
make infra-down
make bootstrap       # uv sync 两个后端 + npm install + flutter pub get
```

本地开发（端口：Catalog API 8000 / Growth API 8001 / admin 5173 / growth web 5174 / showroom 3000）：

```bash
make api-dev             # Catalog API（uvicorn ASGI，含 WebSocket）
make worker              # Catalog Celery worker
make growth-dev          # Growth 全栈：迁移 + API + Celery/Beat + Agent Worker + Web
make growth-api-dev      # 仅 Growth API
make growth-worker       # Growth Celery worker（含 beat）
make growth-agent-worker # Growth Temporal Agent Worker（恢复检查后需重新拉起）
make web-dev-admin / web-dev-growth / web-dev-showroom
make seed                # Catalog 演示数据
```

测试与质量门禁：

```bash
make test                # 两个后端 pytest + Web typecheck/test + Flutter test
make growth-test         # 仅 Growth 后端测试
uv run --project services/api pytest services/api/tests                # Catalog 测试
uv run --project services/growth_api pytest services/growth_api/tests  # Growth 测试
uv run --project services/growth_api pytest services/growth_api/tests/portfolio/test_scan_services.py::test_name  # 单个测试
make lint                # ruff check + format（两个后端）
make growth-lint
npm run typecheck:web / npm run test:web / npm run build:web
npm run lint:css         # stylelint；npm run format:css:check 为 prettier
cd apps/mobile_flutter && flutter analyze && flutter test
```

Growth 专用门禁（CI 等价，改 Growth 代码至少跑 `make growth-check`）：

```bash
make growth-check               # bootstrap + infra 校验 + lint + 迁移漂移 + 测试 + Web 检查
make growth-migration-check     # makemigrations --check --dry-run
make growth-smoke               # 运行态：数据库隔离、Postgres/Redis/API/Worker/Web 健康
make growth-mode-isolation-check
make growth-runtime-smoke       # Temporal runtime 探针
make growth-runtime-replay      # Replay 未过保留期的 binding history
make growth-agent-worker-recovery-check  # 会强杀本地 Agent Worker 的故障门禁，跑完需重拉 worker
make growth-slice5a-fresh-acceptance / growth-slice5b-multitenant-acceptance
```

`growth-ci.yml` 是 Growth 的 CI 真源：backend（ruff、迁移漂移、pytest）、runtime（PostgreSQL+Temporal 门禁）、slice5a/5b、web。CI 与本地确定性测试必须显式使用 `MockProvider`；默认模型提供方 `dashscope` 缺密钥时**明确失败**，不会静默生成 mock 数据。

## 架构

### Catalog（services/api）

Django 应用按领域拆分为 `domains/`（products、pages、assets、capture、ai、channels、integrations、inquiries、analytics、dashboard、transactions 等）。核心原则：

- 事实字段携带来源、证据、置信度和确认状态；关键事实无证据时保持为空；原始素材永久保留，生成资产不得覆盖实拍证据。
- AI 走确定性任务 DAG（业务层不直接调用厂商 API）；3D 必须用户显式触发并经独立北京地域路由。
- 所有创建接口使用 `Idempotency-Key`，异步任务必须幂等；服务端强制租户隔离，前端传入的组织 ID 不作为授权依据。
- 外部 WMS/ERP 是实时库存唯一权威来源，Showra 只显示带来源和更新时间的只读快照。

### Growth（services/growth_api）

业务链：`PortfolioReadModel → CompanyGrowthTeam → GrowthMandate → ProductMarketHypothesis → OpportunityBacklogItem → MarketExperiment → GrowthProgram → AutopilotCampaign → ProspectJourney`。运行链：`RuntimeBinding → TeamRun → TeamWorkItem/AgentArtifact/TeamEvent/MemoryRecord`，两条链不得相互替代。主要 Django app：`teams`、`portfolio`、`market_research`、`organizations`、`journeys`、`providers`、`webhooks`、`audit`、`growth_runtime`。

- **职责划分**：PostgreSQL 保存业务真相、许可、审计、幂等 intent/receipt；Temporal 保存执行历史（Timer/Signal/恢复）。Celery 只承担 outbox 投递、对账、回填等可重建短任务，不运行 Agent、不持有长期 Timer、不和 Temporal 重试同一业务步骤（ADR-0004）。
- **运行时**：每个 `(CompanyGrowthTeam, ExecutionMode)` 对应一个 `CompanyGrowthSupervisorWorkflow`，一次扫描/事件处理由有界 `CompanyGrowthTeamRunWorkflow` 完成；PydanticAI 经 `TemporalDurability` 把模型/工具 I/O 变成 Activity。Workflow 内禁止 ORM、网络、文件等非确定性 I/O。PydanticAI/Temporal 类型只留在适配层，公共 API 与领域模型不得依赖 SDK。
- **执行模式**：`DRY_RUN`/`SANDBOX`/`LIVE` 使用独立 namespace/task queue/Worker/Provider registry，创建后不可修改；DRY_RUN Worker 不加载 LIVE 凭据，模拟数据带 `simulation=true`，不得混入 LIVE 指标。模式不匹配必须 fail closed。
- **发送线性化点**：`DeliveryAttempt PREPARED→SUBMITTED` 的锁/CAS 事务，原子重验全部门槛（团队/binding epoch、stop latch、Mandate/Campaign、Claim/页面、渠道/Provider、抑制、预算、频率、策略）；pause/stop 先提交必须失败关闭。AI 推荐不得覆盖确定性 `BLOCK/REVIEW/DEFER` 决策或成为发送许可。
- **Catalog 同步**：事件（PRODUCT_PUBLISHED/UPDATED/ARCHIVED/CAPACITY_CHANGED/CERTIFICATION_CHANGED）携带稳定 `event_id`、产品内递增 `sequence` 与 Contract 版本；Growth 幂等消费、乱序保护、缺口检测、定期全量对账，只维护只读投影。
- **代码风格**：写操作放 `services.py`，复杂查询放 `selectors.py`，View/Serializer 不承载领域规则；API 错误统一返回 `code`/`message`/`details`/`request_id`；所有组织数据带 `organization_id`；新模型必须带迁移、权限/组织隔离测试和 API 或服务测试。

### 当前最高优先级

自 2026-08-08 起优先完成 `docs/growth/demo-delivery-plan.md` 的 P0～P6：甲方可真实使用的有限 Pilot（非模拟展示）。Pilot 业务数据必须全部来自真实 Catalog 快照、获准真实模型、真实公开来源与真实 Provider，使用 `LIVE`/`simulation=false` lineage 并保留来源/版本/时间/receipt；Simulation Provider、fixture、MockProvider 只用于开发回归。公开企业信息按 Provider/来源准入和只读网络规则运行；真实外发必须先由甲方在产品内完成活动级授权。严格边界与授权状态以 `AGENTS.md` 和 `docs/growth/slice-7-live-shadow-foundation.md` 为准。

## 文档地图

| 要改的内容 | 先读 |
| --- | --- |
| Catalog 任何模块 | `docs/prd.md`、`docs/architecture.md` |
| Growth 后端 | `AGENTS.md`、`docs/growth/PROJECT_SPEC.md`、`docs/growth/architecture/monorepo.md`、`services/growth_api/AGENTS.md`、`services/growth_api/README.md`、`docs/growth/adr/`（尤其 0003/0004/0005） |
| Growth Web | `apps/growth_web/AGENTS.md`、`design-system/showra-growth/MASTER.md` |
| 跨域契约 | `docs/growth/api/`（product-fact、product-portfolio 契约）、`packages/contracts/src/`（先改 Schema 和契约测试，再改生产/消费方） |
| 执行模式/发送边界 | `docs/growth/slice-7-live-shadow-foundation.md`、各 slice 验收文档（`docs/growth/slice-*.md`） |
| 融资 BP | `docs/bp/README.md`（当前版 = `CAPSTONE.md`；改 BP 前先读 README 的数字纪律） |

## 工程注意

- 新依赖使用项目配置的国内镜像源安装，不走代理；不得把代理或凭据写入仓库。
- 正式代码禁止导入 `experiments/growth_agent_sandbox`（仅作架构证据/测试参考）。
- Python 修改必须通过对应项目的 Ruff 与迁移漂移检查。
