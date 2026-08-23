# Showra Monorepo 工作约束

## 工作前必读

- 修改 Catalog 前阅读 `docs/prd.md` 与 `docs/architecture.md`。
- 修改 Growth 前阅读 `docs/growth/PROJECT_SPEC.md`、`docs/growth/architecture/monorepo.md`，以及目标目录内更具体的 `AGENTS.md`。
- 保留用户未提交或与当前任务无关的改动。

## 业务域边界

- `services/api`、`apps/admin_web`、`apps/showroom_web` 与 `apps/mobile_flutter` 属于 Showra Catalog。
- `services/growth_api` 与 `apps/growth_web` 属于 Showra Growth（**迁移中，自研轮询编排已废弃**）。
- `services/tanchi` 属于新的获客运行时（tanchi，Growth 的从简替换，Bun/Hono/PostgreSQL/BullMQ）。
- 三个业务域是独立部署单元。Growth/Tanchi 不得导入 Catalog 领域模块、连接 Catalog 数据表或复用其内部 ORM 模型。
- 跨域数据只通过版本化 HTTP API 和 `packages/contracts` 中的稳定契约传递。
- 可以共享基础 UI、类型契约、本地 PostgreSQL/Redis 实例和工程工具链。

## 可信数据规则

- 事实、推断、假设和未知项必须分开存储和展示。
- AI 生成内容不能反向成为事实证据。
- 产品准备度、产品市场判断、企业硬门槛和发送许可必须分层；ProductMarketScore 与 AccountMatchScore 只用于资源排序，不表示采购或成交概率。
- 自动发送必须同时满足产品市场假设合格、企业硬门槛通过、渠道有效、页面与 Claim 审计通过、发送准备度和 `AutopilotPolicyEngine` 的 `ALLOW` 决策。
- 每次外发以 PostgreSQL 中 `DeliveryAttempt PREPARED→SUBMITTED` 的锁/CAS 事务为线性化点，同时重验
  团队/binding epoch/generation、Journey stop latch、Mandate/Campaign、Claim/页面/消息、渠道/
  Provider、Admission、抑制、预算、频率和策略；pause/stop 先提交时必须失败关闭，不能只等 Signal。
- 权限、组织隔离、状态转换、计分、频率、预算、抑制、审计和外发许可必须由确定性服务端代码执行。
- 只允许公开企业渠道或授权商业数据；不得抓取受限制个人信息、绕过验证码或自动化无正式接口的平台。
- 回复、询价、索样、退订、投诉和复杂技术承诺必须停止相关自动跟进，并按规格转人工或永久抑制。
- 工厂授权 `GrowthMandate` 经营边界，不逐产品创建 Campaign；AI 扫描全部允许产品并生成可解释的产品—市场假设，工厂只确认真实商业限制和范围外扩。
- AI 推荐不能覆盖平台安全策略或确定性 `BLOCK/REVIEW/DEFER` 决策。
- 正常获客路径不得要求用户提供目标企业名单、来源网址、搜索结果或证据正文。`AccountResearcher`
  必须在 Mandate 内自主生成查询并调用已批准 Search Provider；独立 `SourceVerifier` 必须通过
  SourceFetch/官方登记/官网归属来源重新取证，不能把搜索摘要或前一 Agent 的结论直接升级为事实。
  企业主体、直接客户关系和渠道资格的最终状态仍由确定性证据门计算；无法验证时继续搜索、
  `REVIEW/EXCLUDED` 或按异常转人工，不把日常取证退回给用户。
- 用户或 CRM 导入的企业只能标记为 `USER_ASSERTED_SEED`，必须进入与自主发现线索相同的独立验证
  流程，不能直接成为 `VERIFIED`、创建可发送 Journey 或绕过企业硬门槛。Campaign 活动级授权冻结
  自动选择规则、范围和额度，不得退化为上传名单或逐企业勾选批准。
- AI 不得超出当前 Mandate 自动增加总预算、进入未授权国家或仅根据页面访问率扩大资源；产品能力应
  支持可配置的多实验并发，实际并发度由 Mandate、预算、Provider 容量和风险门共同限制。
- `GrowthMandate.auto_expand_policy` 是用户设置的「可扩展元边界」：只有确定性服务可在该边界内自动
  创建并激活新 Mandate 版本（地区/行业/渠道/额度等允许方向的单调扩展）；越界提案只能生成 `DRAFT`
  等待 `ORG_ADMIN` 激活。Agent 不能直接修改 Mandate，也不能自行扩大元边界。

