# Showra Growth：产品组合自主增长系统

> Codex 工程规格 / Product & Engineering Specification
> 文档版本：v0.3
> 日期：2026-08-05
> 状态：Portfolio Autopilot 规格已正式更新，尚未开始业务实现
> 目标读者：Codex、产品负责人、后端工程师、前端工程师、AI 工程师、测试与合规人员

---

## 0. Codex 执行摘要

Showra Growth 是基于可信产品事实的 AI 自主增长系统。它持续读取供应商获准推广的产品组合，自主发现产品—市场机会，运行受预算、合规和风险策略约束的小规模获客实验，将被验证的实验转为持续增长项目，并只把高价值机会与异常交给人。

产品终点不是候选企业名单，也不是一次 Campaign，而是：

```text
用户授权经营边界
+ AI 持续扫描产品组合
+ AI 选择并解释产品—市场假设
+ 系统完成小规模真实获客实验
+ 有效实验转正为持续 GrowthProgram
+ 企业旅程可发送、追踪、跟进和接管
```

核心业务链路：

```text
PORTFOLIO  读取可推广产品组合
    ↓
MANDATE    用户一次授权经营边界
    ↓
STRATEGY   AI 生成产品—市场假设
    ↓
EXPERIMENT 运行小规模真实实验
    ↓
GRADUATE   继续、迭代、停止或转正
    ↓
PROGRAM    持续运行已验证增长项目
    ↓
JOURNEY    发现、页面、发送、观察、跟进与接管
    ↓
LEARN      根据真实业务结果校准资源
```

Codex 必须遵守以下原则：

1. 当前正式修改规格，不开始业务编码。
2. 系统根授权是 `GrowthMandate`，不是逐产品、逐 Campaign 授权。
3. AI 在 Mandate 范围内自主选择产品、应用、客户类型、地区、渠道、价值主张和转化动作。
4. Demo 只允许一个实验同时运行；AI 不能自动增加总预算、进入新国家或突破风险边界。
5. 实验不是终点；有效实验必须可以转正为受控的 `GrowthProgram`。
6. 评分不能直接决定推广或发送；产品市场、账户匹配和发送许可分层判断。
7. 对外产品事实只来自批准 Claim；AI 生成内容不能反向成为事实证据。
8. 只使用公开企业渠道或授权商业数据，不抓取受限制个人信息，不绕过验证码、登录或访问控制。
9. 报价、认证、交期、复杂技术适配、合同与 NDA 转人工。
10. 权限、状态机、预算、频率、抑制、幂等、审计和最终发送许可由确定性服务端代码执行。
11. Demo 使用确定性 Orchestrator、多个角色 Prompt、Celery 任务和结构化输入输出，不建设自由自治多 Agent 平台。
12. 成功以有效客户互动和可转正增长项目衡量，不以候选名单、页面访问率或综合分数单独衡量。

---

## 1. 产品定义

### 1.1 产品定位

> Showra Growth 是一个基于可信产品事实的 AI 自主增长系统。它持续读取供应商产品组合，自主发现产品—市场机会，运行受预算和策略约束的精准获客实验，并将高价值机会交给人。

用户认知可以使用“AI 营销团队”，技术实现仍是确定性编排器与专业 Agent 角色。

系统持续回答：

1. 哪些产品已具备推广准备度？
2. 哪个产品可能适合哪个具体应用、行业、客户类型与地区？
3. 当前最值得用小预算验证的是哪个产品—市场假设？
4. 哪些企业是直接客户，而不是错误产业链层级？
5. 哪个公开或授权企业渠道可以安全触达？
6. 哪些事实可以组成客户专属 Showra 页面和消息？
7. 实验应继续、迭代、停止还是转为正式增长项目？
8. 哪些客户行为和回复需要停止自动化并转人工？

### 1.2 与 Showra Catalog 的边界

Catalog 是产品事实和页面能力的事实源；Growth 是产品组合策略、实验、持续增长项目和客户旅程的编排边界。

```text
Showra Catalog
  产品、证据、Claim、发布状态、产能和认证
               ↓ 版本化 API + 事件
Showra Growth PortfolioReadModel
  轻量产品索引 → 按需加载完整快照
               ↓
Portfolio Strategist → Experiment → GrowthProgram → ProspectJourney
```

约束：

- Catalog 与 Growth 独立部署、独立数据库和独立迁移。
- Growth 不导入 Catalog ORM，不直接读取或修改 Catalog 数据表。
- Growth 通过版本化 HTTP API、共享 Contract 和事件消费产品组合。
- Growth 保存只读 `PortfolioReadModel`；Catalog 始终是产品事实真源。
- 产品事件必须幂等、可排序并支持重放。
- 实验或项目运行时固定使用的产品快照不能被 Catalog 更新静默替换。

### 1.3 核心价值

- 工厂授权经营边界，而不是每天选择产品和客户；
- AI 扫描全部可推广产品，不依赖用户预先知道哪个产品值得推；
- 使用小规模真实实验验证产品—市场组合；
- 将验证有效的组合转为持续、受控的 GrowthProgram；
- 普通账户无需逐个审批，异常和热机会才交给人；
- 所有结论、页面、消息、发送和转正决策可追溯；
- 根据有效互动、询价、索样和后续业务结果校准资源，而不是根据打开率盲目放量。

### 1.4 Demo 非目标

- 多实验并行和复杂组合预算优化；
- 自动增加总预算或跨市场自由调配资金；
- 自学习评分模型和采购概率模型；
- 自由开会、动态创建或长期常驻的多 Agent 系统；
- 每个客户一个常驻 Agent；
- 大规模发送、多渠道轰炸或自动双向销售对话；
- 自动报价、认证、交期、最终技术适配或供应商准入；
- 完整 CRM、复杂销售团队权限、行业模型编辑器或大型知识图谱；
- 多语言、多产品组合报价和图形化市场建模；
- 个人联系方式抓取或受限平台自动化。

---

## 2. 用户入口与 GrowthMandate

### 2.1 用户不创建单产品 Campaign

主入口不要求用户选择产品、市场、Provider 或企业。用户首次创建并激活一个 `GrowthMandate`，之后 AI 在授权范围内自主生成和运行小规模市场实验。

### 2.2 GrowthMandate 字段

```text
id
organization_id
portfolio_scope
allowed_product_ids nullable
excluded_product_ids
allowed_regions
blocked_regions
blocked_industries
allowed_account_types
allowed_channels
daily_delivery_limit
total_budget
budget_period
max_followups
allowed_claim_policy
handoff_rules
allow_auto_create_experiment
allow_auto_promote
max_active_experiments
max_active_programs
experiment_budget_cap
program_budget_cap
effective_from
expires_at
status
version
activated_by
activated_at
created_at
updated_at
```

