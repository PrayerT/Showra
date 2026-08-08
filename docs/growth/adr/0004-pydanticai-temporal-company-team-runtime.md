# ADR-0004：使用 PydanticAI 与 Temporal 实现公司级 Growth Team 运行时

- 状态：已接受用于分阶段 Growth 集成；不代表 LIVE 已获准
- 日期：2026-08-06
- 影响：落实 ADR-0003 的长期公司团队与生产等价 Dry-run

本 ADR 继承 ADR-0001 的独立部署/跨库边界和 ADR-0003 的产品与安全决策；它取代 ADR-0002 中
Celery-only 的长期编排技术形态，但不削弱任何确定性控制要求。

## 背景

Showra Growth 的业务单元是每家供应商企业一个持续经营的 `CompanyGrowthTeam`。团队需要跨天、
跨周响应 Catalog 变化、定时扫描、实验截止、页面行为、回复和人工命令，同时满足暂停、恢复、取消、
幂等、审计与故障恢复。Agent 推理本身不适合作为状态机、权限系统或外部副作用的最终控制者，普通
Celery 任务也不应承担无限循环和跨版本长期流程历史。

本地沙箱已经验证 PydanticAI 的结构化 `agent.run()` 可在 Temporal Workflow 中协调，并由
`TemporalDurability` 将模型/工具 I/O 路由到 Activity；长期但轻量的 Supervisor Workflow 可调度有界
子 Workflow。独立 Worker 进程被强制终止后，新 Worker 可以恢复执行，且通过持久化幂等记录避免
重复模拟发送。

## 决策

### 1. 正式运行时组合

```text
Django API + PostgreSQL
  业务事实、授权、工作项、产物、事件、记忆、审计和幂等账本

Temporal
  长期调度、事件等待、定时器、重试、取消、恢复和执行历史

PydanticAI
  有界 Agent 调用、类型化输入输出、模型与工具适配

Celery
  不属于团队长期流程的短后台任务和兼容性任务
```

PydanticAI 和 Temporal 都位于可替换适配层之后。领域模型不得依赖其 SDK 类型。

首个已验证依赖基线为 PydanticAI `2.24.x` 与 Temporal Python SDK `1.31.x`，正式实现以 lockfile
为准。PydanticAI 通过 `TemporalDurability`、`PydanticAIPlugin` 和 `PydanticAIWorkflow` 运行有界
Agent：`agent.run()` 的协调逻辑在 Workflow 内，模型请求、工具调用和 MCP 通信由插件路由到
Activity。Agent、Toolset、Workflow、Activity 和跨边界 Contract 使用稳定名称与显式版本；改名
不能被当作普通重构。

Growth Agent Worker 是独立于 Django API 和 Celery Worker 的进程/部署单元。Temporal Server 使用
独立 namespace、持久存储和凭据，业务代码不得直查 Temporal persistence database。

### 2. 每个公司团队使用轻量 Supervisor 和有界 TeamRun

每个激活的 `(CompanyGrowthTeam, ExecutionMode)` 绑定一个稳定的
`CompanyGrowthSupervisorWorkflow` 执行链。Supervisor 只保存紧凑的执行状态：

首个 Demo 每个团队跨所有模式最多一个非终态 binding；未来允许并行 DRY_RUN/LIVE 前必须重新评审
配额、公平调度、UI 和数据隔离。

```text
team_id
runtime_binding_id
execution_mode
generation
event/work cursors
active_child_workflow_id
pause/stop flags
small counters and deadlines
```

上述限制只描述 Supervisor 自有 state/payload；它不得主动把完整产品组合、图片、文档、客户资料、
Agent 对话、密钥或大段研究结果放入自己的 history。PydanticAI child 内部模型/工具 Activity 的有界
messages 与响应仍会进入该 child history，并按第 3/8 节治理。一次经营扫描、事件处理或实验推进由
有界 `CompanyGrowthTeamRunWorkflow` 子流程完成；
子流程结束后 Supervisor 再决定休眠、调度下一批或 `Continue-As-New`。

