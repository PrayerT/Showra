# Agent 主导的 LIVE 真实研究修复计划

日期：2026-08-10

状态：`IN PROGRESS / R4 FOUNDATION PARTIAL / E2E NOT ACCEPTED`

优先级：当前最高，先于真实页面、渠道和 Canary

范围：SINTERA 黄金产品起步，但实现不得绑定单组织、单产品、单行业或单 Provider

## 0. 目标与当前结论

本计划修复当前真实研究链中的 ownership 偏差，使正常产品路径真正成为：

```text
真实 Catalog 产品组合
→ PortfolioStrategist 提出产品—应用候选
→ MarketResearcher 提出行业、价值链和直接客户类型假设
→ GrowthLead 在 Mandate 内选择研究方向
→ AccountResearcher 自主生成多组查询并调用受控 Search Tool
→ SearchCandidateObservation（只能 UNVERIFIED）
→ 独立 SourceVerifier 重新搜索和 SourceFetch
→ 签名 receipt + SourceEvidenceSnapshot
→ 确定性企业主体、直接客户、make-or-buy、买家信号资格门
→ AccountResearcher / ExperimentManager 提出下一轮策略
→ 确定性服务校验预算、轮次、Provider 容量和禁止降门后应用
```

当前已经具备真实 Search Provider、exact-operation、配额、receipt、候选账本和部分 SourceFetch/
资格服务基础，但运行态仍由管理命令构造市场假设并直接执行搜索；正式 `AccountResearcher` 没有搜索
工具，`SourceVerifier` 未接入真实 Workflow，轮次结束也没有使用真实研究计数。因此此前 P2 只能解释
为基础组件与契约部分完成，不能解释为 Agent 团队已经自主发现并独立验证真实企业。

本计划完成前：

- 不得把管理命令搜索称为 Agent 自主获客；
- 不得把企业候选称为直接账户或真实买家；
- 不得进入真实页面发布、渠道准备、Canary 或发送；
- 客户侧外部副作用必须继续为 `0`。

### 0.1 2026-08-10 实施检查点

当前只完成 R4 所需的一组可复用基础切片，尚未达到本计划 Definition of Done：

- 已有独立 `SOURCE_VERIFIER` WorkItem、PydanticAI Agent、Temporal Workflow/Activity、V3 八谓词
  proposal/Artifact 契约和 Replay 测试；Agent 的输入开始使用 receipt-bound 官方摘录，不再把上游
  `evidence_status` 原样转写为结论。
- 已有通用官方公开 PDF V2 transport/provenance adapter、HMAC receipt、页码/offset span 与一次性加密
  locator 基础；真实只读 probe 已稳定复取美湖半年报和收购公告。
- 确定性资格门已要求 accepted SourceVerifier Artifact/Application lineage，重读 FetchAttempt、Snapshot、
  content hash、候选、企业、SearchRun、binding 和 Mandate；legacy buyer signal 不再自动推出官网归属、
  直接客户、一跳下游或 make-or-buy。
- 仍缺生产 Django port、SourceFetch admission/loader、官方登记与官网复取、DNS/peer 网络证明、隔离 PDF
  解析、AccountResearcher Tool、Agent-led TeamRun 主链、真实轮次决策和只读 UI。因此当前不得宣称
  SourceVerifier 已自主完成 LIVE 买家核验。公开企业 Network 可按准入范围只读运行；Canary 和发送仍未授权。

## 1. 团队岗位与最终责任

首个 Pilot 保留固定九角色，不动态增加 Agent。产品技术分析并入 `PortfolioStrategist`，采购信号验证
作为 `SourceVerifier` 的独立 WorkItem，Campaign 研究策略并入 `ExperimentManager`。