### 2.3 Mandate 配置责任

工厂通常不知道如何选择市场、客户类型、Provider、评分权重或跟进策略。系统采用以下责任分层：

| 责任方 | 负责 | 不负责 |
| --- | --- | --- |
| Showra 平台 | Provider 白名单、安全默认、最大频率、内容规则、地区与数据许可 | 不替工厂确认真实产品、产能和交付能力 |
| AI Portfolio Strategist | 扫描产品、生成市场假设、排序实验、解释理由、在 Mandate 内分配已有额度 | 不扩大 Mandate、不管理密钥、不直接发送 |
| 工厂 `ORG_ADMIN` | 确认可推广产品范围、允许地区、预算、渠道、真实商业限制与转人工规则，并激活 Mandate | 不逐产品创建活动、不选底层 Provider、不逐企业审批 |
| 确定性引擎 | 校验权限、门槛、预算、频率、抑制、状态和最终发送许可 | 不生成市场创意、不修改事实 |

### 2.4 人只参与三类工作

1. 首次确认长期经营边界和系统无法可靠推断的真实商业事实。
2. 在进入新国家、高风险行业、新渠道或增加总预算时重新授权。
3. 接管明确回复、询价、索样、报价、技术问题、数据冲突和合规异常。

普通产品、普通实验和普通企业不要求逐个授权。

### 2.5 Mandate 安全语义

- Mandate 必须版本化、可暂停、可撤销、可过期。
- 修改已激活 Mandate 创建新版本；历史实验仍引用旧快照。
- `allow_auto_create_experiment` 不等于允许无限实验；Demo 同时最多一个。
- `allow_auto_promote` 只允许在既有地区、渠道、预算和风险范围内转入 `RAMPING`。
- 自动转正不得增加总预算、每日限额或进入新国家。
- 暂停或撤销 Mandate 后不创建新实验、Campaign、发送或跟进；外部回调仍需接收并审计。

---

## 3. 可信事实与产品准备度

### 3.1 Claim 分级

| 类型 | 代码 | 外部使用规则 |
| --- | --- | --- |
| 已验证事实 | `VERIFIED_FACT` | 批准后可外发，必须保留证据 |
| 有依据推断 | `SUPPORTED_INFERENCE` | 明确标注为推断 |
| 待验证假设 | `HYPOTHESIS` | 只能用“可能”“建议验证”等表达 |
| 未知 | `UNKNOWN` | 不得转写为肯定表述，关键未知转审核 |

AI 文案、生成图、无来源回答、搜索标题和不可回溯摘要不能成为事实证据。

### 3.2 ProductPromotionReadiness

Portfolio Strategist 只能为具备推广准备度的产品创建市场假设。准备度独立于市场评分，至少检查：

```text
产品已发布且未归档
存在可用的批准 Claim
关键技术参数不冲突
证据可追溯
商业与交付限制可判断
认证状态及适用范围明确，或明确不作为外发表述
产能状态允许进入小规模实验
存在可生成页面的素材和 CTA
未被 Mandate 排除
```

结果：`READY | NOT_READY | REVIEW_REQUIRED`。

`NOT_READY` 产品不能生成真实实验；`REVIEW_REQUIRED` 只进入人工异常队列，不自动发送。

### 3.3 不可变版本

- `PortfolioSnapshot` 表示某一时点可推广产品索引及版本集合。
- `ProductSnapshot` 是某个产品的完整不可变事实快照，按需加载。
- 假设、实验、GrowthProgram、页面和消息都引用具体 ProductSnapshot。
- `PRODUCT_UPDATED` 不会静默改变运行中的实验或项目。
- `PRODUCT_CAPACITY_CHANGED` 和 `PRODUCT_CERTIFICATION_CHANGED` 可触发重新评估、节流或暂停，但必须产生新决策记录。

---

## 4. Portfolio Autopilot 主流程

### 4.1 经营循环

1. Catalog 发布产品组合轻量索引和产品变更事件。
2. Growth 幂等更新 `PortfolioReadModel` 并创建版本化 `PortfolioSnapshot`。
3. Portfolio Strategist 扫描 Mandate 允许的全部产品。
4. 确定性准备度检查排除不可推广产品。
5. AI 为候选产品生成多个 `ProductMarketHypothesis`。
6. 系统对产品市场层进行门槛与评分，保留理由、证据、未知和风险。
7. 确定性 Orchestrator 在 Mandate 内选择一个假设创建 `MarketExperiment`。
8. 实验寻找 5～10 家企业，执行客户类型判断、硬门槛、账户评分和渠道验证。
9. 系统生成客户专属 Showra 页面与消息，通过 Claim 审计、发送准备度和策略决策。
10. 允许的旅程通过一个真实 ChannelProvider 低频发送。
11. 系统接收送达、页面、回复、询价和退订事件，并执行最多一次跟进或 Handoff。
12. 实验达到样本、预算、时间或停止条件后进入评估。
13. `GraduationDecision` 决定 `PROMOTE | ITERATE | STOP | INCONCLUSIVE | REVIEW`。
14. `PROMOTE` 创建 `RAMPING` GrowthProgram；项目在原 Mandate 配额内持续创建执行批次。
15. Catalog、市场、渠道或业务结果变化时，项目可节流、暂停、失效或重新实验。

### 4.2 市场定义

“市场”不是单一国家或行业标签。`ProductMarketHypothesis` 必须包含：

```text
产品
+ 应用场景
+ 下游行业
+ 直接客户类型
+ 地理区域
+ 触达渠道
+ 价值主张
+ 转化动作
```

示例：

```text
粉末冶金齿轮
+ 无刷电钻传动
+ 电动工具
+ OEM 整机厂
+ 江苏
+ 企业商务邮箱
+ DFM 与量产降本
+ 上传图纸
```

每个字段都必须注明事实、推断、假设或未知，不能把行业相邻关系等同于直接采购关系。

### 4.3 实验不是终点

`MarketExperiment` 用于小样本验证，不承担长期获客。实验成功后通过 `GraduationDecision` 转为 `GrowthProgram`；长期持续寻找企业、分批执行和监控风险由 GrowthProgram 负责。

---

## 5. Catalog 组合集成

### 5.1 产品组合 API

版本化路径在 Contract 实施时最终确定，业务能力至少包括：

```text
GET /catalog/product-snapshots
GET /catalog/product-snapshots/{id}
GET /catalog/product-snapshots/{id}/evidence
```

轻量列表返回：产品 ID、快照版本、名称、类别、发布状态、关键 Claim 摘要、准备度相关字段、更新时间和内容哈希。只有候选产品进入假设生成时，Growth 才加载完整快照和证据。