Supervisor 不运行模型。每个 TeamRun 必须固定最大 work items、Agent turns、tool calls、并发 Agent、
token/成本、deadline 和有限重试。Workflow 内禁止 ORM、网络、文件、系统时间、环境变量分支和其他
非确定性 I/O；全部通过 Activity 完成。

稳定 Workflow ID 不包含应用版本号，也不由客户端临时拼装。一个 activation epoch 可使用
`growth-supervisor:{organization_id}:{team_epoch}`；API 从 PostgreSQL 的 `TeamRuntimeBinding` 读取
目标绑定。`Continue-As-New` 保持同一 Workflow ID、产生新的 Run ID；STOP 后 ID 永不复用，重新
激活递增 epoch 并创建新 binding。

### 3. PostgreSQL 是业务真相，Temporal 是执行真相

PostgreSQL 持久化：

- `CompanyGrowthTeam`、`GrowthMandate` 和业务状态；
- `TeamRun`、`TeamWorkItem`、`AgentArtifact`、`TeamEvent` 和 `MemoryRecord`；
- 假设、实验、项目、Campaign、Journey 与 Handoff；
- 预算、频率、抑制、策略决定、审计与外部副作用幂等账本。

Temporal 持久化执行命令、Signal/Update、定时器、Activity/Child Workflow 状态和恢复历史。应用自有
Workflow/Activity DTO 只传稳定 ID、ref/hash 与 `schema_version`；但 PydanticAI TemporalDurability 的
模型/工具 Activity 会把有界 Prompt/messages、工具结果和模型响应写入 history。它们必须受内容与
token 上限、脱敏、payload codec/加密、retention 和 Schema 兼容约束，不能包含密钥、原始大文档或
不必要的企业/个人原文。Temporal history 不是业务报表数据库，PostgreSQL 也不伪造 Temporal 的进行
中执行状态；对账器负责发现和修复两侧漂移。

控制命令由 Django application service 在 PostgreSQL 同一事务写期望领域状态、command/outbox 和
审计。普通 Catalog/Page 和非停止类 Channel Webhook 只验签并写唯一 inbox，由 Temporal Activity
作为唯一领域应用者；回复、询价、索样、拒绝、退订和投诉由 Webhook application service 使用发送
相同的 Journey/account fence，原子写 AutomationStopLatch 与 inbox，拒绝/退订/投诉同时写
SuppressionEntry。Activity 只做 Engagement/Handoff/停止/通知等后续动作，不重复写 latch/抑制。
Celery 只投递 inbox/outbox，不应用领域事件。PG 与 Temporal 不做
伪分布式事务；reconciliation 比对 workflow/binding、generation、last event 和 domain revision。
冲突时 PostgreSQL 决定业务许可，Temporal 停止、重读或转人工，绝不反向覆盖 PostgreSQL。

### 4. Agent 协作是显式协议，不是自由递归委派

固定角色通过 `TeamWorkItem` 接收任务，通过不可变 `AgentArtifact` 提交结构化结果，通过
`TeamEvent` 触发后续工作。PydanticAI message history 只允许用于单次有界调用或明确的续跑上下文；
跨任务共享信息必须转换为带来源、版本、适用范围和失效规则的 `MemoryRecord`。不保存或要求模型
暴露隐藏思维过程，只保存可审计的结论、证据、理由码和摘要。

Agent 不得递归创建任意 Agent、直接切换执行模式、写业务状态机或调用未授权 Provider。角色间
handoff 由 Workflow 和确定性服务根据机器可读结果显式安排。

### 5. 外部副作用只有一个确定性所有者

权限、组织隔离、Mandate、状态机、硬门槛、预算、频率、抑制、内容审计、最终发送许可和模式隔离
由 Django 服务层执行。`DeliveryAttempt(PREPARED)` 是持久 intent；发送线性化点是在同一 PostgreSQL
锁/CAS 事务内重验 team/binding generation/domain revision、Journey stop latch、全部发送 Gate，原子
预留预算/频率并转为 SUBMITTED。之后的 Provider 调用携带 fencing token 与幂等键，不放在数据库
事务内。pause/stop/latch 先提交则在各自作用范围内阻断 claim；claim 先提交则为不可承诺撤回的在途
动作。pause 使用 `DRAINING→PAUSED` 等待在途 Attempt，stop/Mandate 终态使用
`STOPPING→STOPPED`，单 Journey/account 的 AutomationStopLatch 不改变公司 binding 状态，只阻断
该 Journey 后续动作并局部对账。所有可重试外部动作按 at-least-once 执行设计。

