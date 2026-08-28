# Showra Growth Monorepo 架构

## 部署与数据边界

```text
Catalog clients → Catalog API (services/api) → showra database
                         │
                         └─ versioned Portfolio/Snapshot/Page API + events
                                                        │
                                                        ↓
Growth Web → Growth API (services/growth_api) → showra_growth PostgreSQL
                    ↑                                   │       ↑
                    │ signed Provider webhooks          │outbox │business results/refs
                    │                                   ↓       │
Search/Page/Channel Providers              Celery dispatcher/reconciler
                    ↑                                   │ command/signal
                    │                                   ↓
                    └────── Growth Agent Workers ↔ Temporal Server
                                  │
                                  └─ PydanticAI / approved AI Gateway
```

Catalog 和 Growth 位于同一仓库以共享契约、工具链和联调上下文，但属于独立部署单元。数据库、迁移
历史、Celery 命名空间、Temporal namespace/task queue、Provider 密钥和发布节奏独立。

Growth 中 PostgreSQL 保存业务真相，Temporal 保存执行历史、Timer、Signal、取消与恢复状态。两侧只以
稳定 ID 和版本化小型 DTO 交互。应用自有 DTO 只传 ref/hash；PydanticAI 模型/工具 Activity 的有界
messages/response 会进入 Temporal history，必须脱敏、限长、加密并设置 retention。完整产品、图片、
原始大文档和密钥不得进入 history；业务报表也不直接查询 Temporal。

| 单元 | 本地端口 | 数据 |
| --- | ---: | --- |
| Catalog API | 8000 | PostgreSQL `showra`、Redis DB 0 |
| Growth API | 8001 | PostgreSQL `showra_growth`、Redis DB 1 |
| Catalog Admin | 5173 | Catalog API |
| Growth Web | 5174 | Growth API |
| Showroom | 3000 | Catalog API |
| Temporal Server | Slice 1 固定 | Growth 执行历史；不是业务数据库 |
| Growth Agent Worker | 无监听端口 | Temporal task queue + Growth API/DB application services |

## Portfolio Autopilot 边界

Catalog 是产品事实真源，负责产品、证据、Claim、发布、产能、认证和 Showra 页面能力。Growth 负责：

```text
PortfolioReadModel
→ CompanyGrowthTeam
→ GrowthMandate
→ ProductMarketHypothesis
→ OpportunityBacklogItem
→ MarketExperiment
→ GrowthProgram
→ AutopilotCampaign
→ ProspectJourney
```

Growth 不反向修改 Catalog 事实。Catalog 更新通过版本化 API 与事件进入 Growth；运行中的假设、实验、项目、页面和消息保留原 ProductSnapshot 引用。

## Company Growth Team 运行时

每个激活的 `(CompanyGrowthTeam, ExecutionMode)` 对应一个稳定的
`CompanyGrowthSupervisorWorkflow` 执行链。Supervisor 只保存 generation、cursor、暂停/停止标记和
活动子流程 ID；一次扫描、事件处理或实验推进由有界 `CompanyGrowthTeamRunWorkflow` 完成。

```text
CompanyGrowthSupervisorWorkflow
  ├─ wait Signal / deterministic Timer
  ├─ start one bounded CompanyGrowthTeamRunWorkflow
  │    ├─ PydanticAI agent.run coordination in Workflow
  │    │    └─ TemporalDurability Activities → model / tools / MCP
  │    └─ Domain Activities → Django services → PostgreSQL / Provider
  ├─ persist compact result references
  └─ Continue-As-New when safe
```

团队通过 PostgreSQL 中的 `TeamWorkItem`、`AgentArtifact`、`TeamEvent` 和 `MemoryRecord` 协作。Agent
不直接变更业务状态或调用 LIVE Provider；Temporal Activity 必须通过确定性服务层和策略引擎。

发送以 PostgreSQL `DeliveryAttempt PREPARED→SUBMITTED` 锁/CAS 事务为线性化点，原子重验全部门槛、
预留预算/频率并生成 fencing token。pause/stop 或客户 AutomationStopLatch 先提交时阻断；已先
SUBMITTED 的动作视为在途并对账，不能承诺从 Provider 撤回。

Celery 只承担不属于团队长期流程的短后台任务。一个业务步骤只能有一个重试所有者；Temporal 管理的
Activity 不得再由 Celery 重试同一副作用。

## Catalog 同步

Growth 先读取轻量产品组合索引，只为候选产品加载完整快照和证据。

支持事件：

```text
PRODUCT_PUBLISHED
PRODUCT_UPDATED
PRODUCT_ARCHIVED
PRODUCT_CAPACITY_CHANGED
PRODUCT_CERTIFICATION_CHANGED
```

事件必须包含稳定 `event_id`、产品内递增 `sequence`、快照版本和 Contract 版本。Growth 使用幂等消费、乱序保护、缺口检测与定期全量对账维护只读 `PortfolioReadModel`。