| 角色 | 本切片中的职责 | 不拥有的权力 |
| --- | --- | --- |
| `GrowthLead` | 拆分有界研究任务、选择下一项工作、综合继续/调整/停止建议 | 不直接搜索，不授予事实或发送许可 |
| `PortfolioStrategist` | 扫描全部允许产品，基于真实应用事实提出产品—应用候选 | 不修改 Catalog，不把推断升级为事实 |
| `MarketResearcher` | 研究价值链、下游行业、直接客户类型、同行/供应商排除条件 | 不提交候选企业，不授予直接客户资格 |
| `AccountResearcher` | 生成查询计划、调用 Search Tool、摄取候选、按结果提出换词/换来源 | 不把摘要升级为证据，不创建可发送 Journey |
| `SourceVerifier` | 独立复取官网、登记、产品、采购来源并提出 predicate proposal | 不复述发现 Agent 结论自证，不授予 `VERIFIED_*` |
| `ExperimentManager` | 根据真实轮次统计提出 `ITERATE/STOP/INCONCLUSIVE` | 不扩大 Mandate、预算、国家或 Provider 权限 |
| `RiskReviewer` | 审查研究计划中的 PII、来源、越权和证据风险 | 不覆盖确定性 `BLOCK/REVIEW` |
| `ContentSpecialist` | 本切片不运行；后续只消费 verifier-PASS 对象 | 不提前生成或发布页面/消息 |
| `EngagementAgent` | 本切片不运行；后续只处理真实事件 | 不在无授权时跟进或触达 |

确定性服务继续独占以下权力：

- Mandate、产品准备度、组织/模式隔离和状态转换；
- Provider registry/admission、凭据、网络边界、配额、成本和幂等；
- 查询计划的 Schema、PII、大小、地区、来源政策和预算校验；
- receipt 验签、候选规范化、去重、来源时效与冲突处理；
- 法定主体、官网归属、一跳下游、直接客户、make-or-buy 和买家信号最终状态；
- Journey 准入、页面、渠道、Claim、Campaign 授权和全部外部副作用许可。

## 2. 不可违反的产品与证据边界

1. 正常路径不接受用户提交企业、URL、搜索结果或证据正文。
2. Agent 可以生成查询和假设，但这些内容只能保存为 `AgentArtifact`，不能成为事实证据。
3. Search Provider 只执行已冻结查询，不决定市场、客户类型或查询语义。
4. Search metadata 只能形成 `UNVERIFIED` 候选和 opaque locator。
5. SourceVerifier 必须是不同 producer role、不同 WorkItem，并执行独立二次搜索/SourceFetch。
6. 只有签名且验证通过的 SourceFetch receipt 才能生成 `SourceEvidenceSnapshot`。
7. 查询区域是研究范围，不是企业所在地；所在地只能由登记或官方来源确定。
8. `VERIFIED_LEGAL_ENTITY`、`VERIFIED_DIRECT_ACCOUNT` 与 `ACTIVE_BUYER_SIGNAL` 必须分层。
9. 无证据、冲突或关键未知必须保持 `UNKNOWN/REVIEW/INCONCLUSIVE`，不能为达到数量目标放宽门槛。
10. 全部对象使用 `LIVE / simulation=false` 独立 lineage；旧 DRY_RUN/SANDBOX 结果不得迁入。
11. 旧 Study、Hypothesis、receipt 和候选保持不可变，不原地修正或伪造 Agent lineage。
12. 本切片不注册页面发布、Channel send、Canary 或客户侧写能力。

## 3. 版本化契约与领域接线

### 3.1 Agent Artifact 契约

优先复用 `TeamWorkItem`、`AgentArtifact` 和 `ArtifactApplication`，不建立平行万能研究表。新增版本化
Schema，名称在实现前通过 Contract 测试冻结：

#### `LiveHypothesisProposalV2`

至少包含：

- Portfolio/ProductSnapshot/Assessment ref 与 content hash；
- 产品应用事实 ref、真相等级和证据 ref；
- application、downstream industry、direct account type、region；
- value-chain position、value proposition 和 conversion action；
- supporting evidence、assumptions、unknowns、risks；
- 同行、上游、贸易商和错误产业链排除规则；
- model/prompt/toolset/policy/contract version。