### 5.2 Catalog 事件

```text
PRODUCT_PUBLISHED
PRODUCT_UPDATED
PRODUCT_ARCHIVED
PRODUCT_CAPACITY_CHANGED
PRODUCT_CERTIFICATION_CHANGED
```

事件至少包含：

```text
event_id
event_type
organization_id
product_id
snapshot_id
snapshot_version
occurred_at
sequence
changed_fields
contract_version
```

### 5.3 PortfolioReadModel

- 只读保存 Catalog 产品索引，不反向写 Catalog。
- 使用 `event_id` 幂等，按产品 `sequence` 防止乱序覆盖。
- 检测到序列缺口时从 API 对账，不猜测缺失状态。
- 归档产品不产生新假设、实验或项目执行批次。
- 运行中的实验和项目引用旧快照，但归档、产能或认证事件可触发安全复核。
- 定期全量对账修复丢失事件。

---

## 6. 领域模型

### 6.1 领域关系

```text
PortfolioSnapshot
      ↓
GrowthMandate
      ↓
ProductMarketHypothesis
      ↓
MarketExperiment
      ↓
GraduationDecision
      ↓
GrowthProgram
      ↓
AutopilotCampaign
      ↓
ProspectJourney
```

`AutopilotCampaign` 是实验或正式项目的一次执行批次，不是系统根对象。

### 6.2 PortfolioSnapshot

```text
id
organization_id
catalog_cursor
product_index
eligible_product_count
content_hash
source_versions
created_at
```

### 6.3 ProductSnapshot

```text
id
organization_id
catalog_product_id
catalog_snapshot_id
catalog_snapshot_version
contract_version
product_name
facts
approved_claims
applications
technical_constraints
commercial_constraints
capacity_snapshot
certification_snapshot
evidence_refs
content_hash
created_at
```

### 6.4 GrowthMandate

字段见第 2.2 节。它是组织级授权聚合根，所有实验、项目和发送必须引用具体 Mandate 版本。

### 6.5 ProductMarketHypothesis

```text
id
organization_id
mandate_id
portfolio_snapshot_id
product_snapshot_id
application_scenario
downstream_industry
target_account_type
geographic_region
preferred_channel
value_proposition
conversion_action
supporting_evidence
assumptions
unknowns
risks
product_market_gates
product_market_score
score_version
strategist_reasoning
confidence
status
created_at
updated_at
```

### 6.6 MarketExperiment

```text
id
organization_id
mandate_id
hypothesis_id
experiment_budget
target_sample_size
daily_delivery_limit
success_criteria
stop_conditions
started_at
evaluation_due_at
completed_at
statistics
status
created_at
updated_at
```

### 6.7 GraduationDecision

```text
id
organization_id
experiment_id
decision: PROMOTE | ITERATE | STOP | INCONCLUSIVE | REVIEW
reason_codes
evidence_summary
business_outcomes
risk_metrics
unit_economics
input_versions
decided_by: RULE | AI_RECOMMENDATION | HUMAN
decision_version
created_at
```

最终决策由确定性规则执行；AI 提供结构化建议，人工只处理 Mandate 外扩或风险例外。

### 6.8 GrowthProgram

```text
id
organization_id
mandate_id
source_experiment_id
hypothesis_id
validated_playbook
product_snapshot_id
program_budget_cap
daily_delivery_limit
max_active_campaigns
revalidation_rules
status
started_at
last_validated_at
retired_at
statistics
created_at
updated_at
```

`validated_playbook` 固定保存产品、应用、行业、客户类型、地区、搜索策略、渠道、价值主张、页面模板、CTA、门槛和规则版本。

### 6.9 AutopilotCampaign

```text
id
organization_id
mandate_id
experiment_id nullable
growth_program_id nullable
product_snapshot_id
execution_plan
target_count
budget_cap
status
started_at
completed_at
statistics
```

必须且只能属于一个 MarketExperiment 或 GrowthProgram。

### 6.10 ProspectJourney

```text
id
organization_id
campaign_id
account_profile
account_type
evidence
gate_results
account_match_score
priority_band
risks
unknowns
channel_endpoints
personalized_page
message_versions
delivery_readiness
policy_decision
delivery_attempts
engagement_events
followup_state
handoff_reason
outcome
status
created_at
updated_at
```

### 6.11 支持实体

| 实体 | 用途 |
| --- | --- |
| `PortfolioReadModel` | Catalog 产品组合的只读投影 |
| `EvidenceObject` | 产品、市场、企业和渠道来源 |
| `GateResult` | 产品市场或账户硬门槛及证据 |
| `ScoreComponent` | 产品市场或账户分项评分 |
| `ChannelEndpoint` | 企业公开或授权渠道及验证状态 |
| `PersonalizedPageVersion` | 不可变客户专属页面版本 |
| `MessageVersion` | 外发内容、Claim 引用和审计结果 |
| `PolicyDecisionRecord` | `ALLOW/BLOCK/REVIEW/DEFER` 与原因码 |
| `DeliveryAttempt` | 幂等发送、Provider 和外部状态 |
| `EngagementEvent` | 页面、送达、回复和询价事件 |
| `SuppressionEntry` | 跨实验和项目的禁止联系记录 |
| `FollowupSchedule` | 下一动作、间隔、次数和停止原因 |
| `Handoff` | 高价值机会和异常接管 |
| `AuditEvent` | 授权、状态、决策、覆盖和外部副作用审计 |

---

## 7. 状态机

### 7.1 GrowthMandate

```text
DRAFT → ACTIVE ↔ PAUSED
ACTIVE/PAUSED → EXPIRED
ACTIVE/PAUSED → REVOKED
ACTIVE → EXHAUSTED
```

- 只有 `ACTIVE` Mandate 可创建新实验、项目批次、发送和跟进。
- `PAUSED` 保留外部回调处理，不产生新外部动作。
- `REVOKED/EXPIRED/EXHAUSTED` 为终态；继续经营需新版本 Mandate。

### 7.2 ProductMarketHypothesis

```text
PROPOSED
  → ELIGIBLE
  → SELECTED
  → TESTING
  → VALIDATED

PROPOSED/ELIGIBLE → REJECTED
TESTING → INVALIDATED | INCONCLUSIVE
ELIGIBLE/VALIDATED → STALE
```

- `ELIGIBLE` 需要产品准备度通过、市场硬门槛无失败且在 Mandate 内。
- Demo 同时只能有一个 `SELECTED/TESTING` 假设。
- 产品快照、认证、产能或市场基础变化可进入 `STALE`。

### 7.3 MarketExperiment