## 允许共享

- `packages/contracts` 中的版本化 DTO、JSON Schema 和事件 Envelope；
- `packages/ui` 中不含业务状态的表现组件；
- 根级 Node 工具链、Makefile、CI 和 Docker 网络；
- 身份协议、组织标识和 request ID 格式；
- Product Fact、Portfolio、Showra Page 和签名事件 Contract。

## 统一身份边界

tanchi Better Auth 是 Showra 新账号的统一凭据真源，Growth Web 与 tanchi Web 直接使用其会话；Catalog
客户端仍通过 Catalog API 取得本域 JWT。Catalog API 只能通过带时间戳的 HMAC 内部 HTTP 接口向
tanchi 验证用户凭据，并在自身数据库保存外部身份、用户与组织成员关系投影，不得读取 tanchi 表、导入
tanchi 认证模块或复制密码。各域可以共享稳定用户/组织标识，但授权判断仍由目标域的确定性服务端代码执行。

所有前端注册入口跳转到 tanchi 注册页，入口身份使用固定 `return_to` 枚举；注册完成后的目的地由前端
白名单映射，禁止把查询参数当成任意重定向 URL。Web 返回固定 HTTPS 入口，Flutter 原生端返回
`showra://auth/registered`，然后由原入口使用同一凭据登录本域会话。

注册流程以营业执照 OCR 提取候选企业字段，由用户确认并完成手机号验证码，再生成
`*@outreach.yisuitec.com` 统一登录邮箱。营业执照原图不落库，OCR 提取、工商来源匹配、企业核验、
手机号核验、邮箱保留和发送授权必须分别记录；任何一层都不能替代下一层。新生成地址只处于
`RESERVED/PENDING`，不得注册为 Channel Provider、创建可发送 Journey 或绕过 Growth 的活动授权与
`AutopilotPolicyEngine`。注册系统只负责企业账号归属和未来发信身份预留，不承担外发许可判断。

## 禁止共享

- Django ORM 模型、Repository、数据库表和内部状态机；
- 未版本化的 Python 或 TypeScript 领域对象；
- Catalog AI 文案作为 Growth 事实证据；
- 通过共享数据库绕过 Product/Portfolio API；
- Growth 直接操作 Catalog 页面表；
- Catalog 操作 GrowthMandate、Experiment、Program 或 Journey；
- Provider SDK 类型泄漏到核心领域模型。

## Provider 边界

- `SearchProvider` 只返回带来源和数据使用基础的市场与企业研究结果。
- `ChannelProvider` 声明自动发送、送达、回复、退订、地区、频率和费用能力。
- `ShowraPageProvider` 通过版本化 API 创建、发布、验证、停用页面并发送签名行为事件。
- Provider 密钥由 Growth 部署环境管理，不进入共享 Contract、数据库明文或前端。
- 外部事件由 Growth 验签并幂等去重。回复、询价、索样、拒绝、退订和投诉先同步写
  AutomationStopLatch（后三类同时写 SuppressionEntry），完整旅程事件/Handoff 再由 Temporal Activity
  异步应用，避免回复与旧跟进竞态。

## 执行模式与物理隔离

```text
DRY_RUN namespace/task queue/workers → Simulation Provider registry → no LIVE credentials
SANDBOX namespace/task queue/workers → controlled integration registry
LIVE    namespace/task queue/workers → approved LIVE Provider registry
```

- `ExecutionMode` 在 Workflow execution chain、TeamRun、Campaign、Journey 和 DeliveryAttempt 创建后
  不可变。
- DRY_RUN Worker 不加载 LIVE Provider 凭据；registry 或 mode 不匹配时 fail closed。
- 所有模拟数据带 `simulation=true` 与 `scenario_id`，预览页不可公开，模拟发送只写内部幂等账本。
- `OFFLINE_REPLAY` 使用固定场景和 TestModel/FunctionModel，可在 `--network none` 容器中验收；
  `CONNECTED_AI` 只额外放行批准的 AI Gateway，客户侧 Provider 仍全部模拟。
- Slice 1 `RUNTIME_PROBE` 是 scenario 为空的控制平面 profile，只允许 TestModel 探针和空业务 Provider
  registry，不属于 DRY_RUN 业务场景验收。
- DRY_RUN 的实验转正只产生 DRY_RUN GrowthProgram。进入 LIVE 必须独立人工准入并创建新的 LIVE
  执行链，不能复制模拟互动作为真实市场证据。

## 本地联调与修改纪律

跨域接口变更先修改共享 Schema 和 Contract 测试，再分别修改生产者与消费者。第一个正式切片只
建设团队控制平面、GrowthMandate、结构化协作记录、Temporal binding 和无客户副作用的有界
DRY_RUN；Catalog、市场假设、模拟旅程与 LIVE Provider 按 `docs/growth/PROJECT_SPEC.md` 的新切片
顺序接入。运行时细节见 ADR-0004。