## 当前实施范围

### 当前最高优先级：甲方真实 Pilot

- 开始或续接 Growth 工作时，先阅读 `docs/growth/CURRENT_STATUS_AND_PLAN.md`；该文件是当前进度、
  证据边界、剩余任务和工时的本地续接台账。里程碑变化必须同步更新，不能只记录在对话中。
- 自 2026-08-08 起，优先完成 `docs/growth/demo-delivery-plan.md` 中 P0～P6。这里的 Demo 是甲方可
  真实使用的有限 Pilot，不是模拟展示环境。
- 甲方可见业务数据必须来自真实 Catalog ProductSnapshot、获准真实模型、真实公开企业来源、真实
  Showra 页面、真实企业渠道和真实 Provider/Webhook；必须使用 `LIVE`、`simulation=false` 的独立
  lineage，并保留来源、版本、时间和 receipt。
- Simulation Provider、fixture、TestModel 和 MockProvider 仅用于开发回归，不得混入 Pilot 的业务
  对象、指标或页面，也不得被展示为真实企业、真实发送或真实互动。
- 系统不得把单产品、单地区、单 Provider、单实验或任何企业数量硬编码成产品上限；必须支持多租户、
  多产品市场、多 Provider、可配置批次与有界并发。
- 长期团队可以持续运行，但每个 Campaign、批次、时间窗和 Provider 调用必须受 Mandate、Campaign
  授权、预算、Provider 容量、企业频率、抑制和质量风险共同形成的动态额度约束；扩量只重复同一任务
  模板，不得重写业务链路。
- “授权并启动”必须进入 Portfolio → Experiment → Graduation → GrowthProgram → Journey 的业务
  编排；`RUNTIME_PROBE` 只能作为基础设施探针，不能冒充 Pilot。
- 可以实现真实发送能力，但首次联系第三方前必须由甲方在产品内对具体 Campaign 完成一次活动级授权；
  开发请求、代码测试或组织级 Mandate 都不能代替该授权。
- 公开企业信息研究默认允许在 Mandate、预算、Provider/来源准入和只读网络策略内运行。甲方无需逐站
  授权，也无需在产品界面选择或审阅底层渠道；系统在后台保存来源、时间和 receipt。允许范围包括获准
  Search Provider 返回的公开企业来源、B2B 企业目录、候选企业官网和其他已准入公开企业页面。
- 公开读取不得绕过登录、验证码或访问控制，不得访问内网/本机地址，不得采集受限制个人信息，也不得
  产生邮件、消息、表单提交、页面发布等客户侧写操作。来源未准入或网络策略不匹配时，只阻断该次读取，
  不把通用 Network/canonical SourceFetch 整体关闭。
- 除可复现 P0 外，不得让与首个有限 Pilot 无关的通用安全抽象、V3 协议或未来平台能力抢占 P1～P6。

- Growth Slice 4“实验转正与持续 GrowthProgram”已通过本地 PostgreSQL、Temporal、Continue-As-New、
  Replay、模式隔离、Worker 强杀恢复与 OS deny-egress 验收，结论为 `DRY_RUN_E2E_ACCEPTED`。Slice 5A
  fresh 与 Slice 5B 三租户/50 产品/多轮稳定重放均已通过；Slice 5B 结论为
  `SLICE5B_MULTITENANT_DRY_RUN_ACCEPTED`，只证明有界并发、隔离、恢复、账本幂等和零外发，不证明
  真实买家、无限持续运行或长期公平。LIVE Shadow 本地 runtime/transfer/provider/PostgreSQL 基础门禁
  当前结论为 `FOUNDATION_ACCEPTED`，但 Slice 7 基础设施加固尚未完成。通用公开企业 Network/
  canonical SourceFetch 改为按准入范围受控开放；Canary 和发送在独立授权前继续
  失败关闭。新 LIVE Study 必须冻结
  `STRICT_V2` READY 产品评估、SELECTED 非 stale 假设、
  唯一 Provider 与精确研究范围；历史 `LEGACY_BLOCKED` Study 不得执行。严格边界见
  `docs/growth/slice-7-live-shadow-foundation.md`。
- 该授权允许真实企业公开信息的只读搜索与 LIVE Shadow 验证，也允许实现受发送门保护的后续代码；
  未获得独立的真实外发授权前，不得向任何第三方发送邮件、消息、表单或产生其他客户侧写操作，
  LIVE Canary/真实发送必须保持 fail closed。