```text
PLANNED → READY → RUNNING → EVALUATING
EVALUATING → PROMOTED | ITERATING | STOPPED | INCONCLUSIVE | REVIEW
READY/RUNNING/EVALUATING → PAUSED
PAUSED → RUNNING
非终态 → FAILED | CANCELLED
```

- `READY` 必须引用有效 Mandate、假设和固定预算。
- `PROMOTED` 必须存在 `GraduationDecision(PROMOTE)` 和新建 GrowthProgram。
- `ITERATING` 创建新假设版本或新实验，不覆盖原实验。
- 页面访问率不能单独触发 `PROMOTED`。

### 7.4 GrowthProgram

```text
RAMPING → ACTIVE ↔ THROTTLED
RAMPING/ACTIVE/THROTTLED ↔ PAUSED
RAMPING/ACTIVE/THROTTLED → REVIEW
REVIEW → ACTIVE | INVALIDATED | RETIRED
任意非终态 → INVALIDATED | RETIRED
```

- 自动转正只能进入 `RAMPING`，使用 Mandate 既有额度。
- `ACTIVE` 可持续创建有限 AutopilotCampaign 批次。
- `THROTTLED` 表示预算、产能、渠道或风险接近上限。
- ProductSnapshot、认证、产能、投诉或业务结果变化触发复核。
- `INVALIDATED` 不再创建新批次；重新验证必须创建新实验。

### 7.5 AutopilotCampaign

```text
QUEUED → RUNNING ↔ PAUSED → COMPLETED
非终态 → FAILED | CANCELLED
```

### 7.6 ProspectJourney

```text
DISCOVERED
  → ENRICHING
  → SCREENING
  → ELIGIBLE
  → CHANNEL_READY
  → PAGE_READY
  → DELIVERY_READY
  → SENT
  → ENGAGED
  → HANDOFF
  → CONVERTED
```

旁路状态：

```text
筛选阶段 → REVIEW | EXCLUDED
发送阶段 → SUPPRESSED | DELIVERY_FAILED
长期无响应 → CLOSED_NO_RESPONSE
拒绝或退订 → DO_NOT_CONTACT
```

`REVIEW/EXCLUDED/SUPPRESSED/DO_NOT_CONTACT` 不得发送。回复、退订、拒绝或投诉后停止自动跟进。

---

## 8. 四层独立决策

### 8.1 产品准备度

`ProductPromotionReadiness` 判断产品是否可以进入市场假设生成，结果见第 3.2 节。

### 8.2 产品市场层

先运行产品市场硬门槛，再计算 `ProductMarketScore`。评分维度可包括：

```text
产品与应用适配
直接采购链路可信度
地区可交付性
客户群可识别性
渠道可行性
价值主张可验证性
证据完整性
实验成本
```

分数只排序实验候选，不能覆盖产品准备度、产业链、地区或合规失败。

### 8.3 目标企业层

企业硬门槛采用 `PASS | FAIL | UNKNOWN`：

```text
任一强制门槛 FAIL          → EXCLUDED
无 FAIL，但关键门槛 UNKNOWN → REVIEW
全部关键门槛 PASS           → 计算 AccountMatchScore
```

`AccountMatchScore` 只排序具体企业，不表示采购概率。

### 8.4 发送层

`DeliveryReadiness` 独立检查：

- 企业主体和直接客户类型可信；
- 企业渠道公开或经授权；
- 页面已生成且可访问；
- 所有外发 Claim 已批准；
- 未命中抑制名单；
- 未超过 Mandate、实验/项目、每日、企业和跨活动频率；
- 不存在重复发送；
- 发送身份真实并具备退出方式；
- 内容通过 Claim 和风险审计；
- Mandate、实验/项目和 Campaign 均处于允许状态。

结果：`READY | NOT_READY | REVIEW_REQUIRED`。

`AutopilotPolicyEngine` 输出：

```text
ALLOW | BLOCK | REVIEW | DEFER
```

最终发送条件：

```text
ProductMarketHypothesis = ELIGIBLE/TESTING/VALIDATED
AND AccountGateStatus = PASS
AND ChannelEndpoint = VALID
AND PersonalizedPage = READY
AND DeliveryReadiness = READY
AND PolicyDecision = ALLOW
AND GrowthMandate = ACTIVE
AND Experiment/Program/Campaign 允许运行
→ 才能调用 ChannelProvider.send
```

---

## 9. AI 团队与确定性编排

### 9.1 技术模式

Demo 使用：

```text
确定性 Orchestrator
+ 多个专业角色 Prompt
+ Celery 异步任务
+ JSON Schema 输入输出
+ 有限步骤、预算、超时与重试
```

暂不实现 Agent 自由开会、动态创建 Agent、长期常驻 Agent、自由文本共享记忆、自主修改目标或每客户一个 Agent。

### 9.2 Portfolio Strategist

职责：

- 扫描 Mandate 允许的全部产品；
- 解释产品推广准备度候选结论；
- 生成产品—应用—市场假设；
- 判断直接客户类型和产业链层级；
- 研究地区和渠道可行性；
- 排除不适合推广的产品；
- 给市场实验排序；
- 根据历史实验与项目结果提出资源重分配建议。

禁止：

- 修改 Catalog 事实；
- 突破 GrowthMandate；
- 直接发送消息；
- 自动增加总预算；
- 仅凭页面访问扩大资源；
- 承诺价格、认证、交期或最终技术适配。

### 9.3 其他角色 Prompt

```text
PortfolioStrategist
  输入：PortfolioSnapshot + GrowthMandate + 历史结果
  输出：ProductMarketHypothesis 候选与排序

MarketResearcher
  输入：假设 + SearchProvider
  输出：带来源的市场与企业研究

AccountScreener
  输入：产品快照 + 企业资料
  输出：Gate 候选、AccountMatchScore 草稿与未知项

PageComposer
  输入：批准 Claim + 企业假设 + 页面模板
  输出：客户专属页面草稿

ClaimAuditor
  输入：页面/消息 + Claim/Evidence
  输出：安全内容、阻断项和理由码

FollowupPlanner
  输入：旅程事件 + FollowupPolicy
  输出：等待、跟进、停止或 Handoff 建议

ExperimentEvaluator
  输入：实验结果、业务事件、风险和成本
  输出：GraduationDecision 建议
```

### 9.4 AI 与确定性代码边界

AI 可以提出假设、解释、内容和决策建议。确定性代码负责权限、组织隔离、状态转换、硬门槛最终状态、分数计算、预算、频率、抑制、发送许可、实验并发、转正上限、审计和外部副作用。

---

## 10. Provider 与系统架构

### 10.1 SearchProvider

