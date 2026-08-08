# ADR-0003：每企业一个持续运行的 AI 营销团队与生产等价 Dry-run

- 状态：已接受并已整合到 PROJECT_SPEC v0.4
- 日期：2026-08-06
- 影响：补充 ADR-0002，并取代其中“仅使用角色 Prompt、不建设长期 Agent”的技术形态限制

## 背景

这里的“产品”指 Showra Growth 营销产品，不是 Catalog 中的单个图册商品。
Catalog 产品组合是营销团队使用的可信输入；Showra Growth 的产品单元是服务一家供应商企业、
持续寻找和经营增长机会的 AI 营销团队。

当前需要先验证营销产品的 Dry-run。粉末冶金测试企业、50 个商品、市场、目标企业、渠道和行为
都可以在模拟世界中按真实业务对待，不要求它们先满足真实外部宣传条件。Dry-run 的目标是验证
团队协作、机会发现、实验、项目、客户旅程和学习循环，而不是向真实客户发送消息；客户侧外部
副作用必须为零。批准的 AI Gateway 网络调用不等于客户触达，并受 ADR-0004 的部署剖面约束。

## 决策

### 1. 每家供应商企业拥有一个长期 `CompanyGrowthTeam`

`CompanyGrowthTeam` 是公司级持续运行单元，按 `organization_id` 严格隔离。它不是每个目标客户
一个 Agent，也不要求每个租户独占进程或容器。团队状态、任务、上下文和记忆持久化；运行时由
事件和调度器按需唤醒。

核心关系调整为：

```text
Organization
→ CompanyGrowthTeam
→ GrowthMandate
→ ProductPromotionAssessment
→ ProductMarketHypothesis
→ OpportunityBacklogItem
→ MarketExperiment
→ GraduationDecision
→ GrowthProgram
→ AutopilotCampaign
→ ProspectJourney
```

ADR-0002 的 Portfolio、Mandate、Experiment、Program、Campaign 和 Journey 仍然保留，但都位于
公司营销团队的长期经营循环之下。Campaign 仍只是执行批次，不是产品根对象。

### 2. 使用真正的多 Agent 团队

最小角色包括：

```text
GrowthLead
PortfolioStrategist
MarketResearcher
AccountResearcher
ContentSpecialist
ExperimentManager
EngagementAgent
RiskReviewer
```

角色可以拥有独立任务上下文、工具权限和持久工作记忆。团队通过结构化 `WorkItem`、`AgentArtifact`、
`TeamEvent` 和机器可读决策协作，不依赖无法审计的自由文本记忆。

团队共享 `CompanyWorkspace`：

```text
公司事实与经营边界
产品组合和不可变快照
机会池与研究成果
实验、项目和客户旅程历史
已联系企业与抑制记录
团队决策、反馈和学习记忆
```

每条记忆和结论必须保存来源、生成角色、版本、时间和适用范围；模拟结论不得反向成为 Catalog
事实或真实外发 Claim。

### 3. “持续运行”采用持久状态和事件唤醒

团队不以无限循环或常驻模型调用实现。以下事件可以唤醒团队：

- 周期性经营扫描；
- Catalog 产品发布、更新、归档、产能或认证变化；
- 新市场信号和 Provider 结果；
- 页面、渠道、回复、询价或退订事件；
- Agent 工作项完成、失败或超时；
- 实验停止条件、项目复核时间或预算周期变化。

调度器负责恢复上下文并继续任务，因此团队可以跨天、跨周持续工作，同时保持成本、并发、暂停
和取消可控。

### 4. 增加生产等价执行模式

```text
ExecutionMode = DRY_RUN | SANDBOX | LIVE
```

`DRY_RUN` 必须尽可能走与生产相同的领域模型、状态机、策略、预算、频率、幂等、审计和 Agent
协作链路，只在系统边界替换副作用：

- `SimulationSearchProvider` 返回结构真实、带证据的模拟市场和企业；
- `SimulationShowraPageProvider` 生成不可公开的客户专属预览页；
- `SimulationChannelProvider` 生成准备、发送、送达、失败和回复记录，但不连接外部渠道；
- `SimulationEventProvider` 产生打开、浏览、询价、退订等可复现事件；
- `SimulationClock` 只冻结场景时间并计算缩放后的 duration；实际等待、取消和恢复仍由 Temporal
  Timer 执行，它不 sleep、不调度或唤醒任务；
- 所有模拟对象和事件在持久层标记 `simulation=true` 和 `scenario_id`。

Production-equivalent 由统一 Provider Contract/Conformance Suite 形成可验收要求：除 Provider
binding、Scenario、duration mapper 和显式 mode guard 外，Simulation 不得使用专用快捷业务路径。

Agent 在场景内部可以把获准的模拟企业、产品事实和事件作为可信业务现实进行决策；控制平面必须
始终知道它们属于模拟环境，并保证任何外部副作用为零。

### 5. 保留确定性控制平面

多 Agent 不取代确定性安全边界。以下能力仍由服务端确定性代码负责：

- 身份、组织隔离和工具授权；
- GrowthMandate、预算、频率和并发限制；
- 状态机、幂等、超时、有限重试和审计；
- Claim、抑制、退订、重复发送和最终外发许可；
- DRY_RUN/SANDBOX/LIVE 隔离和 Provider 选择；
- 暂停、取消、人工接管和紧急停止。

Agent 可以提出研究结论、计划和决策建议，但不能自行切换到 `LIVE`、突破 Mandate、扩大总预算、
绕过策略引擎或直接调用未授权外部 Provider。

## Dry-run 首个场景

首个场景使用 SINTERA 粉末冶金测试企业和现有 50 个商品。场景允许通过 Growth 侧的
`SimulationScenario`/事实覆盖层补齐 MOQ、产能、地区、认证边界和批准 Claim；这些模拟事实只在
场景内有效，不写回 Catalog。

Dry-run 需要验证：

1. 公司团队可持续扫描整个产品组合；
2. 多个 Agent 能生成、研究、批评和排序机会；
3. 团队在机会池中选择工作，而不是依赖用户逐次选择产品；
4. 实验能够继续、迭代、停止或转正为 GrowthProgram；
5. 虚拟客户旅程可完成页面、发送、行为、跟进和 Handoff；
6. 虚拟时间推进后团队能够恢复上下文继续工作；
7. 重放相同事件不会重复产生发送或决策副作用；
8. 整个场景不会发生真实客户网络触达；OFFLINE_REPLAY 进一步证明完全无网络路径。

## 结果与后续

该方向使 Showra Growth 从“一次性确定性工作流调用多个角色 Prompt”升级为“每企业一个持久、
可协作、可恢复的 AI 营销团队”。代价是必须新增团队运行时、任务与产物协议、记忆治理、调度、
公平性、成本控制、模拟基础设施和更强可观测性。

该方向已经完整整合到 `PROJECT_SPEC.md` v0.4。正式运行时选择、Supervisor/TeamRun 拓扑、
PostgreSQL/Temporal 边界、Celery 职责与 DRY_RUN 物理隔离见
`docs/growth/adr/0004-pydanticai-temporal-company-team-runtime.md`。

本 ADR 不代表允许直接进入 LIVE。实现必须按 v0.4 垂直切片推进，先完成公司团队控制平面和
production-equivalent DRY_RUN，再通过独立的 LIVE 准入。
