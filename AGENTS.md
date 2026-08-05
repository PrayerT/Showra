# Showra Monorepo 工作约束

## 工作前必读

- 修改 Catalog 前阅读 `docs/prd.md` 与 `docs/architecture.md`。
- 修改 Growth 前阅读 `docs/growth/PROJECT_SPEC.md`、`docs/growth/architecture/monorepo.md`，以及目标目录内更具体的 `AGENTS.md`。
- 保留用户未提交或与当前任务无关的改动。

## 业务域边界

- `services/api`、`apps/admin_web`、`apps/showroom_web` 与 `apps/mobile_flutter` 属于 Showra Catalog。
- `services/growth_api` 与 `apps/growth_web` 属于 Showra Growth。
- 两个业务域是独立部署单元。Growth 不得导入 Catalog 领域模块、连接 Catalog 数据表或复用其内部 ORM 模型。
- 跨域数据只通过版本化 HTTP API 和 `packages/contracts` 中的稳定契约传递。
- 可以共享基础 UI、类型契约、本地 PostgreSQL/Redis 实例和工程工具链。

## 可信数据规则

- 事实、推断、假设和未知项必须分开存储和展示。
- AI 生成内容不能反向成为事实证据。
- 技术与合规硬门槛优先于机会评分；评分只用于资源排序，不表示采购或成交概率。
- 权限、组织隔离、状态转换、计分、审计和外发许可必须由确定性服务端代码执行。

## 当前实施范围

- Growth Phase 0 已通过本地与托管 CI 验收，当前进入 Phase 1：可信事实与能力模型。
- Phase 1 首个垂直切片限定为 `EvidenceObject → Claim → 人工审核 → AuditEvent`；完成该切片验收后再扩展 SupplierProfile、Capability、Product Fact Snapshot 导入与验证任务。
- 当前不得实现 Phase 2 及之后的 IndustryModel、TargetAccount、DemandSignal、Opportunity 或 EngagementPlay 业务功能。

## Growth 本地工作流

- `make growth-dev`：同步 Growth 依赖、启动 PostgreSQL/Redis、执行迁移并启动 API、Celery Worker 和 Growth Web。
- `make growth-smoke`：检查数据库隔离、PostgreSQL、Redis、API、Worker 和 Web 运行状态。
- `make growth-migrate`：执行 Growth 独立数据库迁移。
- `make growth-check`：执行 Growth CI 等价的 lint、迁移漂移、后端测试、Web 类型检查、测试和构建。
- `make infra-down`：停止共享的本地 PostgreSQL/Redis 基础设施。
- Phase 0 验收结果见 `docs/growth/phase-0-acceptance.md`；后续变更必须持续保持 Growth CI 绿色。

## 验证

- Catalog 后端：`uv run --project services/api pytest services/api/tests`
- Growth 后端：`uv run --project services/growth_api pytest services/growth_api/tests`
- Web：`npm run typecheck:web`、`npm run test:web` 和 `npm run build:web`
- Python 修改必须通过对应项目的 Ruff 检查与迁移漂移检查。