同一业务步骤只能有一个重试所有者：由 Temporal 管理的流程不得再由 Celery 对同一动作重试；
Celery 只处理与团队 Workflow 无重叠的短任务，或通过一次性命令把工作交给 Temporal。

Celery 可承担 outbox/inbox→Temporal 幂等投递、全量对账、数据清理/回填和失活 Supervisor 扫描；
不得应用领域事件、运行 Agent、业务 Timer、TeamRun、发送或 Activity 重试。模型客户端和 Provider
SDK 的隐式重试必须关闭或纳入明确预算，避免与 Temporal 重试相乘。Celery task ID 不能作为业务
幂等键。

### 6. DRY_RUN 与 LIVE 物理隔离

`ExecutionMode` 在一个 Workflow execution chain、TeamRun、Campaign、Journey 和 DeliveryAttempt
创建后不可变。`DRY_RUN`、`SANDBOX` 与 `LIVE` 使用独立的 Temporal namespace/task queue、Worker
部署和 Provider registry；DRY_RUN Worker 不装载 LIVE Provider 凭据，模式或 Provider 不匹配时
fail closed。

DRY_RUN 有一个控制平面探针剖面和两个业务验证剖面：

- `RUNTIME_PROBE`：仅 Slice 1 使用，scenario 为空，只运行 allowlisted TestModel RuntimeProbe，不注册
  Portfolio/Search/Page/Channel/Event Provider，不创建市场/Journey 对象，也不计入 DRY_RUN 业务验收；
- `OFFLINE_REPLAY`：使用 TestModel/FunctionModel 和固定场景，可在 `--network none` 容器中证明
  没有网络路径；
- `CONNECTED_AI`：只允许访问批准的 AI Gateway，用真实模型评估 Agent 质量，但仍只注册模拟
  Search、Page、Channel 和 Event Provider，客户侧外部副作用必须为零。

三种剖面都属于 `DRY_RUN`，不能自动切换到 LIVE。业务验证 profile 的 UI、审计和数据必须始终显示执行模式与
`scenario_id`，即使 Agent 在场景内部把模拟输入当作真实业务事实处理。

SimulationClock 只提供冻结场景时点和 duration 映射，不拥有 Timer 或调度队列；实际等待、取消和
恢复始终由 Temporal Timer 完成，OFFLINE_REPLAY 可以使用 Temporal 测试环境的 time skipping。

### 7. 长期运行、暂停、停止与升级

- Supervisor 没有新事件时等待 Signal 或确定性 Timer，不轮询调用模型。
- `pause` 停止创建新 TeamRun，并允许当前有界子流程安全收尾；紧急停止可取消当前子流程。
- `stop` 阻止新工作、取消活动子流程、写最终状态并关闭执行链。
- 只有在没有活跃子流程、消息 handler 已完成且状态已安全落库时才 `Continue-As-New`。
- Continue-As-New 由 history 大小/事件数阈值和测试钩子触发，不能依赖墙钟猜测。
- Workflow/Activity 变更必须通过 Temporal Replay 测试；上线使用 Worker Versioning 或兼容补丁，
  不以修改 Workflow ID 规避兼容性。
- Temporal 的“在 Continue-As-New 边界自动升级 pinned Workflow”目前仍是 Public Preview，首期不得
  把它作为唯一升级机制；在稳定前保留兼容 patch/旧 Worker 与可排空路径。
- 首期有界 TeamRun 使用 `PINNED`；长期 Supervisor 使用 `AUTO_UPGRADE + workflow.patched()`。
- 长耗时 Activity 使用 heartbeat 与明确的 Start-to-Close/Schedule-to-Close timeout；重试策略有限且
  区分可重试、不可重试错误。
- PydanticAI 生成的模型/工具 Activity 也必须显式设置有限 maximum attempts、timeout，并受 TeamRun
  deadline/token/cost cap 约束，不能依赖无限默认重试。