```python
class SearchProvider(Protocol):
    def capabilities(self) -> SearchCapabilities: ...
    def search(self, query: AccountSearchQuery) -> SearchResultPage: ...
    def fetch(self, result: SearchResult) -> SourceDocument: ...
```

必须声明来源、数据许可、地区、语言、费用、速率、可保存字段、保留期限和禁止用途。Demo 只接一个真实 Provider。

### 10.2 ChannelProvider

```python
class ChannelProvider(Protocol):
    def capabilities(self) -> ChannelCapabilities: ...
    def discover(self, account) -> list[ChannelEndpoint]: ...
    def validate(self, endpoint) -> ValidationResult: ...
    def prepare(self, journey, content) -> PreparedDelivery: ...
    def send(self, prepared) -> DeliveryResult: ...
    def poll(self, delivery_id) -> DeliveryStatus: ...
    def handle_webhook(self, payload) -> ChannelEvent: ...
```

Provider 必须声明自动发送、官方/授权接口、登录或验证码、送达、回复、退订、每日限制、地区、费用和数据保留能力。Demo 只接企业公开或授权邮箱渠道。

每个企业只选一个首选渠道；失败后最多一个允许的备选渠道。

### 10.3 ShowraPageProvider

```python
class ShowraPageProvider(Protocol):
    def capabilities(self) -> PageCapabilities: ...
    def create(self, request: PageCreateRequest) -> PageVersionResult: ...
    def publish(self, page_version_id: str) -> PublishedPage: ...
    def validate(self, page_id: str) -> PageValidationResult: ...
    def disable(self, page_id: str, reason: str) -> None: ...
    def handle_webhook(self, payload) -> PageEvent: ...
```

Demo 使用一个页面模板。页面版本、Token 摘要、过期、停用和事件均可追溯。

### 10.4 后端模块建议

```text
services/growth_api/
├── organizations/
├── portfolio/
├── mandates/
├── hypotheses/
├── experiments/
├── programs/
├── campaigns/
├── journeys/
├── policies/
├── pages/
├── channels/
├── followups/
├── handoffs/
├── providers/
├── webhooks/
├── ai_gateway/
└── audit/
```

MVP 为 Django 模块化单体。写操作和状态机放 `services.py`，复杂读取放 `selectors.py`，Provider 契约独立，View/Serializer 不承载领域规则。

---

## 11. 客户专属页面、发送与跟进

### 11.1 页面输入

```text
ProductSnapshot
ProductMarketHypothesis
TargetAccount
AccountType
ApplicationHypothesis
ApprovedClaims
Unknowns
ValueProposition
ConversionAction
MarketExperiment/GrowthProgram
```

页面固定模块：供应商身份、场景说明、推荐产品、技术事实与证据、供货能力、适配边界、待确认问题、规格入口和 CTA。

### 11.2 页面规则

- 只使用批准产品事实；
- 企业判断使用“可能适配”“建议验证”等表述；
- 无直接证据不得声称客户正在采购；
- 页面绑定企业、产品快照、实验/项目和 Campaign；
- 发送后不静默修改关键事实；
- 页面可停用、过期，Token 不含企业敏感信息。

页面事件：

```text
PAGE_OPENED
PRODUCT_VIEWED
SPEC_VIEWED
EVIDENCE_VIEWED
CTA_CLICKED
SAMPLE_REQUESTED
INQUIRY_SUBMITTED
PAGE_EXPIRED
```

### 11.3 FollowupPolicy

- 发送失败：验证渠道，最多尝试一个备选渠道，否则关闭或转异常。
- 已送达且 72 小时未访问：在 Mandate 允许时最多跟进一次。
- 页面访问但无深度行为：等待，不立即追发。
- 多次查看规格：提供批准的技术资料入口。
- 回复、询价、索样：停止自动消息并创建 Handoff。
- 拒绝、退订、投诉：立即停止并跨实验/项目抑制。

Demo 不实现自动双向对话。

---

## 12. API

统一前缀：`/api/v1/growth/`。

### 12.1 Portfolio

```text
GET /portfolio-snapshots
GET /portfolio-snapshots/{id}
GET /portfolio-products/{id}
POST /portfolio/reconcile
POST /webhooks/catalog-events
```

### 12.2 GrowthMandate

```text
POST /growth-mandates
GET  /growth-mandates/{id}
POST /growth-mandates/{id}/activate
POST /growth-mandates/{id}/pause
POST /growth-mandates/{id}/resume
POST /growth-mandates/{id}/revoke
```

### 12.3 产品市场假设

```text
GET /product-market-hypotheses
GET /product-market-hypotheses/{id}
GET /product-market-hypotheses/{id}/evidence
```

### 12.4 市场实验

```text
GET  /market-experiments
GET  /market-experiments/{id}
POST /market-experiments/{id}/pause
POST /market-experiments/{id}/resume
POST /market-experiments/{id}/cancel
GET  /market-experiments/{id}/graduation-decision
```

实验由 Orchestrator 在 Active Mandate 内创建，正常用户路径不提供手动“选择假设并启动实验”接口。

### 12.5 GrowthProgram

```text
GET  /growth-programs
GET  /growth-programs/{id}
POST /growth-programs/{id}/pause
POST /growth-programs/{id}/resume
POST /growth-programs/{id}/retire
GET  /growth-programs/{id}/campaigns
```

### 12.6 ProspectJourney

```text
GET /prospect-journeys
GET /prospect-journeys/{id}
GET /prospect-journeys/{id}/timeline
POST /prospect-journeys/{id}/review
POST /prospect-journeys/{id}/override
```

正常路径不提供逐企业批准；`review/override` 只处理异常，并必须写理由和审计。

### 12.7 Handoff 与 Webhook

```text
GET  /handoffs
GET  /handoffs/{id}
POST /handoffs/{id}/accept
POST /handoffs/{id}/resolve

POST /webhooks/showra-events
POST /webhooks/channel-events
```

Webhook 必须验签、校验时间窗、使用事件 ID 幂等，并优先处理回复、退订和投诉。

### 12.8 错误结构

```json
{
  "code": "GROWTH_MANDATE_BLOCKED",
  "message": "当前动作超出 GrowthMandate 授权范围。",
  "details": {
    "reason_codes": ["REGION_NOT_ALLOWED"]
  },
  "request_id": "uuid"
}
```

---

## 13. 前端信息架构

### 13.1 Autopilot 设置

- 可使用的产品范围；
- 允许和禁止地区；
- 禁止行业；
- 客户类型；
- 总预算和预算周期；
- 每日触达限额；
- 允许渠道；
- 最大跟进次数；
- 自动创建实验和自动转正权限；
- 风险与转人工规则；
- Mandate 有效期；
- “授权 AI 营销团队”。