Agent 只提出候选；确定性 application service 重新检查 readiness、Mandate、地区、直接客户类型、证据
引用和并发额度后，才创建新版本 `ProductMarketHypothesis`。评分由确定性服务计算，不能继续在 setup
中写死分数或置信度。

#### `AccountDiscoveryQueryPlanV2`

至少包含：

- hypothesis/product/application/Mandate ref 与 hash；
- 1～8 个有稳定 `variant_id` 的查询变体；
- 每个变体的查询意图、产品词、下游应用词、直接客户角色词和负向排除词；
- 允许地区、语言、来源类型、时间窗、page/cursor 策略；
- 每变体最大页数/调用数/成本和整轮总上限；
- 去重键、证据目标、预期未知和停止/换词条件；
- 明确 `customer_side_effects=false`；
- model/prompt/toolset/policy/contract version。

计划不得包含用户提供的企业/URL、个人联系方式、Provider 凭据、`VERIFIED_*` 状态或发送许可。

#### `AccountDiscoveryArtifactV2`

只保存：query plan/variant ref、SearchRun/SearchAttempt/receipt/candidate refs、计数、拒绝原因和下一步
建议；不复制原始搜索正文，不把候选表述为事实。

#### `RoundStrategyProposalV2`

由 `AccountResearcher + ExperimentManager` 基于真实聚合结果提出：

```text
ITERATE | STOP | INCONCLUSIVE
```

以及下一 QueryPlan ref/hash、理由码和未解决证据缺口。它只是建议；确定性服务校验后才创建
`LiveShadowStrategyDecision`。

现有 `SourceVerifierWorkItemInputV2` 与 `SourceVerificationArtifactV2` 优先复用；若无法表达主体、
直接关系和采购信号三个独立验证目的，则新增向后兼容版本，不修改旧 Schema。

### 3.2 研究 lineage

新 Agent-led Study/SearchRun 必须冻结：

```text
TeamRun
→ hypothesis proposal artifact + application
→ ProductMarketHypothesis
→ query plan artifact + application
→ LiveShadowStudy
→ SearchRun / Attempt / PageReceipt / Candidate
→ SourceVerifier WorkItem / Artifact
→ SourceFetchAttempt / SourceEvidenceSnapshot
→ LegalEntityIdentity / ShadowQualificationDecision
→ round strategy proposal artifact + application
→ LiveShadowStrategyDecision
```

`LiveShadowStudy`/`SearchRun` 需要可校验的 WorkItem、Artifact、plan ref/hash/version。新字段先 nullable 以
兼容历史；新 execution profile 下必须非空，由服务和 PostgreSQL trigger 双重失败关闭。旧记录标记或
投影为 `LEGACY_SERVER_BUILT/LEGACY_BLOCKED`，不能恢复为 Agent-led 证据。

## 4. 运行时与 Tool 边界

### 4.1 新 LIVE Research Workflow

新增稳定名称的有界 LIVE Research TeamRun/Workflow，不修改现有 V1 history 语义。建议顺序：

```text
ADMIT TEAM RUN
→ LOAD REFS
→ PortfolioStrategist
→ MarketResearcher
→ deterministic hypothesis apply
→ AccountResearcher builds QueryPlan
→ RiskReviewer reviews plan
→ deterministic plan admission
→ bounded parallel search variants
→ persist UNVERIFIED candidates
→ create independent SourceVerifier WorkItems
→ bounded SourceFetch and deterministic qualification
→ aggregate round metrics
→ AccountResearcher / ExperimentManager strategy proposal
→ deterministic strategy apply
→ persist result refs and finish
```

Workflow DTO 只携带小型 ref/hash/version。ORM、环境变量、网络、Provider 和 source fetch 全部在 Activity；
模型和 Provider SDK 不叠加业务重试。pause/stop、Mandate 变化、Provider admission 失效必须在下一次网络
reservation 前失败关闭。