- Signal 只携带 event/command ID 与 payload ref；需要校验并返回结果的控制命令使用 Update，Query
  只读且不作为产品 UI 的业务真相。
- dispatcher 只用 `(namespace, workflow_id)` 获取 handle，不附 Run ID；最新 Run ID 只用于观察、
  审计和对账，以便命令跨 Continue-As-New 自动跟随 execution chain。
- 暂停/撤销命令即使尚未送达 Workflow，外部副作用 Activity 也必须通过上述 claim 事务重验
  team/binding、Journey/latch、Mandate、页面/消息/Claim、Channel/Provider、Admission、预算、频率、
  抑制和策略并失败关闭。

### 8. 控制 API 和可观测性

API 对 start/pause/resume/stop 使用幂等命令 ID，先记录审计和期望状态，再向绑定的 Supervisor
发送 Update/Signal。查询以 PostgreSQL 业务投影为主，并展示 Temporal binding、generation、最后
进展时间、活动子流程、积压工作、重试和降级状态。不得把 Temporal Web UI 当作产品控制台。

Temporal history 有 retention 且不适合作为逐字段删除的业务存储。应用自有 payload 只放
ID/ref/hash；PydanticAI 内部 payload 设置明显低于 Temporal 2 MB hard limit 的 Showra soft cap，超限
内容必须先在外部存储并生成有界摘要。LIVE 前必须完成 payload codec、传输/静态加密、namespace
retention、备份和删除 runbook。若要求 history 完全不含原文，需要另行设计外部 payload store，
不能把普通加密 codec 当作删除机制。

## 沙箱证据

`experiments/growth_agent_sandbox` 已证明：

- PydanticAI 2.24.0 与 Temporal Python SDK 1.31.0 可完成四角色结构化协作；
- Supervisor、多个有界子流程、Signal、取消和 Continue-As-New 可以组合运行；
- 独立 Worker 进程被强制终止后，新 PID Worker 能恢复，离线期间 Signal 不丢失；
- SQLite 幂等账本保证 Activity 重试后只有一条模拟发送记录；
- 断网、只读、drop-capabilities 容器内可完成三轮模拟，客户侧外部副作用为零。

这些证据只证明本地固定 fixture、TestModel 和本地 Temporal 环境的框架可行性。尚未证明真实模型
质量、正式 PostgreSQL 竞争行为、生产 Temporal Server 重启、跨版本 Replay、长期负载、公平调度、
成本上限和真实 Provider 合规。

## 后果与退出策略

该组合增加 Temporal 基础设施、Worker 版本管理、双侧对账和运行可观测性的成本，但比无限 Celery
循环更明确地提供长期等待、恢复、取消和历史。领域事实保留在 PostgreSQL、Agent 与 Workflow 都通过
适配器和版本化 DTO 接入，因此未来替换 PydanticAI 或 Temporal 时不需要迁移 Catalog/Growth 核心
业务数据，也不允许框架对象泄漏进公共 API。

替换 PydanticAI 时保留 AgentRunner/Artifact Contract；替换 Temporal 时先暂停新工作、排空/取消
child、STOP Supervisor、落最终 checkpoint，再由新编排器从 PostgreSQL domain revision、待办、
deadline 和 intent/receipt 接管。Temporal execution history 不要求逐事件迁移。Temporal 故障期间
继续接收 PostgreSQL inbox，但停止新外发，禁止临时让 Celery 绕过接管。

第一个正式实现切片只建设团队控制平面和一个无客户副作用的有界 DRY_RUN，不实现市场假设、实验、
Journey 或 LIVE Provider。

## 参考

- [PydanticAI：Temporal durable execution](https://pydantic.dev/docs/ai/capabilities/durable_execution/temporal/)
- [Temporal：Python Continue-As-New](https://docs.temporal.io/develop/python/workflows/continue-as-new)
- [Temporal：Workflow versioning](https://docs.temporal.io/develop/python/workflows/versioning)
- [Temporal：Worker Versioning](https://docs.temporal.io/production-deployment/worker-deployments/worker-versioning)