Showra 提供默认值和业务语言解释，不要求用户选择 Provider、评分权重或算法参数。

### 13.2 AI 经营看板

显示：

```text
扫描了哪些产品
哪些产品准备度不足
生成了哪些产品市场假设
为什么选择当前实验
正在运行的实验与正式 GrowthProgram
为什么继续、迭代、停止或转正
发现、排除、渠道有效、页面、发送、访问和回复数量
预算消耗和剩余额度
风险与人工参与
```

必须能展开查看假设的产品、应用、行业、客户类型、地区、渠道、价值主张、CTA、证据、未知和评分解释。

### 13.3 热机会与异常

只突出：

- 客户回复；
- 询价和索样；
- 报价、图纸和技术问题；
- 产品、认证或产能数据不足；
- 进入新国家或高风险行业请求；
- 预算扩展请求；
- 渠道、退订、投诉和合规异常。

### 13.4 可访问性

- 键盘可操作、焦点可见、语义化结构、至少 44px 目标；
- 375px 起响应式；
- 状态、事实分级和风险不能只靠颜色；
- 支持 `prefers-reduced-motion`；
- 授权、撤销、增加预算和永久抑制具有明确确认。

---

## 14. 权限、合规与审计

### 14.1 Demo 角色

| 操作 | `ORG_ADMIN` | `OPERATOR` |
| --- | --- | --- |
| 创建、激活、修改或撤销 Mandate | 允许 | 不允许 |
| 查看 Portfolio、假设、实验和项目 | 允许 | 允许 |
| 暂停实验或项目 | 允许 | 允许 |
| 增加预算、国家或渠道 | 允许，需新 Mandate 版本 | 不允许 |
| 接受和解决 Handoff | 允许 | 允许 |
| 覆盖策略 | 允许的有限范围 | 仅预授权范围 |
| 管理永久抑制 | 允许 | 可新增明确退订/拒绝 |

### 14.2 必须审计

- Portfolio 对账、Catalog 事件接受、去重和乱序处理；
- Mandate 创建、激活、暂停、修改、撤销和过期；
- 产品准备度、假设生成、选择和淘汰；
- 实验创建、预算、停止条件和状态转换；
- GraduationDecision 和 GrowthProgram 转正、节流、失效与退休；
- 门槛、评分、发送准备度和策略决策；
- 页面、消息、发送、重试和备选渠道；
- Webhook、跟进、回复、退订、投诉和抑制；
- Handoff 和人工覆盖；
- Provider、Prompt、规则和模型版本切换。

### 14.3 禁止行为

- 绕过登录、验证码、访问控制、反爬或平台限制；
- 抓取非公开个人联系方式；
- 无 Mandate 或超出 Mandate 发送；
- 隐藏发送者身份或缺少退出方式；
- 退订、拒绝、投诉后再次发送；
- 将扩产、招聘、页面访问等表述为采购事实；
- 使用无来源 Claim 或未经确认的价格、认证、交期和技术承诺；
- 仅因页面访问、打开率或综合分数增加预算或转正。

---

## 15. 指标、资源与转正

### 15.1 北极星指标

> 每人工小时产生的有效客户互动数。

有效互动包括明确回复、询价、索样、技术沟通或其他需要 Handoff 的高价值事件。

### 15.2 Portfolio 指标

- 产品组合覆盖率；
- 推广准备度通过率；
- 准备度不足原因；
- 每个产品生成的有效市场假设数；
- 直接客户类型判断错误率；
- AI 选择理由的人工可理解性和证据覆盖率。

### 15.3 实验与项目指标

- 假设到实验的选择率；
- 实验完成、迭代、停止、无结论和转正比例；
- 从实验到 RAMPING 的时间；
- GrowthProgram 持续有效率和失效率；
- 每个实验/项目的预算、发送和有效互动成本；
- 无人工完成旅程比例；
- 每个热机会人工分钟数。

### 15.4 漏斗

```text
产品扫描
→ 准备度通过
→ 市场假设
→ 实验选择
→ 企业发现
→ 硬门槛通过
→ 渠道有效
→ 页面生成
→ 成功送达
→ 页面深度行为
→ 回复/询价
→ 人工接管
→ 实验转正
→ GrowthProgram 持续运行
```

### 15.5 风险护栏

- 退订率、投诉率、退信率和重复发送率；
- 无证据 Claim 拦截数；
- 错误产业链或客户类型比例；
- 技术不匹配比例；
- Provider 失败率；
- Mandate、预算和频率阻断数；
- Webhook 验签失败和重复率。

### 15.6 转正规则

实验不能只因邮件送达或页面访问转正。`PROMOTE` 至少要求：

- 产品—市场采购链路可信；
- 目标企业类型和技术门槛质量达到版本化阈值；
- 渠道、退信、退订和投诉在护栏内；
- 存在有效客户互动或更强真实业务结果；
- 单位经济性不超过 Mandate 上限；
- 产品产能、MOQ、认证和地区仍可行；
- 无关键未知和未批准 Claim；
- Mandate 允许自动转正且有剩余额度。

如果需要新国家、新渠道、更高预算或更大频率，决策为 `REVIEW`，由人创建新 Mandate 版本。

---

## 16. Demo 边界与黄金案例

### 16.1 Demo 输入

- Catalog 中 3～5 个真实产品；
- 一个允许目标区域；
- 一个 Active GrowthMandate；
- 一个真实 SearchProvider；
- 一个真实企业邮件 ChannelProvider；
- 一个 Showra 页面模板；
- 一个测试收件箱和已验证发送身份。

AI 必须自主选择先推广的产品，不允许用户在实验前指定具体产品或企业。

### 16.2 黄金产品组合

Catalog 至少放入：

```text
工业铁粉
粉末冶金齿轮
粉末冶金轴套
1～2 个准备度不足或产业链不合适的对照产品
```

合理路径示例：

```text
工业铁粉 → 粉末冶金零部件厂 → 技术资料/COA/送样页面
粉末冶金齿轮 → 电动工具 OEM → DFM/降本/打样页面
```

负向路径：

```text
工业铁粉 → 电动工具整机厂
```

系统必须识别该路径通常跨越一级供应链，并排除或进入审核。

### 16.3 Demo 黄金路径

```text
读取 3～5 个产品
→ 判断产品准备度
→ 生成多个产品市场假设
→ AI 解释并选择一个假设
→ 创建一个小规模 MarketExperiment
→ 找到 5～10 家目标企业
→ 通过硬门槛和渠道验证
→ 生成客户专属 Showra 页面
→ 完成 Claim 审计和真实发送
→ 接收页面或渠道事件
→ 自动执行一次后续决策
→ 热机会转人工
→ 评估实验
→ 满足条件时创建 RAMPING GrowthProgram
→ 在原 Mandate 额度内创建下一执行批次
```