- 每个供应商组织最多一个非退休 `CompanyGrowthTeam`。业务链是 Mandate → Hypothesis → Experiment
  → GraduationDecision → GrowthProgram → Campaign → Journey；运行链是 RuntimeBinding → TeamRun →
  TeamWorkItem → AgentArtifact/TeamEvent/MemoryRecord，两者不得相互替代。
- 正式运行时选择 Django/PostgreSQL 控制面、Temporal 持久编排和 PydanticAI 类型化 Agent。Celery
  只承担 outbox 投递、对账、回填、清理等可重建短任务，不运行 Agent、不持有长期 Timer，也不和
  Temporal 重试同一业务步骤。详见 ADR-0004。
- `DRY_RUN/SANDBOX/LIVE` 与 Experiment、GrowthProgram 等各自状态机正交。执行模式创建后不可修改；DRY_RUN 使用独立
  namespace/task queue/Worker/Provider registry 且不加载 LIVE 凭据，客户侧外部副作用必须为 0。
- Slice 1 已实现 `RUNTIME_PROBE` 控制面、生产 Temporal 本地运行、Replay、Continue-As-New 与 Worker
  强杀恢复证据；该 profile 仍不得注册业务 Provider、产生市场对象或计入 DRY_RUN 业务验收。
- Slice 2 允许实现版本化 Catalog Portfolio Contract、只读投影、SimulationScenario/manifest/override、
  mode-bound Portfolio/Product Snapshot、ProductPromotionAssessment、四个指定角色的结构化产物、
  ProductMarketHypothesis、OpportunityBacklogItem，以及对应只读 API/经营看板。
- Slice 2 不得创建 MarketExperiment、GrowthProgram、Campaign、Journey、Search/Page/Channel/Event
  Provider、客户触达或任何 LIVE 外部副作用；终点只能是可追溯地自动选择一个合格产品—市场假设。
- Slice 3 已实现 DRY_RUN MarketExperiment、Campaign、Journey、四类 Simulation Provider、发送线性化、
  行为事件、一次跟进、抑制与 Handoff；该结论是 `DRY_RUN_JOURNEY_ACCEPTED`，不是完整
  `DRY_RUN_E2E_ACCEPTED`，也不是真实买家或 LIVE 外发证据。
- 正式代码不得导入 `experiments/growth_agent_sandbox`；沙箱只能作为架构证据和测试参考。

## Growth 本地工作流

- `make growth-dev`：同步 Growth 依赖、启动 PostgreSQL/Redis、执行迁移并启动 API、Celery Worker 和 Growth Web。
- `make growth-smoke`：检查数据库隔离、PostgreSQL、Redis、API、Worker 和 Web 运行状态。
- `make growth-migrate`：执行 Growth 独立数据库迁移。
- `make growth-check`：执行 Growth CI 等价的 lint、迁移漂移、后端测试、Web 类型检查、测试和构建。
- `make infra-down`：停止共享的本地 PostgreSQL/Redis 基础设施。
- Phase 0、Slice 2、Slice 3 验收结果分别见 `docs/growth/phase-0-acceptance.md`、
  `docs/growth/slice-2-acceptance.md`、`docs/growth/slice-3-acceptance.md`；Slice 5B 证据边界见
  `docs/growth/slice-5b-acceptance.md`；LIVE Shadow 基础边界见
  `docs/growth/slice-7-live-shadow-foundation.md`；Portfolio Autopilot 规格与
  垂直切片见 `docs/growth/PROJECT_SPEC.md`，后续变更必须持续保持 Growth CI 绿色。
- Slice 1 已把 Temporal Server/Growth Agent Worker 纳入本地启动、健康检查和 CI；Slice 2 必须保留
  现有 Replay、Continue-As-New、Worker 恢复和 mode isolation 门禁。
- 新依赖继续使用项目配置的国内镜像源安装，不通过 Clash 流量；不得把代理或凭据写入仓库。

## 验证

- Catalog 后端：`uv run --project services/api pytest services/api/tests`
- Growth 后端：`uv run --project services/growth_api pytest services/growth_api/tests`
- Web：`npm run typecheck:web`、`npm run test:web` 和 `npm run build:web`
- Python 修改必须通过对应项目的 Ruff 检查与迁移漂移检查。