### 4.2 AccountResearcher Search Tool

为 `AccountResearcher` 暴露唯一受控工具：

```text
search_accounts(plan_ref, variant_id, cursor_ref nullable)
```

工具 Activity 必须：

1. 读取并重算已接受 QueryPlan Artifact hash；
2. 校验当前 organization/team/binding/epoch/generation/Mandate；
3. 校验 variant、地区、来源、PII、预算、调用数、并发和 Provider admission；
4. 通过现有 exact-operation 账本 reserve → broker START → provider → signed receipt → commit；
5. 只返回 SearchRun/receipt/candidate ref 和安全聚合，不返回凭据或可写客户工具；
6. 重试复用账本，不重复网络调用；UNKNOWN/AMBIGUOUS 不盲重试。

Provider Adapter 只把已冻结 QueryVariant 逐字、安全地映射为 Provider 请求；删除“由 Provider 自己构造
生产厂家/制造商查询”的业务语义。旧 Provider Contract 保留给旧 history，新语义使用新版本。

### 4.3 SourceVerifier

每个候选由服务端自动创建不同 producer role 的 SourceVerifier WorkItem，只传 candidate ref、SearchRun
ref 和 opaque locator。SourceVerifier 应在限额内执行：

1. 法定主体和存续信息复取；
2. 官网归属与域名证据复取；
3. 产品/业务页面复取，判断是否为一跳下游和直接账户；
4. make-or-buy 证据与反证搜索；
5. 独立的 RFQ、招标、供应商招募或采购公告搜索；
6. 来源冲突、过期和耗尽处理。

SourceVerifier 只能提出 predicate proposal。确定性服务分别计算主体、官网、一跳下游、直接角色、
make-or-buy、买家信号和时效，不得因为存在任意 BuyerSignal 就把前置 predicate 一并设为 PASS。

### 4.4 轮次完成与迭代

拆分“搜索执行完成”和“研究轮次决策”：

- SearchAttempt/receipt/candidate 落账后，SearchRun 可以完成搜索执行；
- 只有本轮所有 verifier WorkItem 终态或达到 deadline，才能评估整轮；
- 从账本计算 raw、accepted、new、duplicate、evidence-gap、verified-direct、active-signal、cursor 和 cost；
- Agent 根据这些事实提出下一策略；
- 确定性服务检查轮次、schedule、预算、Provider 容量、Mandate 和禁止降门后应用；
- 有净新增或仍有可解释查询空间时允许真正 `ITERATE`；耗尽时正确 `STOP/INCONCLUSIVE`；
- 禁止继续使用全零固定统计和固定 `INCONCLUSIVE`。

## 5. 实施阶段

以下为有效开发工时，不包含 SourceFetch 数据许可、第三方 Provider 审核或外部网络等待。

| 阶段 | 预估 | 主要交付 | 完成标准 |
| --- | ---: | --- | --- |
| R0 事实基线与失败样例 | 2～3h | 修正文档状态；冻结旧 Study；记录 application fallback、同行命中、地域回填、全零 finalizer 回归 | 旧证据不可变；P2 不再被误报为 Agent-led 完成 |
| R1 契约与迁移 | 5～7h | 四类 Artifact Schema、lineage ref/hash、nullable 迁移、LEGACY 边界、RLS/trigger | Schema/PII/越权/append-only/迁移漂移测试通过 |
| R2 Agent-led Hypothesis | 4～6h | 真实应用事实解析、Portfolio/Market/GrowthLead 接线、确定性 apply | setup 不再选择产品市场；新 Hypothesis 有完整 Artifact lineage |
| R3 AccountResearcher Tool | 6～9h | QueryPlan、Temporal Tool Activity、多变体有界搜索、Provider V2 | 查询由 Agent 生成；真实 receipt/candidate 可追溯且仍为 UNVERIFIED |
| R4 SourceVerifier | 8～12h | verifier Agent/Workflow、独立 Search/SourceFetch、证据 sink、资格门接线 | 签名 fetch receipt 才能生成证据；主体/直接账户分层正确 |
| R5 Round Decision | 4～6h | 真实统计、策略 proposal、确定性 apply、第二轮调度 | 首轮可真实 ITERATE；无结果可正确停止；不再固定全零 |
| R6 Web 与运行态验收 | 5～8h | 只读 lineage/查询/候选/验证/理由展示；Replay/恢复/真实只读验收 | 甲方无需提供企业或 URL；三轮可追溯；外部副作用 0 |