---

## 17. 端到端验收

### 17.1 自主选择验收

- 用户没有手动选择具体推广产品；
- 用户没有手动指定目标企业；
- 用户没有逐家批准；
- AI 展示扫描了哪些产品和排除原因；
- AI 解释为何选择该产品、应用、行业、客户类型、地区、渠道、价值主张和 CTA；
- 选择结果引用产品事实、市场证据和 Mandate。

### 17.2 执行验收

1. 获取 PortfolioSnapshot 和必要 ProductSnapshot；
2. 生成并选择 ProductMarketHypothesis；
3. 创建一个 MarketExperiment；
4. 发现并筛选 5～10 家企业；
5. 找到公开或授权渠道；
6. 生成客户专属页面；
7. 完成 Claim 审计；
8. 完成至少一次真实发送；
9. 接收页面行为或渠道事件；
10. 自动执行一次等待、跟进、停止或 Handoff 决策；
11. 生成 GraduationDecision；
12. 满足条件时转为 RAMPING GrowthProgram。

### 17.3 自动化验收

- 一个 Mandate 覆盖实验正常运行，无逐产品或逐企业审批；
- Demo 同时最多一个实验；
- AI 不能增加总预算或进入未授权地区；
- 所有发送有策略决策记录；
- 重试不重复发送；
- 回复后自动流程停止；
- 退订跨实验和项目永久抑制；
- 暂停 Mandate 后不产生新外部动作；
- 页面、消息、发送和项目可追溯到具体产品快照；
- Webhook 重放不重复创建事件或副作用。

### 17.4 转正验收

- 实验评估产生不可变 GraduationDecision；
- 页面访问不能单独触发转正；
- `PROMOTE` 必须满足版本化业务、风险和成本条件；
- 自动转正只创建 `RAMPING` 项目；
- 转正不增加 Mandate 总预算、国家、渠道或频率上限；
- GrowthProgram 能在剩余额度内创建下一执行批次；
- 产品归档、认证或产能变化能暂停、节流或失效项目。

### 17.5 关键负向测试

1. 铁粉直接匹配电动工具整机厂：必须排除或审核。
2. 高产品市场分但产业链门槛失败：不得创建实验。
3. 高企业匹配分但技术门槛失败：不得发送。
4. 关键门槛未知：进入 REVIEW。
5. AI 页面写入无证据认证：内容审计阻断。
6. ProductSnapshot 更新：运行实验仍引用旧版本。
7. 产品归档、认证或产能变化：相关项目停止创建新批次并复核。
8. 重复 Catalog 事件：PortfolioReadModel 只更新一次。
9. Catalog 事件乱序：旧序列不得覆盖新状态。
10. 重复发送任务：Provider 最多一次实际发送。
11. 重复 Webhook：事件和跟进副作用最多一次。
12. 回复后队列仍有跟进：必须取消。
13. 退订后新实验命中同企业：必须阻断。
14. 页面访问率高但无有效互动：不得自动转正或增加预算。
15. AI 尝试新国家或增加预算：必须 REVIEW。
16. 不同组织读取同一 Mandate、实验、项目或旅程：权限拒绝。

---

## 18. 垂直切片实施顺序

### Slice 0：规格与约束

- 重写 Portfolio Autopilot 定位；
- 更新 AGENTS.md、架构、Catalog Contract 和 ADR；
- 固定 GrowthMandate、假设、实验、转正、项目和旅程边界；
- 不编码。

### Slice 1：Portfolio 与 Mandate 骨架

```text
PortfolioReadModel
PortfolioSnapshot
ProductSnapshot
GrowthMandate
Catalog fixture/事件 Contract
组织隔离、状态机和审计
```

使用 3～5 个固定产品 fixture，不接真实 Provider。

### Slice 2：策略与单实验骨架

```text
Portfolio Strategist 角色 Prompt
确定性 Orchestrator
ProductPromotionReadiness
ProductMarketHypothesis
ProductMarketScore
MarketExperiment
```

AI 从 fixture 中选择一个假设，企业和实验结果仍使用固定数据。

### Slice 3：客户专属页面闭环

```text
固定 ProspectJourney
ShowraPageProvider
页面版本、发布、停用和过期
签名 Webhook 与幂等事件
```

### Slice 4：真实发送闭环

```text
一个 ChannelProvider
渠道验证
Claim 审计
DeliveryReadiness
AutopilotPolicyEngine
幂等发送
退订、回复和抑制
```

先使用组织控制测试收件箱。

### Slice 5：真实企业搜索

```text
一个 SearchProvider
查询生成
企业主体归一化
直接客户类型
企业硬门槛
AccountMatchScore
来源保存
```

接入完整实验链路。

### Slice 6：评估、转正与持续项目

```text
ExperimentEvaluator
GraduationDecision
GrowthProgram
RAMPING/ACTIVE/THROTTLED 状态
下一执行批次
一次跟进
Handoff 和接管中心
```

### Slice 7：生产护栏

```text
真实 Catalog 对账与事件恢复
预算和频率
超时、有限重试和异常恢复
可观测性
数据删除和保留
权限加固
Provider、Prompt 和策略回归
```

---

## 19. Definition of Done

一个切片只有同时满足以下条件才完成：

- 符合本规格和已接受 ADR；
- 状态转换、预算、策略和副作用位于确定性服务层；
- 数据迁移可正向执行且无漂移；
- 组织隔离、权限和审计已覆盖；
- API、错误码、版本和幂等语义稳定；
- Catalog 和外部 Provider 有 Contract 测试；
- AI 输出经 JSON Schema 与领域校验后才写正式表；
- 假设、实验、项目、页面、消息和发送可追溯到产品快照与 Mandate；
- 发送、Webhook、事件消费和跟进有幂等、超时与有限重试；
- 退订、回复、投诉、产品归档和 Mandate 暂停可优先停止自动动作；
- UI 明确展示选择理由、证据、未知、风险和状态；
- 日志不泄露密钥、Token、消息正文或受限制数据；
- lint、迁移检查、测试、类型检查和构建通过；
- 文档、AGENTS.md 和实现一致。

---

## 20. 主要风险

