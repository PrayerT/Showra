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
- 产品准备度、产品市场判断、企业硬门槛和发送许可必须分层；ProductMarketScore 与 AccountMatchScore 只用于资源排序，不表示采购或成交概率。
- 自动发送必须同时满足产品市场假设合格、企业硬门槛通过、渠道有效、页面与 Claim 审计通过、发送准备度和 `AutopilotPolicyEngine` 的 `ALLOW` 决策。
- 权限、组织隔离、状态转换、计分、频率、预算、抑制、审计和外发许可必须由确定性服务端代码执行。
- 只允许公开企业渠道或授权商业数据；不得抓取受限制个人信息、绕过验证码或自动化无正式接口的平台。
- 回复、询价、索样、退订、投诉和复杂技术承诺必须停止相关自动跟进，并按规格转人工或永久抑制。
- 工厂授权 `GrowthMandate` 经营边界，不逐产品创建 Campaign；AI 扫描全部允许产品并生成可解释的产品—市场假设，工厂只确认真实商业限制和范围外扩。
- AI 推荐不能覆盖平台安全策略或确定性 `BLOCK/REVIEW/DEFER` 决策。
- AI 不得自动增加总预算、进入新国家或仅根据页面访问率扩大资源；Demo 同时最多运行一个 MarketExperiment。

## 当前实施范围

- Growth Phase 0 已通过验收；Portfolio Autopilot Slice 0 规格与约束已正式更新，本次不实施业务代码。
- 当前产品根链路为 `PortfolioSnapshot → GrowthMandate → ProductMarketHypothesis → MarketExperiment → GraduationDecision → GrowthProgram → AutopilotCampaign → ProspectJourney`。
- 下一次只有在用户明确要求实现后才进入 Slice 1；Slice 1 仅允许 PortfolioReadModel、PortfolioSnapshot、ProductSnapshot、GrowthMandate、Catalog fixture/事件 Contract、组织隔离、状态机和审计。
- Slice 1 不实现假设、实验、GrowthProgram、真实页面、搜索、发送或跟进；不得提前实现多实验并行、复杂多 Agent、自动扩预算、多渠道、CRM 或自动报价。

## Growth 本地工作流

- `make growth-dev`：同步 Growth 依赖、启动 PostgreSQL/Redis、执行迁移并启动 API、Celery Worker 和 Growth Web。
- `make growth-smoke`：检查数据库隔离、PostgreSQL、Redis、API、Worker 和 Web 运行状态。
- `make growth-migrate`：执行 Growth 独立数据库迁移。
- `make growth-check`：执行 Growth CI 等价的 lint、迁移漂移、后端测试、Web 类型检查、测试和构建。
- `make infra-down`：停止共享的本地 PostgreSQL/Redis 基础设施。
- Phase 0 验收结果见 `docs/growth/phase-0-acceptance.md`；Portfolio Autopilot 规格与垂直切片见 `docs/growth/PROJECT_SPEC.md`，后续变更必须持续保持 Growth CI 绿色。

## 验证

- Catalog 后端：`uv run --project services/api pytest services/api/tests`
- Growth 后端：`uv run --project services/growth_api pytest services/growth_api/tests`
- Web：`npm run typecheck:web`、`npm run test:web` 和 `npm run build:web`
- Python 修改必须通过对应项目的 Ruff 检查与迁移漂移检查。