串行总量约 `34～51h`；R3 的 Provider V2 与 R4 的 SourceFetch Adapter 可在 R1 Contract 冻结后部分并行，
预计有效关键路径约 `28～42h`。估算不作为降低验收门槛的理由。

## 6. 迁移、兼容与恢复策略

- 不删除、不改写现有 Hypothesis、Study、SearchRun、receipt、candidate 或 StrategyDecision。
- 新字段先 nullable；仅新 Agent-led profile 强制 ref/hash/version 非空。
- 旧 Workflow/Activity/Agent/DTO 稳定名称继续保留；新链使用新稳定名称和 replay-safe patch marker。
- 新模型输出、Tool 输入、Activity DTO 和 Provider Contract 分别版本化，禁止静默改变旧语义。
- TeamRun 固定 model、prompt、toolset、policy 和 contract version；重试不能换模型或查询计划。
- PostgreSQL 是计划应用、预算、receipt、资格和幂等真相；Temporal 是执行/Timer/恢复真相。
- Worker 强杀、Activity post-commit crash、Continue-As-New、重复 Signal 和重复 Provider receipt 均须回归。
- Agent 输出或 Provider 返回不满足 Schema 时有限失败，不允许管理命令回退接管业务决策。

## 7. 测试矩阵

### 7.1 Contract 与领域测试

- 黄金产品能够读取 `pump_application_candidate`，不得退化为“产品名 + 应用场景”。
- Agent 不能输出 Mandate 外地区、禁止行业、未 READY 产品或超预算 QueryPlan。
- QueryPlan 拒绝企业名单、URL、个人联系方式、凭据、`VERIFIED_*` 和发送动作。
- 同行供应商、上游原料商、贸易商和行业媒体不得通过直接账户门。
- query region 不得写入 `LegalEntityIdentity` 或候选所在地事实。
- Search snippet、搜索标题和 Agent proposal 均不能生成 verified evidence。
- SourceVerifier 与 AccountResearcher producer role 相同必须失败。
- receipt 未签名、签名错误、来源过期、来源冲突和 locator 不可复取必须失败关闭。
- 主体 PASS 不自动推出直接账户 PASS；直接账户 PASS 不自动推出买家信号 PASS。
- 去重必须覆盖别名、官方域名和登记标识；重复轮次不创建第二个 Journey。

### 7.2 Runtime 与故障测试

- Agent-led Workflow Replay 和旧 history Replay 均通过。
- pause/stop、Mandate 终态和 binding epoch/generation 变化可在网络 reservation 前阻断。
- 重复 WorkItem、Tool call、Activity 和 receipt 不重复调用或落账。
- Worker 在 Provider 返回前、receipt commit 后、qualification commit 后强杀均可恢复。
- SourceFetch 超时、歧义、耗尽和 Provider 限流有稳定错误分类与有界重试。
- 第一轮有净新增时能够创建真实第二轮计划；无净新增时能换策略或终止。
- DRY_RUN/SANDBOX/LIVE 数据和凭据保持隔离；LIVE Worker 无发送 capability。

### 7.3 Web 与权限测试