| 风险 | 影响 | 初始处置 |
| --- | --- | --- |
| 产品组合事实不完整 | AI 选择错误产品 | 准备度门槛和 REVIEW |
| 产业链层级错误 | 触达非直接客户 | 完整市场定义和负向回归 |
| AI 偏向资料多的产品 | 忽略更有价值产品 | 记录覆盖、未知和探索偏差，Demo 人工评测 |
| 组合扫描成本过高 | 无法持续运行 | 轻量索引、按需加载、缓存和预算 |
| Catalog 事件丢失或乱序 | 使用错误状态 | 幂等、序列、缺口检测和全量对账 |
| 单实验样本过小 | 错误转正 | INCONCLUSIVE、最低证据门槛和有限 RAMPING |
| 页面访问被误判 | 盲目扩大资源 | 不作为单独转正或扩预算依据 |
| 自动转正失控 | 长期消耗预算 | Mandate cap、RAMPING、最大项目数和节流 |
| 渠道或发送不合规 | 投诉和品牌风险 | Provider 白名单、抑制、身份和退出方式 |
| 重复发送或事件 | 状态和品牌风险 | 事务、Provider 和 Webhook 多层幂等 |
| 产品认证或产能变化 | 继续推广失效产品 | 事件触发项目复核、节流或失效 |
| Demo 被误认为成熟自治系统 | 对外承诺失真 | 明确单实验、单渠道和手工边界 |

---

## 21. 正式决策记录

1. 产品名称保留 `Showra Growth`；“AI 营销团队”作为用户认知。
2. 产品根从单产品 Campaign 改为 `GrowthMandate + Portfolio Autopilot`。
3. 用户一次授权经营边界，AI 在全部允许产品中自主选择产品—市场假设。
4. 核心生命周期为 PortfolioSnapshot、GrowthMandate、ProductMarketHypothesis、MarketExperiment、GraduationDecision、GrowthProgram、AutopilotCampaign、ProspectJourney。
5. AutopilotCampaign 只是一批执行记录，不是系统根对象。
6. 市场由产品、应用、行业、直接客户类型、地区、渠道、价值主张和 CTA 共同定义。
7. 采用确定性 Orchestrator、专业角色 Prompt、Celery 和结构化输入输出，不建设自由自治多 Agent 平台。
8. Portfolio Strategist 可以生成和排序实验，但不能修改 Catalog、突破 Mandate、直接发送或自动增加总预算。
9. Demo 同时最多一个实验；第一版不做并行实验和探索/利用预算分配。
10. 实验可 `PROMOTE` 为 RAMPING GrowthProgram；页面访问不能单独触发转正。
11. 自动转正不能进入新国家、新渠道、提高预算或频率；这些变化必须新 Mandate 版本和人工授权。
12. 产品市场、账户匹配和发送许可分层判断，评分不能覆盖硬门槛、合规和渠道问题。
13. Catalog 通过组合级 API 和事件提供事实；Growth 保存只读 PortfolioReadModel。
14. Demo 只接一个真实搜索源、一个企业邮件发送渠道和一个页面模板。
15. 真实业务结果和有效互动用于评估，不以候选名单数量或页面访问率证明成功。

---

## 22. 相对 v0.2 的修改清单

### 保留

- Catalog/Growth 独立部署和不可变 ProductSnapshot；
- 事实分级、证据、硬门槛和可解释评分；
- 活动级外发安全、DeliveryReadiness、PolicyDecision；
- Search、Channel、Showra Page Provider；
- 页面版本、Webhook、一次跟进、Handoff 和抑制；
- Human by exception；
- 一个真实搜索源和一个发送渠道。

### 删除或降级

- “用户选择一个产品创建 Campaign”主入口；
- 单产品 `ProductSnapshot → AutopilotCampaign → ProspectJourney` 作为产品根链路；
- Campaign 作为核心产品对象；
- 每次活动都要求用户确认产品、地区和参数；
- Demo 预先指定推广产品；
- 实验作为最终结果；
- 根据页面访问率自动扩大资源。

### 新增

- PortfolioSnapshot 和 PortfolioReadModel；
- GrowthMandate 长期经营授权；
- ProductPromotionReadiness；
- ProductMarketHypothesis 和完整市场定义；
- Portfolio Strategist；
- 单实验确定性 Orchestrator；
- ProductMarketScore、AccountMatchScore 和发送层独立判断；
- Catalog 产品组合 API 与五类产品事件；
- GraduationDecision 与 GrowthProgram；
- 实验转正、RAMPING、节流、失效和重新验证；
- AI 经营看板和产品组合级指标；
- 产品组合到真实发送再到持续项目的垂直切片。

---

## 23. Codex 启动约束

下一次进入实现时使用：

```text
请完整阅读根目录 AGENTS.md、目标目录 AGENTS.md、docs/growth/PROJECT_SPEC.md、Monorepo 架构、Catalog Portfolio Contract 和 ADR。

当前只实施 Slice 1：Portfolio 与 GrowthMandate 骨架。

要求：
1. 只实现 PortfolioReadModel、PortfolioSnapshot、ProductSnapshot、GrowthMandate、状态机、组织隔离、审计和固定 Catalog fixture/事件 Contract。
2. 不接真实 SearchProvider、ChannelProvider 或 ShowraPageProvider。
3. 不实现 ProductMarketHypothesis、MarketExperiment、GrowthProgram 或真实发送。
4. 模型变更同时提供迁移、服务、选择器、序列化和测试。
5. Catalog 事件必须幂等并检测乱序；Growth 不直接读取 Catalog 数据库。
6. 保留用户无关改动，运行 Growth lint、迁移漂移、测试和完整门禁。

完成后汇报修改文件、迁移、测试、已知限制和 Slice 2 建议。
```

---

## 24. 实施前待冻结项

这些是 Showra 产品和平台建设责任，不是每个工厂的专业配置题：

1. Demo 使用的 3～5 个真实产品及对照产品；
2. Mandate 允许的单一目标区域；
3. Catalog Portfolio Contract 的最终版本化路径和事件交付机制；
4. Slice 3 的页面模板、域名和事件契约；
5. Slice 4 的企业邮件 Provider、已验证发送身份和测试收件箱；
6. Slice 5 的 SearchProvider 和数据许可；
7. Demo 的实验停止、无结论和转正阈值。

Slice 1 可以使用 fixture 与草案 Contract 开始，不需要真实 Provider 凭据；任何真实发送仍需单独完成安全验收。

---

## 25. 持久上下文

- `AGENTS.md`：仓库级范围与安全边界；
- `services/growth_api/AGENTS.md`：Growth 后端约束；
- `apps/growth_web/AGENTS.md`：Growth 前端约束；
- `docs/growth/architecture/monorepo.md`：部署、Catalog 与 Provider 边界；
- `docs/growth/api/product-fact-contract.md`：单产品事实契约；
- `docs/growth/api/product-portfolio-contract.md`：产品组合索引与事件草案；
- `docs/growth/adr/0001-monorepo-independent-deployables.md`：独立部署决策；
- `docs/growth/adr/0002-portfolio-autopilot.md`：Portfolio Autopilot 正式决策。