- UI 只读展示 Agent 选择的产品市场、QueryPlan、候选、两条来源链、未知和拒绝原因。
- UI 不提供提交企业、URL、证据正文、手工 VERIFIED 或逐企业普通批准入口。
- ORG_ADMIN/OPERATOR 只能执行已有权限内的 pause/stop/Handoff；不能修改冻结研究证据。
- 所有数值标明 `LIVE`、更新时间和数据来源；DRY_RUN/SANDBOX 不进入 LIVE 漏斗。

## 8. 真实只读验收

工程验收与市场结果必须分开：

### 8.1 工程机制完成

使用真实 Catalog、获准模型、真实 Search/SourceFetch Provider 和 `LIVE / simulation=false`，形成至少一条：

```text
Agent Hypothesis Artifact
→ Agent QueryPlan Artifact
→ signed Search receipt
→ UNVERIFIED candidate
→ independent SourceVerifier WorkItem
→ signed SourceFetch receipt
→ deterministic qualification
→ Agent round proposal
→ deterministic StrategyDecision
```

若公开证据不足，最终为 `REVIEW/INCONCLUSIVE/STOP` 仍可证明机制正确；不得为了验收强制产生买家。

### 8.2 市场质量验证

按规格运行 3 个独立轮次，冻结 query、Provider/version、cursor、来源、时间和 hash，并对至少 30 个候选
做离线盲审。目标保持：

- 负向 fixture 阻断率 100%；
- Top-K `VERIFIED_DIRECT_ACCOUNT` precision ≥ 90%；
- PASS 核心 predicate 可复取证据覆盖率 100%；
- alias/登记标识去重率 100%；
- 受限制个人数据摄取 0；
- 过期/冲突证据自动 PASS 0；
- 重复轮次新增 Journey 0；
- 客户侧外部副作用 0。

“5～10 家直接目标企业”是首个 Pilot 的业务目标，不是允许伪造或放宽 Gate 的工程完成条件。只有存在
有效 RFQ、招标、供应商准入需求或目标企业真实互动时，才可报告 `ACTIVE_BUYER_SIGNAL`。

## 9. 明确不做

- 不发布真实 Showra 页面，不发现或验证真实渠道；
- 不创建 Canary，不生成或提交 DeliveryAttempt，不发送邮件、消息或表单；
- 不让用户上传目标企业、URL、搜索摘要或证据正文；
- 不提供逐企业批准作为正常路径；
- 不扩大国家、渠道、预算、频率或 Provider 数据用途；
- 不提前做多 Provider 通用平台、V3 安全抽象、自学习评分或无限自治 Agent；
- 不动态创建角色，不增加自由群聊或不可审计共享记忆；
- 不把候选企业、官网存在、页面访问或普通回复称为真实买家；
- 不重写已验收 DRY_RUN 历史或把模拟数据迁入 LIVE。

## 10. Definition of Done

本计划只有同时满足以下条件才完成：

1. 用户不选择产品、企业，不提供 URL 或证据；Agent 团队自主产出市场假设和查询计划。
2. `setup_live_pilot` 退出业务决策主路径，仅承担 provision/诊断或被产品启动链替代。
3. AccountResearcher 通过受控 Tool 执行真实只读搜索，Provider 不再决定业务查询语义。
4. 每个候选均为 `UNVERIFIED`，且自动进入独立 SourceVerifier 或明确耗尽状态。
5. SourceVerifier 真实接入 Agent/Workflow/SourceFetch，不能自证或授予 `VERIFIED_*`。
6. 确定性服务按签名来源分别计算主体、直接账户、make-or-buy 和买家信号。
7. 轮次统计来自账本；Agent 提议下一步，确定性服务应用，能够真实进入第二轮或正确终止。
8. 新旧迁移、RLS/trigger、Replay、恢复、幂等、模式隔离和 Web 权限测试通过。
9. 至少完成一条真实、可复取、零发送的完整 Agent-led lineage。
10. 运行期 LIVE Journey、DeliveryAttempt、EngagementEvent 仍为 0，客户侧外部副作用为 0。
