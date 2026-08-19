# Showra Growth：产品组合自主增长系统

> Codex 工程规格 / Product & Engineering Specification
> 文档版本：v0.5
> 日期：2026-08-08
> 状态：DRY_RUN 完整根链已验收；当前进入甲方 LIVE 有限 Pilot 的自主发现与独立来源验证
> 目标读者：Codex、产品负责人、后端工程师、前端工程师、AI 工程师、测试与合规人员

> **v0.5 已冻结方向：** “产品”指 Showra Growth 营销产品。每家供应商企业拥有一个逻辑上持续
> 运行、事件驱动的多 Agent 营销团队；首个粉末冶金场景使用现有 50 个商品进行生产等价
> `DRY_RUN`。除 Provider binding、Scenario、时间映射和显式模式护栏外，业务服务、状态机和控制面
> 必须与 LIVE 复用同一路径；Search、Page、Channel 和行为事件使用模拟 Provider，客户侧外部副作用
> 必须为零。LIVE 中目标企业和来源由 `AccountResearcher` 自主发现，并由独立 `SourceVerifier`
> 重新检索、复取和提交验证产物；用户不是日常来源提供方。产品方向见 ADR-0003，运行时选择见
> ADR-0004。

当前已完成能力、数据库快照、证据边界、剩余任务与交付工时统一记录于
[`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md)；本规格定义目标，不用历史目标状态覆盖该
当前台账。

首个甲方交付按 [`pilot-focus-plan.md`](./pilot-focus-plan.md) 分段：检查点 A 用同一套 LIVE、
`simulation=false` 的 Search → SourceFetch → Evidence → 确定性结果 → 内部产品图册主链跑至少两个
差异产品—市场垂类，且外发和客户侧副作用均为 0；它不要求三轮/30 候选、九角色全部调用、自动转正或
长期 RAMPING，也不算 Pilot 完成。只有检查点 A 通过后，再由甲方对具体 Campaign 授权并完成有限真实
Canary，才形成 Pilot B 的工程验收。

---

## 0. Codex 执行摘要

Showra Growth 是基于可信产品事实的 AI 自主增长系统。每家供应商企业拥有一个
`CompanyGrowthTeam`：团队持续读取获准推广的产品组合，自主维护机会池，运行受预算、合规和风险
策略约束的小规模获客实验，将被验证的实验转为持续增长项目，并只把高价值机会与异常交给人。

产品终点不是候选企业名单，也不是一次 Campaign，而是：

```text
用户授权经营边界
+ 公司级 AI 团队跨周期持续经营
+ AI 持续扫描产品组合并维护机会池
+ AI 选择并解释产品—市场假设
+ 系统先完成生产等价 Dry-run，再经准入进入真实获客
+ 有效实验转正为持续 GrowthProgram
+ 企业旅程可发送、追踪、跟进和接管
```

核心业务链路：

```text
TEAM       公司级 Supervisor 持续接收事件并调度有界 TeamRun
    ↓
PORTFOLIO  读取可推广产品组合
    ↓
MANDATE    用户一次授权经营边界
    ↓
STRATEGY   AI 生成产品—市场假设
    ↓
EXPERIMENT 运行小规模实验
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

1. v0.5 已完成方向收口；Slice 4、5A、5B 的 DRY_RUN 历史验收已通过，LIVE Shadow 当前仅为
   `FOUNDATION_ACCEPTED`。当前按 `CURRENT_STATUS_AND_PLAN.md` 的甲方 Pilot P0～P6 推进；真实企业
   公开信息研究由平台在后台完成 Provider、来源政策、预算和只读网络准入，不要求甲方逐 Provider、
   逐网站审批；单次读取不满足规则时只拒绝该操作并换源。真实外发仍须 Campaign 授权，未授权时
   必须失败关闭。
2. 每个组织拥有一个 `CompanyGrowthTeam`；版本化 `GrowthMandate` 是长期经营边界，LIVE 外发另需
   每个 Campaign 一次不可变活动级授权。两者都只冻结范围、规则和额度，不要求用户选择目标企业或
   提供企业证据。
3. 团队逻辑上持续存在，但不以无限循环或常驻模型调用实现；轻量 Supervisor 由事件/Timer 唤醒，
   每次只运行有界 TeamRun。
4. 固定专业 Agent 通过结构化 WorkItem、Artifact、Event 和有来源记忆协作；不自由递归创建 Agent，
   不共享不可审计的自由文本记忆。
5. AI 在 Mandate 范围内自主选择产品、应用、客户类型、地区、渠道、价值主张和转化动作。
6. 首个 LIVE Canary 的默认验收配置同一时间运行一个市场实验，但这不是产品或数据库硬上限；系统必须
   支持 Mandate 约束下的可配置有界并发。AI 不能自动增加总预算、进入新国家或突破风险边界。
7. 实验不是终点；有效实验可在同一执行模式内转正为受控 `GrowthProgram`。
8. `DRY_RUN → LIVE` 不是实验转正，必须独立人工准入并创建新的 LIVE 执行链；模拟结果不得冒充
   真实市场证据。
9. 评分不能直接决定推广或发送；产品市场、账户匹配和发送许可分层判断。
10. 对外产品事实只来自批准 Claim；AI 生成内容不能反向成为事实证据。
11. 只使用公开企业渠道或授权商业数据，不抓取受限制个人信息，不绕过验证码、登录或访问控制。
12. 通用公开企业信息研究不使用全局 Network/SourceFetch 关闭开关。获准 Search Provider 返回的公开
    企业来源、B2B 企业目录、候选官网和其他已准入公开企业页面，在 Mandate/Study、预算和只读网络
    策略内直接运行；单个来源不合规时只拒绝该次读取并换源。甲方不选择底层 Provider，也不逐站授权。
13. 公开读取与客户侧动作分开授权。Search/SourceFetch 必须声明零客户侧副作用；Canary、邮件、消息、
    表单、页面发布和其他第三方写操作仍需 Campaign 活动级授权与发送临界事务重验。
14. 报价、认证、交期、复杂技术适配、合同与 NDA 转人工。
15. 权限、状态机、预算、频率、抑制、幂等、审计、模式隔离和最终副作用许可由确定性服务端代码执行。
16. 正式技术组合为 Django/PostgreSQL 控制面、Temporal 持久编排、PydanticAI 有界 Agent 调用；
    Celery 不与 Temporal 共同重试同一业务步骤。
17. 成功以有效客户互动和可转正增长项目衡量，不以候选名单、页面访问率或综合分数单独衡量。

---

## 1. 产品定义

### 1.1 产品定位

> Showra Growth 是一个基于可信产品事实的 AI 自主增长系统。每家供应商企业拥有一个持续经营的
> AI 营销团队；团队在授权边界内扫描产品组合、维护机会池、运行和转正市场实验，并只把高价值机会
> 与异常交给人。

用户认知和领域模型都使用“AI 营销团队”。技术上由确定性控制面、Temporal 持久工作流和多个
PydanticAI 专业 Agent 组成；“持续”表示状态与事件持续，不表示模型进程永久占用计算资源。

系统持续回答：

1. 哪些产品已具备推广准备度？
2. 哪个产品可能适合哪个具体应用、行业、客户类型与地区？
3. 当前机会池里最值得用小预算验证的是哪个产品—市场假设？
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
CompanyGrowthTeam → OpportunityBacklog → Experiment → GrowthProgram → ProspectJourney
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
- 用 production-equivalent DRY_RUN 验证状态机、隔离和恢复机制；公开企业网页的 LIVE 只读研究可在
  Mandate/Study、Provider/来源政策和预算成立后直接运行，不等待完整外发链路准入；
- 小规模 LIVE 外发实验继续使用独立 Campaign 准入验证产品—市场组合；
- 通过结构化 Agent 团队跨周期维护机会、执行任务和沉淀可审计记忆；
- 将验证有效的组合转为持续、受控的 GrowthProgram；
- 普通账户无需逐个审批，异常和热机会才交给人；
- 所有结论、页面、消息、发送和转正决策可追溯；
- 根据有效互动、询价、索样和后续业务结果校准资源，而不是根据打开率盲目放量。

### 1.4 Demo 非目标

- 无约束的大规模多实验并行和复杂组合预算优化；
- 自动增加总预算或跨市场自由调配资金；
- 自学习评分模型和采购概率模型；
- Agent 自由开会、递归委派、动态创建角色或自主修改团队目标；
- 用无限循环、常驻模型调用或每租户独占进程表达“持续运行”；
- 每个客户一个常驻 Agent；
- 大规模发送、多渠道轰炸或自动双向销售对话；
- 自动报价、认证、交期、最终技术适配或供应商准入；
- 完整 CRM、复杂销售团队权限、行业模型编辑器或大型知识图谱；
- 多语言、多产品组合报价和图形化市场建模；
- 个人联系方式抓取或受限平台自动化。

---

## 2. 用户入口与 GrowthMandate

### 2.1 用户不创建单产品 Campaign

主入口不要求用户选择产品、市场、Provider 或企业，也不要求用户提交企业名单、来源网址、搜索结果
或证据正文。用户首次创建并激活一个 `GrowthMandate`，之后 AI 在授权范围内自主生成查询、发现来源、
验证企业并运行小规模市场实验。平台负责配置获准 Provider 与数据许可，Agent 自主选择具体查询和
来源；用户只可以配置禁止企业/行业和抑制名单，不能以手工输入来源替代正常发现链路。

### 2.2 GrowthMandate 字段

```text
id
organization_id
company_growth_team_id
execution_mode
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
auto_expand_policy
effective_from
expires_at
status
version
supersedes_id nullable
activated_by
activated_at
created_at
updated_at
```

`execution_mode` 在 Mandate 激活后不可变。DRY_RUN Mandate 不授权 LIVE；进入 LIVE 必须创建或激活
明确的 LIVE Mandate 版本，并通过第 15.7 节的准入。

### 2.3 Mandate 配置责任

工厂通常不知道如何选择市场、客户类型、Provider、评分权重或跟进策略。系统采用以下责任分层：

| 责任方 | 负责 | 不负责 |
| --- | --- | --- |
| Showra 平台 | Provider 白名单、安全默认、最大频率、内容规则、地区与数据许可 | 不替工厂确认真实产品、产能和交付能力 |
| AI GrowthLead + PortfolioStrategist | 根据 Catalog 和平台默认生成 Mandate 草案、扫描产品、生成市场假设、排序实验、解释理由、在 Mandate 内分配已有额度 | 不扩大 Mandate、不管理密钥、不直接发送 |
| 工厂 `ORG_ADMIN` | 只确认 AI 无法可靠推断的产品真实性、区域、总预算、渠道、产能/交付边界和转人工条件，并激活 Mandate | 不从空白表单设计策略、不逐产品创建活动、不选底层 Provider、不逐企业审批，也不负责提供企业名单、网址或证据 |
| 确定性引擎 | 校验权限、门槛、预算、频率、抑制、状态和最终发送许可 | 不生成市场创意、不修改事实 |

### 2.4 人只参与三类工作

1. 首次确认长期经营边界和系统无法可靠推断的真实商业事实。
2. 在进入新国家、高风险行业、新渠道或增加总预算时重新授权。
3. 接管明确回复、询价、索样、报价、技术问题、数据冲突和合规异常。

普通产品、普通实验和普通企业不要求逐个授权。

用户或 CRM 中已有的企业信息只能作为 `USER_ASSERTED_SEED`，不属于验证证据。人工可以纠正供应商
自身事实、设置排除项或要求系统继续研究，但不能把目标企业主体、直接采购关系或渠道资格手工提升为
`VERIFIED`。Campaign 授权只冻结自动选择规则、渠道、额度和内容边界；系统从独立验证已通过的候选中
自动选择，不要求用户提供或逐家批准企业。

### 2.5 Mandate 安全语义

- Mandate 必须版本化、可暂停、可撤销、可过期。
- Showra 默认规则和 AI 建议先生成可解释草案；用户可以接受或修改，不能由 AI 自行激活。
- 修改已激活 Mandate 创建新版本；历史实验仍引用旧快照。
- `allow_auto_create_experiment` 不等于允许无限实验；首个 Canary 默认并发为 1，但必须由 Mandate/
  Campaign 配置，不能硬编码成产品上限。
- `allow_auto_promote` 只允许在既有地区、渠道、预算和风险范围内转入 `RAMPING`。
- 自动转正不得增加总预算、每日限额或进入新国家。
- `auto_expand_policy` 是用户在 Mandate 中设置的「可扩展元边界」：确定性服务在此边界内可自动创建并
  激活新 Mandate 版本（地区/行业/渠道/额度等允许方向的单调扩展）；越过元边界的 Agent 提案只能
  生成 `DRAFT`，仍由 `ORG_ADMIN` 激活。Agent 永远不会直接修改 Mandate。
- 暂停或撤销 Mandate 后，CompanyGrowthTeam 不创建新 TeamRun、实验、Campaign、发送或跟进；当前
  有界 TeamRun 安全收尾或按紧急停止规则取消，外部回调仍需接收并审计。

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
每次判断都必须持久化为不可变 `ProductPromotionAssessment`，绑定 PortfolioSnapshot、Catalog 产品及
快照引用、Mandate 版本、规则版本、来源 Artifact 与逐项 GateResult。准备度采用两阶段失败关闭：

```text
PortfolioIndexItem
→ Index Readiness Gate
  ├─ 明确硬失败 → NOT_READY（不加载完整详情）
  └─ 候选或不确定 → 加载并重算 ProductSnapshot hash → Full Readiness Gate
```

`READY`、`REVIEW_REQUIRED` 以及经过完整详情检查才得到的 `NOT_READY` 必须绑定 ProductSnapshot；只有
命中版本化索引硬失败 reason-code allowlist 的 `NOT_READY` 可以不绑定完整 ProductSnapshot，但仍必须
固定 `catalog_product_id/catalog_snapshot_id/catalog_snapshot_version/index_content_hash`。首版索引
硬失败仅允许：未发布、已归档、无批准 Claim、产能不可用、被 Mandate 排除、无页面可用素材。
产品或判断输入变化时创建新评估，不能覆盖历史结果；50 产品验收以这些评估记录为唯一计数依据。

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
3. Supervisor 接收事件或周期 Timer，创建一个有截止条件的 `TeamRun`。
4. GrowthLead 将经营目标拆成结构化 `TeamWorkItem`；PortfolioStrategist 扫描 Mandate 允许的全部产品。
5. 确定性准备度检查排除不可推广产品。
6. Agent 为候选产品生成多个 `ProductMarketHypothesis` 和不可变 `AgentArtifact`。
7. 系统对产品市场层运行门槛与评分，把合格假设写入 `OpportunityBacklogItem`，保留理由、证据、未知和风险。
8. Temporal TeamRun 根据排序提出下一实验，确定性 application service 在 Mandate 内校验并创建
   `MarketExperiment`。
9. `AccountResearcher` 在 Mandate 内自主生成查询并调用获准 Search Provider，寻找企业与来源；独立
   `SourceVerifier` 使用 SourceFetch/官方登记/官网归属来源重新取证，确定性服务再计算企业主体、
   直接客户关系和渠道证据门。搜索摘要和发现 Agent 的结论不能直接成为验证事实；验证失败时系统在
   有界预算内换来源或换企业，只有异常才转人工。
10. 系统生成客户专属 Showra 页面与消息，通过 Claim 审计、发送准备度和策略决策。
11. 允许的旅程在 DRY_RUN 调用 `SimulationChannelProvider`；只有 LIVE 且通过准入时才可调用真实 Provider。
12. 系统接收送达、页面、回复、询价和退订事件，并执行最多一次跟进或 Handoff。
13. TeamRun 将游标、产物引用和下一唤醒时间写入 PostgreSQL 后结束；Supervisor 等待下一事件。
14. 实验达到样本、预算、时间或停止条件后进入评估。
15. `GraduationDecision` 决定 `PROMOTE | ITERATE | STOP | INCONCLUSIVE | REVIEW`。
16. `PROMOTE` 在同一执行模式内创建 `RAMPING` GrowthProgram；项目在原 Mandate 配额内持续创建执行批次。
17. Catalog、市场、渠道或业务结果变化时，项目可节流、暂停、失效或重新实验。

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
+ 已获同意的企业商务邮箱或 RFQ 指定响应入口
+ DFM 与量产降本
+ 上传图纸
```

每个字段都必须注明事实、推断、假设或未知，不能把行业相邻关系等同于直接采购关系。

### 4.3 实验不是终点

`MarketExperiment` 用于小样本验证，不承担长期获客。实验成功后通过 `GraduationDecision` 在同一
`ExecutionMode` 内转为 `GrowthProgram`；长期持续寻找企业、分批执行和监控风险由 GrowthProgram
负责。

DRY_RUN 中的 `PROMOTE` 证明团队能持续经营一套模拟 playbook，不证明真实市场有效。进入 LIVE
必须产生独立 `LiveAdmissionDecision`，创建新的 LIVE execution lineage，并重新运行小规模 LIVE
实验；模拟回复、询价、联系人、送达率和抑制记录不能伪装为真实结果迁移。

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
Organization
└─ CompanyGrowthTeam
   ├─ 业务面：GrowthMandate
   │          → ProductPromotionAssessment
   │          → ProductMarketHypothesis → OpportunityBacklogItem
   │          → MarketExperiment → GraduationDecision
   │          → GrowthProgram → AutopilotCampaign → ProspectJourney
   │
   └─ 运行面：TeamRuntimeBinding → TeamRun → TeamWorkItem → AgentArtifact
                                 ↑             ↓
                              TeamEvent     MemoryRecord
```

两条链路正交：业务对象描述“经营什么”，运行对象描述“团队如何在一次有界唤醒中推进它”。
`TeamRun` 不是 MarketExperiment，`TeamWorkItem` 不是 Campaign/Journey，`AgentArtifact` 也不是已批准
事实。`AutopilotCampaign` 仍是实验或正式项目的一次执行批次，不是系统根对象。

`CompanyGrowthSupervisorWorkflow` 是 Temporal 运行时协调器，不是领域聚合。`CompanyWorkspace` 是按
组织权限组装事实、业务对象、产物和记忆的 resolver/read model，不是一张万能 JSON 表。

### 6.2 公共运行字段

所有团队、运行、业务和支持实体都包含 `organization_id`。`CompanyGrowthTeam`、`CompanyWorkspace` 和
轻量 `PortfolioReadModel` 是跨运行模式的组织控制/索引读模型；`PortfolioSnapshot` 与
`ProductSnapshot` 必须为每个 execution mode 重新物化并固定版本，LIVE 不得复用 DRY_RUN/SANDBOX
快照行。所有 mode-bound 对象（Mandate、Portfolio/Product Snapshot、RuntimeBinding、TeamRun、
WorkItem、Artifact、Event、Memory、Hypothesis 及其下游）还必须包含：

```text
execution_mode: DRY_RUN | SANDBOX | LIVE
correlation_id
created_at
updated_at
```

其中由模拟场景产生或覆盖的对象再包含 `simulation=true` 与非空 `scenario_id`；LIVE 对象不得带
simulation override。`execution_mode` 创建后不可修改。DRY_RUN/SANDBOX 产物、记忆、互动和统计
不能合并进 LIVE 结果。

### 6.3 CompanyGrowthTeam

每个供应商组织最多一个非退休团队：

```text
id
organization_id unique
status
active_runtime_binding_id nullable
agent_roster_version
last_event_cursor
last_team_run_id nullable
last_progress_at nullable
next_wake_at nullable
pause_reason nullable
degraded_reason nullable
version
created_at
updated_at
```

团队是产品级长期主体，但不保存完整产品、市场假设、客户旅程或 Temporal history。
首个 Demo 每个团队跨所有模式最多一个非 STOPPED runtime binding；未来若允许并行模式，必须另行
扩展配额、UI 和隔离模型，不能靠移除唯一约束实现。

### 6.4 TeamRuntimeBinding

```text
id
organization_id
team_id
activation_epoch
execution_mode
scenario_id nullable
scenario_version nullable
scenario_content_hash nullable
execution_profile: RUNTIME_PROBE | OFFLINE_REPLAY | CONNECTED_AI | SANDBOX_CONTROLLED | LIVE_SHADOW | LIVE_CANARY | LIVE_ACTIVE
mandate_id
mandate_version
temporal_namespace
task_queue
workflow_id unique
latest_workflow_run_id nullable
generation
desired_state
observed_state
last_domain_revision
last_event_id nullable
last_heartbeat_at nullable
started_at nullable
stopped_at nullable
```

一个 activation epoch 内 Workflow ID 稳定，Continue-As-New 只改变 Run ID。终止后的 Workflow ID
不复用；重新激活创建新的 epoch 和 binding。API 不自行拼接或猜测 Workflow ID。
`latest_workflow_run_id` 只用于观察和对账；所有 command/Signal/Update 使用
`(temporal_namespace, workflow_id)` 且不附 run ID，以便自动跟随 Continue-As-New execution chain。

### 6.5 TeamRun

一次事件唤醒或周期扫描对应一个有界 TeamRun：

```text
id
organization_id
team_id
runtime_binding_id
trigger_type
trigger_event_id nullable
mandate_id
mandate_version
portfolio_snapshot_id nullable
input_cursor
limits
status
outcome
child_workflow_id
child_workflow_run_id nullable
usage
recovery_count
result_refs
error_code nullable
deadline_at
started_at nullable
completed_at nullable
```

`limits` 至少固定最大工作项、Agent turns、tool calls、并发 Agent、token/成本、截止时间和重试次数。

### 6.6 TeamWorkItem、AgentArtifact、TeamEvent 与 MemoryRecord

`TeamWorkItem` 是某个角色的一次结构化任务：

```text
id, organization_id, team_run_id, parent_work_item_id
assigned_role, work_type, subject_type, subject_id
input_refs, required_artifact_schema, idempotency_key
priority, status, attempt_count, max_attempts, not_before, deadline_at
agent_definition_version, prompt_version, model_snapshot, toolset_version
output_artifact_ids, error_code
```

`AgentArtifact` 是不可变、可校验的研究或建议产物：

```text
id, organization_id, team_run_id, work_item_id, producer_role
artifact_type, schema_version, structured_payload
source_refs, evidence_refs, epistemic_classification
model_snapshot, prompt_version, toolset_version, policy_version
status, reason_codes, content_hash
created_at
```

`ACCEPTED` 只表示产物通过 Schema 与领域校验，不表示它成为 Catalog 事实、批准 Claim 或外发许可。
不保存或要求模型暴露隐藏思维过程，只保存结论、证据、理由码和必要摘要。

企业研究 Artifact 必须分开保存 `discovery_source_receipts`、`verification_source_receipts`、
`discovery_artifact_ref`、`verification_artifact_ref` 与 `provenance_class`。同一个 Artifact/WorkItem
不得自我验证；模型摘要、不可复取 URL 和 `USER_ASSERTED` 输入不得充当 verification receipt，也不
能满足任何 `VERIFIED_*` 或发送 Gate。

一个 Artifact 可以被零次或多次应用；应用关系单独保存为不可变 `ArtifactApplication`：

```text
id, organization_id, artifact_id, application_type
target_entity_type, target_entity_id, target_version
application_service_version, policy_version, applied_at
```

`(artifact_id, application_type, target_entity_type, target_entity_id, target_version)` 唯一。Artifact 本身不
保存单个 `applied_entity` 指针，避免 TeamPlan、BacklogRanking 等产物应用到多个对象时丢失 lineage。

`TeamEvent` 是唤醒团队的标准事件信封，不替代 CatalogEvent、EngagementEvent 或 AuditEvent：

```text
id, organization_id, team_id, source_system, source_event_id
event_type, subject_type, subject_id, payload_ref
target_runtime_binding_id nullable, target_generation nullable
correlation_id, causation_id, occurred_at, received_at
status, processed_by_team_run_id nullable
```

`MemoryRecord` 是带治理的跨任务上下文：

```text
id, organization_id, team_id, scope_type, scope_id
memory_type, structured_value, epistemic_classification
source_refs, source_artifact_id nullable, business_outcome_ref nullable
status, confidence, valid_from, expires_at, supersedes_id nullable
created_by_role, version, created_at
```

模拟记忆必须携带 execution mode/scenario，不能进入 LIVE workspace。Catalog 事实继续通过
ProductSnapshot 获取，MemoryRecord 不复制或升级其真相等级。

外部回复、退订、投诉和 Catalog 变化是 team-scoped Event，可跨 activation epoch 持久化并由下一次
安全处理路径消费；控制命令、手动 wake 和运行内部事件必须固定 target binding/generation，陈旧事件
标记 REJECTED/DUPLICATE，不能推进新 epoch。

### 6.7 SimulationScenario

```text
id
organization_id
name
version
execution_mode: DRY_RUN | SANDBOX
execution_profile: OFFLINE_REPLAY | CONNECTED_AI | SANDBOX_CONTROLLED
seed
portfolio_manifest_ref
portfolio_manifest_hash
provider_fixture_versions
event_timeline_ref
clock_origin
duration_scale
expected_branch_codes
expected_decisions
content_hash
status
validated_at nullable
created_at
```

Scenario 在 VALIDATED 后不可变；任何产品 manifest、seed、fixture、事件时间轴或 profile 变化都创建新
版本。RuntimeBinding 固定保存 scenario ID/version/content hash/profile，TeamRun 通过 binding 继承，
不能在恢复或 Continue-As-New 后换 Scenario。

### 6.8 OpportunityBacklogItem

机会池是对现有 `ProductMarketHypothesis` 的调度投影，不新增第二套“市场机会”聚合：

```text
id
organization_id
team_id
hypothesis_id unique
priority
priority_reason_codes
blocked_reason_codes
next_review_at
last_team_run_id
updated_at
```

产品、市场、证据、未知和评分只存在于 Hypothesis；BacklogItem 只负责排序、阻塞和复核时间。

### 6.9 PortfolioSnapshot

```text
id
organization_id
catalog_cursor
product_index
indexed_product_count
content_hash
source_versions
created_at
```

### 6.10 ProductSnapshot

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

### 6.11 ProductPromotionAssessment

```text
id
organization_id
team_run_id
mandate_id
mandate_version
portfolio_snapshot_id
catalog_product_id
catalog_snapshot_id
catalog_snapshot_version
index_content_hash
product_snapshot_id nullable
assessment_version
gate_result_ids
status: READY | NOT_READY | REVIEW_REQUIRED
reason_codes
evidence_refs
source_artifact_ids
rule_bundle_version
content_hash
created_at
```

评估不可变；对同一 execution mode/scenario、PortfolioSnapshot、Catalog snapshot ref 和评估版本只能
有一条有效记录；索引硬失败可不绑定 ProductSnapshot，`READY/REVIEW_REQUIRED` 若没有完整快照必须
失败关闭。AI 可以提供带来源的结构化建议，最终状态由确定性准备度规则计算。

### 6.12 GrowthMandate

字段见第 2.2 节。它是组织级授权聚合根，所有实验、项目和发送必须引用具体 Mandate 版本。

### 6.13 ProductMarketHypothesis

```text
id
organization_id
mandate_id
mandate_version
portfolio_snapshot_id
product_snapshot_id
product_promotion_assessment_id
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
selection_rationale
confidence
status
version
supersedes_id nullable
stale_reason_codes
created_at
updated_at
```

### 6.14 MarketExperiment

```text
id
organization_id
mandate_id
mandate_version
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
paused_from_status nullable
created_at
updated_at
```

### 6.15 GraduationDecision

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
recommendation_artifact_id nullable
decided_by: RULE | HUMAN
decision_version
supersedes_id nullable
created_at
```

AI 只能通过 `recommendation_artifact_id` 提供结构化建议；最终决策由版本化确定性规则执行，人工只在
规则产出 `REVIEW`、Mandate 外扩或风险例外时作出有审计的决定，不能把 AI 建议直接写成最终决策。

### 6.16 GrowthProgram

```text
id
organization_id
mandate_id
mandate_version
source_experiment_id
hypothesis_id
validated_playbook
product_snapshot_id
program_budget_cap
daily_delivery_limit
max_active_campaigns
revalidation_rules
status
paused_from_status nullable
review_from_status nullable
started_at
last_validated_at
retired_at
statistics
created_at
updated_at
```

`validated_playbook` 固定保存产品、应用、行业、客户类型、地区、搜索策略、渠道、价值主张、页面模板、CTA、门槛和规则版本。

### 6.17 AutopilotCampaign

```text
id
organization_id
mandate_id
mandate_version
experiment_id nullable
growth_program_id nullable
product_snapshot_id
runtime_binding_id
activation_epoch
binding_generation
execution_plan
target_count
budget_cap
status
started_at
completed_at
statistics
```

必须且只能属于一个 MarketExperiment 或 GrowthProgram。

### 6.18 ProspectJourney

```text
id
organization_id
campaign_id
mandate_id
mandate_version
account_profile
account_type
evidence_refs
gate_result_ids
account_match_score
priority_band
risks
unknowns
channel_endpoint_ids
personalized_page_version_id nullable
message_version_ids
delivery_readiness
latest_policy_decision_id nullable
latest_delivery_attempt_id nullable
latest_engagement_event_id nullable
followup_schedule_id nullable
handoff_id nullable
outcome
status
created_at
updated_at
```

EvidenceObject、GateResult、ChannelEndpoint、页面、消息、策略决策、发送、互动、跟进与 Handoff 的独立
记录是业务真相；Journey 只保存外键和可重建摘要，不嵌入或复制这些对象的可变 JSON 状态。

### 6.19 LiveAdmissionDecision

`LiveAdmissionDecision` 是平台技术/合规准入，不替代 ORG_ADMIN 对真实经营范围和预算的 LIVE Mandate
授权：

```text
id
organization_id
team_id
candidate_playbook_ref
candidate_playbook_hash
scope_product_snapshot_ids
scope_product_content_hashes
scope_regions
scope_account_types
scope_channel
sender_identity_ref
live_mandate_id
live_mandate_version
provider_binding_versions
policy_bundle_version
input_revision
input_hash
shadow_team_run_id
shadow_result_hash
status
reason_codes
requested_by
requested_at
approved_by_platform nullable
approved_at nullable
valid_until nullable
revoked_by nullable
revoked_at nullable
invalidated_reason nullable
created_at
updated_at
```

Canary 只有在 `LiveAdmissionDecision=APPROVED` 且对应 LIVE Mandate 仍 ACTIVE 时才能启动。ORG_ADMIN
不能自批平台准入，平台合规角色也不能替组织授权产品、地区、预算或发送。ProductSnapshot/content
hash、认证、Provider binding、发信身份或 policy bundle 变化时自动 `INVALIDATED`，必须重新 Shadow
和审批。

### 6.20 支持实体

| 实体 | 用途 |
| --- | --- |
| `PortfolioReadModel` | Catalog 产品组合的只读投影 |
| `CompanyWorkspace` | 按组织权限解析团队可见事实、任务、产物、记忆和业务对象的读模型 |
| `ArtifactApplication` | AgentArtifact 经确定性服务应用到零至多个业务对象的不可变关系 |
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
| `AutomationStopLatch` | 回复、询价、拒绝、退订或投诉到达后立即阻止新的发送/跟进 claim |
| `FollowupSchedule` | 下一动作、间隔、次数和停止原因 |
| `Handoff` | 高价值机会和异常接管 |
| `AuditEvent` | 授权、状态、决策、覆盖和外部副作用审计 |

以下发送硬门和安全关键实体不能只作为 Journey 内的 JSON 字段：

```text
ChannelEndpoint
  id, organization_id, journey_id, provider_binding_version, endpoint_type
  normalized_endpoint, source_ref, authorization_basis, validation_version
  status: DISCOVERED | VALIDATING | VALID | INVALID | EXPIRED | REVOKED
  reason_codes, validated_at nullable, valid_until nullable, content_hash

PersonalizedPageVersion
  id, organization_id, journey_id, campaign_id, product_snapshot_id, template_version
  approved_claim_refs, content_ref, content_hash, public_access: false | controlled
  status: GENERATED | VALIDATING | READY | BLOCKED | DISABLED | EXPIRED | FAILED
  created_at, ready_at nullable, disabled_at nullable, expires_at

MessageVersion
  id, organization_id, journey_id, page_version_id, message_type, content_ref, content_hash
  approved_claim_refs, claim_audit_version, audit_reason_codes
  status: DRAFT | AUDITING | READY | BLOCKED | SUPERSEDED
  created_at, audited_at nullable

PolicyDecisionRecord
  id, organization_id, journey_id, decision: ALLOW | BLOCK | REVIEW | DEFER
  input_refs, input_hash, rule_bundle_version, reason_codes
  status: ACTIVE | INVALIDATED | EXPIRED, valid_until, created_at, invalidated_at nullable

DeliveryAttempt
  id, organization_id, journey_id, runtime_binding_id, activation_epoch, binding_generation
  channel_endpoint_id, provider_binding_version
  logical_operation_id, action_version, idempotency_key, authorization_fence
  provider_receipt_ref nullable
  status: PREPARED | SUBMITTED | SENT | DELIVERED | FAILED | UNKNOWN
  attempt_count, error_code nullable, prepared_at, submitted_at nullable, completed_at nullable

SuppressionEntry
  id, organization_id, execution_mode, scenario_id nullable
  normalized_account_key, channel_scope, source_event_id, reason_code
  permanence: PERMANENT | UNTIL, suppressed_until nullable
  status: ACTIVE | REVOKED, created_by, created_at, revoked_by nullable, revoked_at nullable

AutomationStopLatch
  id, organization_id, journey_id, normalized_account_key, source_event_id unique
  reason: REPLY | INQUIRY | SAMPLE_REQUEST | REJECTION | UNSUBSCRIBE | COMPLAINT
  status: ACTIVE, latched_at

FollowupSchedule
  id, organization_id, journey_id, policy_version, due_at
  max_followups, completed_followups, trigger_event_id nullable, stop_reason nullable
  status: SCHEDULED | DUE | EXECUTED | CANCELLED | EXPIRED

Handoff
  id, organization_id, subject_type, subject_id, journey_id nullable
  handoff_type, reason_codes, source_event_id nullable
  priority, status: OPEN | ACCEPTED | RESOLVED | CANCELLED
  assigned_to nullable, resolution_code nullable
  opened_at, accepted_at nullable, resolved_at nullable
```

`DeliveryAttempt(PREPARED)` 本身就是持久发送 intent，不再另设 DeliveryIntent 或 `intent_ref`。
`DeliveryAttempt.UNKNOWN` 表示 Provider 是否已接收不可确认，系统必须先 poll/query 或转人工，不能盲目
重发。明确退订、拒绝或投诉生成的 LIVE 永久抑制默认不可撤销；只有经授权的数据纠错流程可撤销并
审计。模拟抑制必须带 scenario，存储和查询均不能进入 LIVE。回复、退订、拒绝或投诉必须取消未执行
的 FollowupSchedule。

ChannelEndpoint 的来源、授权依据、Provider binding 或有效期变化即失效；必须重新验证并创建/更新
受审计版本。页面和消息在 READY 后内容不可变，任何事实或 Claim 变化创建新版本；已经发送的版本
保留，不能静默替换。PolicyDecisionRecord 是对固定 input hash 的不可变决策，任一 Mandate、团队/
binding、抑制、预算、频率、Claim、页面、消息、Provider 或 Admission 输入变化即 INVALIDATED；发送
临界点必须使用当时仍 ACTIVE 且未过期的记录重新判定。

### 6.21 企业自主发现与独立来源验证账本

企业发现和企业验证必须是两个独立、可审计的 WorkItem，不能由同一个 Agent 自证。为尽快交付 Pilot，
复用现有 LIVE Shadow 实体，不再建立一套平行候选聚合：

```text
AccountResearcher WorkItem
  → SearchRun / SearchPageReceipt / SearchCandidateObservation (UNVERIFIED)
  → SourceVerifier WorkItem: REFETCH_AND_VERIFY_ACCOUNT_SOURCES
  → SourceFetchAttempt / signed provider receipt
  → SourceEvidenceSnapshot
  → LegalEntityIdentity
  → BuyerSignalObservation（可空）
  → ShadowQualificationDecision
  → deterministic Journey admission
```

现有 `SearchCandidateObservation` 只保存 Search Provider 的候选线索、来源 locator、receipt 和 identity
hint，不是企业事实。需新增持久化 `SourceFetchAttempt`，冻结 reservation、provider binding、请求 hash、
attempt 状态、签名 receipt 与 settlement；成功 attempt 绑定 `SourceEvidenceSnapshot`，并替换当前
`fetch_receipt_verified=false` 的确定性排除规则。`SourceEvidenceSnapshot`、`LegalEntityIdentity` 和
`ShadowQualificationDecision` 继续作为来源、主体和确定性资格真相，不复制新实体。

`AccountResearcher` 在 Mandate 内自主生成查询并调用获准 Search Provider。`SourceVerifier` 只接收
candidate ref 与 opaque locator，必须独立执行二次搜索和 SourceFetch，优先复取官方登记、企业官网
归属页及获准权威来源；其 Artifact 只能包含 attempt/receipt/snapshot ref、hash、predicate proposal 和
reason code，不能直接创建 Journey、渠道、页面、发送或自行授予 `VERIFIED_*`。

法定主体和资格结论只能由确定性 application service 根据已验证 receipt 和固定证据门生成。关键门槛
`UNKNOWN` 必须为 `REVIEW`，失败为 `BLOCK`；只有确定性准入通过的候选可被幂等、单次地物化为
ProspectJourney。发现与验证 WorkItem 的 producer role 必须不同。浏览器和公共写 API 不得接收候选
企业、URL、证据正文或“验证通过”状态；用户/CRM 输入只能作为 `USER_ASSERTED_SEED` 进入同一验证
流程。

---

## 7. 状态机

### 7.1 CompanyGrowthTeam

```text
PROVISIONING → READY → ACTIVE ↔ PAUSED
ACTIVE → DEGRADED → ACTIVE | PAUSED
ACTIVE/PAUSED/DEGRADED → READY（最后一个 runtime binding STOPPED）
任意非终态 → RETIRED
```

- 团队状态表示是否接受新经营工作，不使用 `RUNNING`；执行中的状态属于 TeamRun。
- 激活同模式 Mandate 后才可从 READY/PAUSED 进入 ACTIVE。
- `/stop` 终止当前 activation epoch 后团队回到 READY，可由同模式 Active Mandate 创建新 epoch；
  `RETIRED` 才是团队永久终态。
- PAUSED/DEGRADED 仍接收、持久化并优先处理退订、投诉和明确回复等安全事件，但不创建新外部动作。

### 7.2 TeamRuntimeBinding

```text
PROVISIONED → STARTING → RUNNING
RUNNING → DRAINING → PAUSED
PAUSED → STARTING
STARTING/RUNNING/DRAINING → DEGRADED → STARTING | PAUSED
任意非终态 → STOPPING → STOPPED
```

- 上图是 `observed_state`；`desired_state` 只允许 `RUNNING | PAUSED | STOPPED`，表示控制命令目标，
  不再维护第三套重复 `status`。
- 普通 pause 先停止创建新 TeamRun，再让当前有界 child 安全结束；紧急停止可取消 child。
- STOPPED 为该 activation epoch 终态，重新启用创建新 binding，不复用旧 Workflow ID。
- `desired_state` 与 `observed_state` 分开保存，Temporal/API 短暂不可用时不伪造已完成状态。

### 7.3 TeamRun

```text
QUEUED → RUNNING → COMPLETED
QUEUED/RUNNING → CANCELLED
RUNNING → FAILED | TIMED_OUT
```

Worker 重启时 TeamRun 仍为 RUNNING。Slice 1 的 `recovery_count` 只记录专用 `RUNTIME_PROBE`
heartbeat recovery gate 已观察到的重试，不是任意 Activity 或 Worker 重启的通用计数；通用恢复指标
仍需由 Temporal history/可观测性提供。结果使用独立 outcome：

```text
NOOP | PROGRESSED | BLOCKED | HANDOFF_CREATED | DEGRADED
```

### 7.4 TeamWorkItem 与 AgentArtifact

```text
TeamWorkItem:
QUEUED → RUNNING → SUCCEEDED
RUNNING → RETRY_WAIT → QUEUED
QUEUED/RUNNING/RETRY_WAIT → FAILED | CANCELLED
QUEUED → SKIPPED

AgentArtifact.status:
PRODUCED → ACCEPTED | REJECTED
ACCEPTED → SUPERSEDED
```

AgentArtifact 被 ACCEPTED 后，仍需确定性应用服务才能创建或修改 Hypothesis、Experiment 等业务对象。

### 7.5 TeamEvent 与 MemoryRecord

```text
TeamEvent:
RECEIVED → ACCEPTED → PROCESSED
RECEIVED → DUPLICATE | REJECTED
ACCEPTED → DEAD_LETTER

MemoryRecord:
CANDIDATE → ACTIVE | REJECTED
ACTIVE → SUPERSEDED | INVALIDATED | EXPIRED
```

OpportunityBacklogItem 不新增业务状态，直接引用 Hypothesis 状态；它只记录优先级、阻塞原因和复核时间。

### 7.6 GrowthMandate

```text
DRAFT → ACTIVE ↔ PAUSED
ACTIVE/PAUSED → SUPERSEDED
ACTIVE/PAUSED → EXPIRED
ACTIVE/PAUSED → REVOKED
ACTIVE → EXHAUSTED
```

- 只有 `ACTIVE` Mandate 可创建新实验、项目批次、发送和跟进。
- `PAUSED` 保留外部回调处理，不产生新外部动作。
- 同一 team/execution mode 最多一个 ACTIVE Mandate。激活新版本必须在同一事务把旧 ACTIVE/PAUSED
  版本置为 `SUPERSEDED`、把旧 binding desired_state 置为 STOPPED，并暂停引用旧版本的非终态业务
  对象；兼容性复核后只能在新 activation epoch 创建新 Campaign，不能让旧 DeliveryAttempt 换绑。
- Mandate `PAUSED` 原子把当前 binding desired_state 置为 PAUSED，并暂停新业务动作；
  `REVOKED/EXPIRED/EXHAUSTED/SUPERSEDED` 置为 STOPPED。Team 在 binding 实际 STOPPED 后回 READY。
  回复、退订、投诉和回执仍由安全入口接收，但不得新发或跟进。
- `SUPERSEDED/REVOKED/EXPIRED/EXHAUSTED` 为终态；继续经营需新版本 Mandate。

### 7.7 ProductMarketHypothesis

```text
PROPOSED
  → ELIGIBLE
  → SELECTED
  → TESTING
  → VALIDATED

PROPOSED/ELIGIBLE/SELECTED → REJECTED
SELECTED → ELIGIBLE（实验创建前释放选择）
TESTING → ELIGIBLE（实验可安全重试）| INVALIDATED | INCONCLUSIVE
PROPOSED/ELIGIBLE/SELECTED/TESTING → REVIEW
REVIEW → PROPOSED | ELIGIBLE | REJECTED | STALE
PROPOSED/ELIGIBLE/SELECTED/TESTING/VALIDATED → STALE
```

- `ELIGIBLE` 需要产品准备度通过、市场硬门槛无失败且在 Mandate 内。
- Demo 同时只能有一个 `SELECTED/TESTING` 假设。
- 产品快照、认证、产能、Mandate 或市场基础变化可进入 `STALE`；STALE 为该假设版本终态，继续研究
  必须创建引用新输入版本的新 Hypothesis。
- Experiment 进入 REVIEW 时 Hypothesis 保持 TESTING；复核返回 EVALUATING 也保持 TESTING。只有结案
  事务联动 Hypothesis：PROMOTED→VALIDATED，ITERATING→INCONCLUSIVE 并新建版本，
  STOPPED→INVALIDATED，INCONCLUSIVE→INCONCLUSIVE。`FAILED/CANCELLED`
  只有在无外部副作用不确定性、输入仍有效且规则判定可重试时，才可将 TESTING 恢复为 ELIGIBLE；
  否则进入 INVALIDATED/INCONCLUSIVE/REVIEW，不能悬留在 TESTING。

### 7.8 MarketExperiment

```text
PLANNED → READY → RUNNING → EVALUATING
EVALUATING → PROMOTED | ITERATING | STOPPED | INCONCLUSIVE | REVIEW
READY/RUNNING/EVALUATING → PAUSED
PAUSED → READY | RUNNING | EVALUATING（恢复到 paused_from_status）
REVIEW → EVALUATING | PROMOTED | ITERATING | STOPPED | INCONCLUSIVE
非终态 → FAILED | CANCELLED
```

- `READY` 必须引用有效 Mandate、假设和固定预算。
- `PROMOTED` 必须存在 `GraduationDecision(PROMOTE)` 和新建 GrowthProgram。
- `REVIEW → PROMOTED` 只允许 graduation review 产生新的不可变 HUMAN GraduationDecision，且确定性
  门槛除 `allow_auto_promote` 外全部已满足；它与 GrowthProgram 创建及 REVIEW Handoff resolve 原子提交。
- `ITERATING` 创建新假设版本或新实验，不覆盖原实验。
- 页面访问率不能单独触发 `PROMOTED`。
- `PROMOTED` 创建的 GrowthProgram 必须与 Experiment 处于相同 ExecutionMode。

### 7.9 GrowthProgram

```text
RAMPING → ACTIVE ↔ THROTTLED
RAMPING/ACTIVE/THROTTLED → PAUSED
PAUSED → RAMPING | ACTIVE | THROTTLED（恢复到 paused_from_status）
RAMPING/ACTIVE/THROTTLED → REVIEW
REVIEW → RAMPING | ACTIVE | THROTTLED（恢复到 review_from_status）| INVALIDATED | RETIRED
任意非终态 → INVALIDATED | RETIRED
```

- 自动转正只能进入 `RAMPING`，使用 Mandate 既有额度。
- `ACTIVE` 可持续创建有限 AutopilotCampaign 批次。
- `THROTTLED` 表示预算、产能、渠道或风险接近上限。
- ProductSnapshot、认证、产能、投诉或业务结果变化触发复核。
- `INVALIDATED` 不再创建新批次；重新验证必须创建新实验。

### 7.10 AutopilotCampaign

```text
QUEUED → RUNNING → COMPLETED
RUNNING ↔ PAUSED
非终态 → FAILED | CANCELLED
```

### 7.11 ProspectJourney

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
已接管但未成交 → CLOSED_NOT_CONVERTED
拒绝、退订或投诉 → DO_NOT_CONTACT
```

恢复路径：

```text
REVIEW → SCREENING | EXCLUDED
DELIVERY_FAILED → CHANNEL_READY（仅一个获准备选渠道）| CLOSED_NO_RESPONSE
SENT/ENGAGED → HANDOFF（明确回复、询价或索样）
HANDOFF → CONVERTED | CLOSED_NOT_CONVERTED
```

`REVIEW/EXCLUDED/SUPPRESSED/DO_NOT_CONTACT` 不得发送。回复、退订、拒绝或投诉后停止自动跟进。
`CLOSED_NO_RESPONSE` 只用于始终未产生客户回复/询价的 Journey。Handoff 的解决路径按类型分离：

- `ACCOUNT_REVIEW | DATA_REVIEW | TECHNICAL_REVIEW | POLICY_REVIEW` 只能把 Journey 恢复到
  `SCREENING` 或结束为 `EXCLUDED`；
- `REPLY | INQUIRY | SAMPLE_REQUEST | SALES_OPPORTUNITY` 必须取消 FollowupSchedule，并把 Journey
  更新为 `CONVERTED` 或 `CLOSED_NOT_CONVERTED`；
- `GRADUATION_REVIEW` 不由 Journey 状态机处理。

Handoff `RESOLVED` 与对应对象转换必须在同一事务写入。不能把“客户已回复但未成交”记为无响应，
也不能把数据/技术审核的解决误记为成交结案。

### 7.12 LiveAdmissionDecision

```text
REQUESTED → EVALUATING → APPROVED | BLOCKED | REVIEW
REVIEW → EVALUATING | BLOCKED
APPROVED → EXPIRED | REVOKED | INVALIDATED
```

- `APPROVED` 只批准字段中固定 scope 的 Canary capability，不等于 Mandate 或实验 PROMOTE。
- ProductSnapshot/认证、Provider binding、sender identity、policy bundle 或 scope 变化自动 INVALIDATED。
- BLOCKED/EXPIRED/REVOKED/INVALIDATED 不得创建新 LIVE binding、Campaign 或发送；已收到的退订/回复
  仍需处理。

### 7.13 发送、跟进、抑制与接管

```text
ChannelEndpoint:
DISCOVERED → VALIDATING → VALID
DISCOVERED/VALIDATING → INVALID
VALID → EXPIRED | REVOKED

PersonalizedPageVersion:
GENERATED → VALIDATING → READY
GENERATED/VALIDATING → BLOCKED | FAILED
READY → DISABLED | EXPIRED

MessageVersion:
DRAFT → AUDITING → READY | BLOCKED
READY → SUPERSEDED

PolicyDecisionRecord:
ACTIVE → INVALIDATED | EXPIRED

DeliveryAttempt:
PREPARED → SUBMITTED → SENT → DELIVERED
SUBMITTED → UNKNOWN
PREPARED/SUBMITTED/SENT/UNKNOWN → FAILED
UNKNOWN → SENT | DELIVERED | FAILED（仅经 Provider 查询或人工对账）

FollowupSchedule:
SCHEDULED → DUE → EXECUTED
SCHEDULED/DUE → CANCELLED | EXPIRED

SuppressionEntry:
ACTIVE → REVOKED（仅授权数据纠错；明确退订/拒绝/投诉不得自动撤销）

Handoff:
OPEN → ACCEPTED → RESOLVED
OPEN/ACCEPTED → CANCELLED
```

DeliveryAttempt、FollowupSchedule 和 Handoff 的状态由确定性 application service 推进。Provider
回执、Webhook 和 Agent Artifact 都只是输入；它们不能直接覆盖状态。任何 ACTIVE SuppressionEntry
都在发送临界点优先于评分、策略建议和人工普通 override。

### 7.14 SimulationScenario

```text
DRAFT → VALIDATING → VALIDATED → ACTIVE → RETIRED
VALIDATING → VALIDATION_FAILED
VALIDATED/ACTIVE → INVALIDATED
```

只有重算 manifest/content hash 成功、Provider fixtures 与期望分支 Schema 有效的 Scenario 才能
ACTIVE。OFFLINE_REPLAY、CONNECTED_AI 和 SANDBOX_CONTROLLED start 必须绑定 ACTIVE Scenario 的
ID/version/hash/profile；不匹配时在创建 RuntimeBinding/TeamRun 前失败。RUNTIME_PROBE 不使用
Scenario。ACTIVE 后内容不可变；继续测试需创建新版本。

### 7.15 企业候选验证与准入

```text
SearchCandidateObservation:
  RECORDED（固定为 UNVERIFIED；用户/CRM 入口另标 USER_ASSERTED_SEED）

SourceVerifier WorkItem:
  QUEUED → RUNNING → SUCCEEDED
  RUNNING → RETRY_WAIT → QUEUED
  QUEUED/RUNNING/RETRY_WAIT → FAILED | CANCELLED

SourceFetchAttempt:
  RESERVED → IN_FLIGHT → SUCCEEDED | FAILED_RETRYABLE | FAILED_TERMINAL | AMBIGUOUS | EXPIRED

ShadowQualificationDecision:
  qualification_level: UNVERIFIED | VERIFIED_LEGAL_ENTITY | VERIFIED_DIRECT_ACCOUNT |
                       ACTIVE_BUYER_SIGNAL
  recommendation: CANARY_CANDIDATE | REVIEW | BLOCK
```

`SourceVerifier=SUCCEEDED` 只表示验证任务提交了满足 Schema 的来源集合，不等于允许发送；确定性服务
仍需解析 LegalEntityIdentity 并生成 ShadowQualificationDecision。来源失效、Mandate/ProductSnapshot/
Hypothesis、Provider binding 或 policy bundle 变化时，未物化结果必须失效。recommendation 不是
`CANARY_CANDIDATE` 或 qualification level 未达到当前 Campaign 硬门槛时，均不得创建可发送 Journey；
验证失败应在预算和重试上限内自动换源或换候选，只有数据冲突、连续耗尽或合规异常才进入人工接管。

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
- CompanyGrowthTeam 为 ACTIVE，且 Campaign 绑定的 activation epoch/generation 仍是当前允许运行的
  RuntimeBinding。

结果：`READY | NOT_READY | REVIEW_REQUIRED`。

`AutopilotPolicyEngine` 输出：

```text
ALLOW | BLOCK | REVIEW | DEFER
```

最终发送条件：

```text
ProductMarketHypothesis = TESTING/VALIDATED
AND AccountGateStatus = PASS
AND ChannelEndpoint = VALID
AND PersonalizedPage = READY
AND DeliveryReadiness = READY
AND PolicyDecision = ALLOW
AND GrowthMandate = ACTIVE
AND CompanyGrowthTeam = ACTIVE
AND CompanyGrowthTeam.active_runtime_binding_id = Campaign.runtime_binding_id
AND RuntimeBinding.desired_state = RUNNING
AND RuntimeBinding.observed_state = RUNNING
AND Campaign/DeliveryAttempt.activation_epoch 与 binding_generation 匹配当前 RuntimeBinding
AND Journey 无 ACTIVE AutomationStopLatch
AND Experiment/Program/Campaign 允许运行
AND ProviderRegistry 与 ExecutionMode 匹配
AND (LIVE 已通过 LiveAdmissionDecision，或 Provider 为 Simulation/Sandbox 实现)
→ 才能调用当前模式 ChannelProvider.send
```

---

## 9. AI 团队与确定性编排

### 9.1 技术模式

正式组合：

```text
Django API + PostgreSQL：业务真相、权限、策略、幂等和审计
Temporal：唯一长期业务编排器，负责 Workflow/Activity/Timer/Signal/恢复
PydanticAI：有界专业 Agent、类型化输入输出、模型与工具适配
Celery：Outbox 投递、对账、回填、清理和其他可重建短任务
```

PydanticAI/Temporal SDK 类型不得进入领域模型或公共 API。Celery 不运行 Agent、不持有公司团队生命
周期、不承担 72 小时 Timer/跟进，也不和 Temporal 重试同一业务步骤。

### 9.2 Supervisor 与有界 TeamRun

```text
CompanyGrowthSupervisorWorkflow
  → 等待类型化 Signal/Update 或确定性 Timer
  → 启动一个 CompanyGrowthTeamRunWorkflow child
  → child 在确定性 Workflow 中 await PydanticAI agent.run
  → TemporalDurability 将模型、Tool/MCP I/O 路由到 Activities
  → 其他 Activities 调用 Django application service 与 Provider
  → PostgreSQL 保存业务结果；应用自有 Workflow DTO 只保留引用和游标
  → PydanticAI 模型/工具 Activity payload 按专门上限、脱敏和加密策略进入 history
  → 安全时 Continue-As-New
```

Supervisor 不调用模型，不存完整组合、文档、客户资料或长期记忆。TeamRun 必须在固定
`max_work_items`、`max_agent_turns`、`max_tool_calls`、`max_parallel_agents`、token/cost cap、deadline
和有限重试内结束。一个团队可以跨日持续存在，但任一子运行都是有界的。

Workflow 内禁止 ORM、网络、文件、系统时间、环境变量分支、非确定性随机数和 Provider Client；
这些 I/O 全部位于 Activity。PydanticAI Agent 使用 `TemporalDurability`，`agent.run()` 的协调逻辑
位于 TeamRun Workflow，模型请求、工具调用和 MCP 通信由插件转为 Activity。Showra 应用自有的领域
Workflow/Activity payload 和 Agent deps 只传 JSON/Pydantic 安全的小型 DTO、不可变 ID、hash 和
version，大对象保存在 PostgreSQL 或对象存储；这项 ref-only 约束不描述 PydanticAI 内部模型/工具
Activity，其有界 messages、工具结果和模型响应会按上一流程图的专门策略进入 Temporal history。

### 9.3 固定 Agent 团队

| 角色 | 主要职责 | 典型结构化产物 |
| --- | --- | --- |
| `GrowthLead` | 解释 Mandate、拆分 TeamRun、选择下一工作、综合建议 | `TeamPlanArtifact`、`NextActionProposal` |
| `PortfolioStrategist` | 产品准备度候选、产品—市场假设、机会池排序 | `HypothesisProposal`、`BacklogRanking` |
| `MarketResearcher` | 市场、应用、产业链、地区与来源研究 | `MarketResearchArtifact` |
| `AccountResearcher` | 自主生成企业查询、调用 Search Provider、发现候选企业与不透明来源引用 | `AccountDiscoveryArtifact` |
| `SourceVerifier` | 独立复取原始来源，核验法定主体、官网归属、直接客户关系及证据冲突 | `SourceVerificationArtifact` |
| `ContentSpecialist` | 页面和消息草稿、批准 Claim 引用 | `PageDraftArtifact`、`MessageDraftArtifact` |
| `ExperimentManager` | 实验计划、停止条件、评估与转正建议 | `ExperimentPlanArtifact`、`GraduationProposal` |
| `EngagementAgent` | 行为解释、一次跟进与 Handoff 建议 | `FollowupProposal`、`HandoffProposal` |
| `RiskReviewer` | Claim、技术未知、合规、模式和风险审查 | `RiskReviewArtifact`、`ReasonCodes` |

角色名单和职责按 `agent_roster_version` 固定。目标 Demo roster 为九个角色；已经验收的 R4 八角色
DRY_RUN history 只作为旧版本编排证据，不满足独立来源验证的新验收门。Demo 不动态创建 Agent，
不允许 Agent 自由群聊或递归委派。角色 handoff 由 Workflow 根据 `TeamWorkItem` 和已验证 Artifact
显式安排。

`AccountResearcher` 与 `SourceVerifier` 必须职责分离：前者只能产出候选、查询和来源 locator；后者
不能把搜索摘要或前一 Agent 的判断原样采信，必须通过获准的 SourceFetch/登记/域名工具重新取得带
receipt 的原始来源。`SourceVerifier` 只能提出结构化 predicate 结论，不能自行授予
`VERIFIED_LEGAL_ENTITY`、`VERIFIED_DIRECT_ACCOUNT` 或发送许可；最终资格由确定性服务根据证据等级、
来源独立性、时效、冲突和完整性计算。

### 9.4 Portfolio Strategist 边界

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

### 9.5 协作、记忆与应用

- Agent 只读取 Workspace resolver 明确授予的引用，不直接查询任意组织数据。
- 一个 WorkItem 只产生符合指定 Schema 的 Artifact；验证失败进入有限重试或人工异常，不允许自由文本
  绕过 Schema。
- PydanticAI message history 仅用于一次有界调用或明确续跑；跨任务信息先转为 MemoryRecord。
- MemoryRecord 必须带来源、真相等级、适用范围、版本、有效期和执行模式；只保存业务结论与证据，
  不保存隐藏思维过程。
- Artifact 只有经确定性 application service 应用后才能创建业务对象，并为每个目标记录独立
  `ArtifactApplication`；一个产物可以零次或多次应用。
- 模型、Prompt、工具和策略版本固定到 TeamRun；重试不能静默换模型或业务语义。

### 9.6 AI 与确定性代码边界

AI 可以提出 Mandate 草案、假设、解释、内容和决策建议。确定性代码负责权限、组织隔离、状态转换、
硬门槛最终状态、分数计算、预算、频率、抑制、发送许可、实验并发、转正上限、执行模式、审计和
外部副作用。`ChannelProvider.send` 不能暴露为 Agent 可自由调用工具。

发送 Activity 的线性化点是 PostgreSQL 中 `DeliveryAttempt PREPARED → SUBMITTED` 的 claim 事务，
不是之后的网络调用。该事务对 team、active binding、Journey/account fence 和 Attempt 行加锁或 CAS，
比较 activation epoch/generation/domain revision，并重新校验 Mandate、Experiment/Program/Campaign、
Journey/Attempt、无 AutomationStopLatch/Suppression、预算/频率 reservation、Channel/Provider binding、
ExecutionMode/ProviderRegistry、Page/Message/Claim audit 版本、Policy input hash，以及 LIVE Admission。
校验、预算/频率预留、生成 authorization_fence 和 PREPARED→SUBMITTED 必须原子提交；网络调用不放在
数据库事务内，只携带该 fence 与幂等键。

pause/stop、Mandate 变化和 stop-latch 写入使用兼容的锁序/CAS 并递增相应 domain revision；它们先
提交时，作用范围内的后续 send claim 失败。若 send claim 先提交，该 Attempt 已是不可承诺撤回的
“在途”动作，但控制状态按作用域分别处理：

- pause：binding `RUNNING → DRAINING → PAUSED`，等待在途 Attempt 进入 SENT/UNKNOWN/FAILED；
- stop 或 Mandate 终态：binding 进入 `STOPPING → STOPPED`，取消未 claim 工作并等待在途 Attempt
  对账；不借用 PAUSED/DRAINING 表达终止；
- AutomationStopLatch：只阻断该 Journey/account 的新发送和跟进，binding 保持 RUNNING；已经
  SUBMITTED 的 Attempt 只做该 Journey 的局部 receipt/UNKNOWN 对账。

暂停/停止只保证在线性化点之后不再产生作用范围内的新 SUBMITTED claim，不虚假承诺撤回 Provider
已接收的请求。

### 9.7 PostgreSQL、Temporal 与事件投递

| 系统 | 真相职责 |
| --- | --- |
| Catalog API/DB | 产品事实、证据和批准 Claim |
| Growth PostgreSQL | 团队、Mandate、工作项、产物、记忆、业务对象、预算、抑制、intent/receipt、审计与幂等键 |
| Temporal History | 已接收命令、Activity/Child/Timer/重试与恢复位置，以及 PydanticAI durability 所需的有界模型/工具请求和响应 payload |
| Temporal Query/Search Attributes | 运维和对账索引，不是产品 API 真相 |
| Redis/Celery | 可重建投递和短任务状态，永不作为业务真相 |

每个入口只有一个领域应用 owner：

- 控制命令由 Django application service 在一个事务内写期望业务状态、command、outbox 和 AuditEvent；
- 普通 Catalog/Page Webhook 及不停止自动化的 Channel 事件只验签并写唯一 inbox，不同步推进实验/
  Journey；对应 Temporal Activity 以 event ID 幂等应用领域变化；
- 回复、询价、索样、拒绝、退订和投诉在验签后由 Webhook application service 使用发送相同的
  Journey/account fence，原子写唯一 inbox 与 ACTIVE AutomationStopLatch；拒绝/退订/投诉同时写
  SuppressionEntry。后续 Activity 创建完整 EngagementEvent/Handoff、取消计划和通知，但不重复创建
  latch/抑制；因此 Temporal 暂不可用时旧 follow-up 也无法取得新的 SUBMITTED claim；
- Celery dispatcher 只重试 inbox/outbox 到 Temporal 的命令传递和对账，不应用领域事件。

重复 Signal 通过 event/command ID 去重。PostgreSQL 与 Temporal 不做伪分布式事务，由
reconciliation job 比对 binding、generation、last_event 和 domain revision。冲突时 PostgreSQL
决定业务许可，Temporal 停止、重读或转人工，不能反向覆盖 PostgreSQL。

### 9.8 Continue-As-New、恢复与版本

- 只有长期 Supervisor 使用 Continue-As-New；有界 TeamRun 默认不使用。
- child 已终结、结果已落 PostgreSQL、活动 child 引用已清空且消息 handler 完成后，主 workflow 才
  可 Continue-As-New；Signal/Update handler 内禁止调用。
- checkpoint 只携带 schema version、generation、Mandate/Portfolio refs、pending event refs、去重
  cursor、next wake time 和小型计数。
- 每个外部写动作使用 `(organization_id, logical_operation_id, action_version)` 唯一键并按
  at-least-once 设计；Provider 不支持幂等或提交后查询时，不允许自动 LIVE 发送。
- Workflow/Activity/Agent/toolset 稳定名称不可随意修改；破坏性 Contract 新建版本并保留旧 Worker。
- Continue-As-New 边界自动切换 Worker 版本仍按预览能力对待，首期不得作为唯一升级路径。
- 首期有界 TeamRun 使用 `PINNED` Worker behavior；长期 Supervisor 使用 `AUTO_UPGRADE +
  workflow.patched()`。任何变化仍需 Replay，不能只依靠部署标签。
- CI 必须 Replay 代表性历史，覆盖 Signal、child、失败、重试和 Continue-As-New 的每个 Run；任何
  nondeterminism 阻断部署。
- 长耗时 Activity 使用 heartbeat 和明确 timeout。Temporal 是同一业务 Activity、副作用和业务 Timer
  的唯一 owner；模型客户端与 Provider SDK 不叠加隐式重试。Celery 可以幂等重试 outbox→Temporal
  传递和 reconciliation，但不得重做业务 Activity 或副作用。
- 生产升级策略、加密、history retention、删除 runbook、HA 与备份在 LIVE 准入前验收；本地沙箱
  通过不等于生产 Temporal 获准。

---

## 10. Provider 与系统架构

### 10.1 ExecutionMode 与 Provider Registry

```text
ExecutionMode = DRY_RUN | SANDBOX | LIVE

DRY_RUN → 独立 Temporal namespace/task queue/Worker → Simulation Provider Registry
SANDBOX → 独立 namespace/task queue/Worker/凭据 → 控制测试端点 Registry
LIVE    → 独立 namespace/task queue/Worker/凭据 → 已批准 LIVE Registry
```

- Workflow chain 启动后 execution mode 不可修改；Signal/Update 不提供升级模式的能力。
- DRY_RUN Worker 不加载 LIVE Provider 凭据或实现；请求缺失/不匹配 Provider 时 fail closed。
- `OFFLINE_REPLAY` 剖面使用 TestModel/FunctionModel 和固定 Scenario，可在 `--network none` 运行。
- `CONNECTED_AI` 剖面只允许访问批准 AI Gateway；Search/Page/Channel/Event 仍是模拟 Provider。
- `RUNTIME_PROBE` 只用于 Slice 1 控制平面：scenario 必须为空，只能运行 allowlisted RuntimeProbe
  Workflow/TestModel，不能注册 Portfolio、Search/Page/Channel/Event Provider，不能创建市场/Journey
  对象或客户副作用，也不计入 DRY_RUN 业务验收。
- 模拟 Provider 的输出结构、失败、延迟和幂等语义应与正式 Contract 等价，但对象始终标记
  `simulation=true`、`scenario_id`，页面不可公开、消息不离开内部账本。
- 控制台必须显著显示 DRY_RUN/SANDBOX/LIVE，不允许“对 Agent 像真实”演变为“对人隐藏模拟”。

最小隔离矩阵：

| 边界 | DRY_RUN | SANDBOX | LIVE |
| --- | --- | --- | --- |
| Temporal | 独立 namespace、task queue、Worker 身份 | 独立测试 namespace/Worker | 独立生产 namespace/Worker |
| PostgreSQL | mode-scoped DB role + RLS/分区或独立 schema；不能读 LIVE 行 | 独立 role/分区 | LIVE role/分区；不能读模拟 Artifact/Memory |
| 对象/页面存储 | 独立 bucket/prefix + IAM，预览永不公开 | 测试 bucket/域名 | 生产 bucket/域名 |
| Secret | 只有模拟 Provider 与可选 AI Gateway 凭据 | 只有测试端点凭据 | 只有已批准 LIVE Provider 凭据 |
| 日志/追踪 | 独立 mode index/sink，simulation 标签必填 | 测试 index | 生产 index 与敏感字段策略 |
| 网络 | OFFLINE_REPLAY 无网络；CONNECTED_AI 仅 Gateway allowlist | 仅测试端点 allowlist | 仅已批准 Provider allowlist |
| Provider Registry | Simulation only | controlled test only | approved LIVE only |

共享同一个 PostgreSQL 集群不等于共享权限；Worker 必须使用 mode-scoped 身份。跨 mode 数据只允许
控制面生成版本化 `LiveAdmissionDecision` 候选 playbook，Worker 不得直接跨分区读取。数据库角色/
RLS、对象存储 IAM、Secret、日志和网络负向测试全部通过前，只能称“隔离设计已定义”，不能称三模式
物理隔离已经实现。

### 10.2 SearchProvider

```python
class SearchProvider(Protocol):
    def capabilities(self) -> SearchCapabilities: ...
    def search(self, query: AccountSearchQuery) -> SearchResultPage: ...

class SourceFetchProvider(Protocol):
    def capabilities(self) -> SourceFetchCapabilities: ...
    def fetch(self, locator: OpaqueSourceLocator) -> SourceDocument: ...
    def verify_receipt(self, document: SourceDocument) -> bool: ...
```

必须声明支持的执行模式、来源、数据许可、地区、语言、费用、速率、可保存字段、保留期限和禁止
用途。Search 与 SourceFetch 必须是分离的执行与证据能力：Search 只产生待验证 locator，SourceFetch
重新获取来源并签发 receipt；浏览器和用户不得提交任意 URL 或证据正文。首个 Demo 的 DRY_RUN 注册
对应 Simulation Provider；真实公开页 Provider 由平台完成后台准入后即可在受控 LIVE 只读路径接入，
不要求甲方选择 Provider 或等待完整三 Worker 基础设施。

### 10.3 ChannelProvider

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

Provider 必须声明支持的执行模式、自动发送、官方/授权接口、登录或验证码、送达、回复、退订、每日
限制、地区、费用和数据保留能力。首个 Demo 使用 `SimulationChannelProvider`。LIVE 电子邮件或消息
渠道还必须声明同意/合法依据的表达能力，并在发送临界点绑定可核验 `ConsentReceipt` 或有效的主动
采购请求；“官网公开企业邮箱”本身不构成接收商业推广的明确同意。

`ConsentReceipt` 至少冻结：目标企业/渠道、取得方式、允许用途、发送主体、取得时间、证据引用与
hash、有效期、撤回/失效状态、规则与司法辖区版本。中国市场首版只有以下路径可以形成发送候选：

- 对未过期 RFQ、招标或供应商招募按公告指定方式响应；
- 客户主动提交的询价、索样或其他入站线索；
- 具有可复取明确同意凭证的企业渠道；
- 授权商业数据合同明确覆盖该主体、用途与发送方式的渠道。

互联网自动收集到的公开邮箱、个人手机号/邮箱、需要登录或验证码的联系方式均不能生成
`ConsentReceipt`；Policy 必须 `BLOCK`。相关依据以工信部《互联网电子邮件服务管理办法》及其政策
解释为最低基线，进入 Canary 前还需按目标司法辖区进行专业合规复核。

每个企业只选一个首选渠道；失败后最多一个允许的备选渠道。

### 10.4 ShowraPageProvider

```python
class ShowraPageProvider(Protocol):
    def capabilities(self) -> PageCapabilities: ...
    def create(self, request: PageCreateRequest) -> PageVersionResult: ...
    def publish(self, page_version_id: str) -> PublishedPage: ...
    def validate(self, page_id: str) -> PageValidationResult: ...
    def disable(self, page_id: str, reason: str) -> None: ...
    def handle_webhook(self, payload) -> PageEvent: ...
```

Demo 使用一个页面模板。DRY_RUN 只创建不可公开的内部预览版本；页面版本、Token 摘要、过期、停用
和事件均可追溯。

### 10.5 Simulation Provider

行为事件与逻辑时间同样使用正式契约；它们不是测试脚本可直接写业务表的捷径：

```python
class EventProvider(Protocol):
    def capabilities(self) -> EventCapabilities: ...
    def next_events(self, cursor: EventCursor, *, limit: int) -> EventPage: ...
    def acknowledge(self, event_id: str, idempotency_key: str) -> EventAck: ...
    def replay(self, event_id: str) -> ProviderEvent: ...

class ClockMapper(Protocol):
    def now(self) -> datetime: ...
    def map_duration(self, logical_duration: timedelta) -> timedelta: ...
```

`ProviderEvent` 必须带稳定 provider event ID、发生时间、subject ref、事件类型、payload schema version
和 content hash；EventProvider 声明模式、来源、可重放性、游标、保留期与事件类型。`ClockMapper`
只把冻结的逻辑时间映射为 Workflow Timer duration，不 sleep、不执行任务、不写状态。所有实现均使用
strict schema、稳定错误分类和显式 capabilities；cursor/event replay 与 acknowledge 必须幂等。

```text
SimulationSearchProvider   固定或种子化企业、来源、渠道与失败
SimulationShowraPageProvider  生成不可公开预览和版本记录
SimulationChannelProvider  写准备/发送/送达/退信/回复幂等账本，不连接渠道
SimulationEventProvider    按 Scenario 产生访问、询价、退订等可复现事件
SimulationClock            冻结场景时点并计算缩放后的 duration；Timer/wait 仍只由 Temporal 执行
```

SimulationClock 不 sleep、不调度任务，也不成为第二个 scheduler。Simulation Scenario 必须冻结随机
种子、产品清单及版本、企业/事件 fixture、时间轴、预期分支和 content hash。模拟补充的 MOQ、产能、
地区、认证边界和批准 Claim 以 `SIMULATION_OVERRIDE` 单独保存，不写回 Catalog，也不能进入 LIVE
workspace。

Slice 3 固定场景 `sintera-slice3-journey-v1` 使用 seed `2026080603`、逻辑时钟起点
`2026-08-06T09:00:00+08:00`、页面模板 `sintera-pm-dfm-v1`，固定 8 个企业分支：6 个通过并模拟
送达、1 个技术门槛 FAIL→EXCLUDED、1 个关键门槛 UNKNOWN→REVIEW。6 个通过者中必须覆盖：72 小时
未访问后仅跟进一次、询价接管、规格深度行为但不立即追发、退订并抑制、普通送达/浅访问等待、索样
接管。通过阈值固定为 8 个唯一 Journey、6 个逻辑发送回执、1 次跟进、至少 2 个销售型 Handoff、
1 个 Scenario 内抑制、客户侧外部副作用 0；这些模拟结果不得作为真实市场证据。

### 10.6 Production-equivalent Conformance

DRY_RUN、SANDBOX 与 LIVE 必须复用同一套 Django application service、领域状态机、Claim 审计、
DeliveryReadiness、AutopilotPolicyEngine、预算/频率/抑制、intent/receipt 幂等账本、inbox/outbox、
审计和 Workflow 分支。允许变化的只有：

```text
Provider binding/credentials
Simulation Scenario 输入
Clock duration mapper
显式 ExecutionMode 护栏
```

每个 Search/Page/Channel/Event Provider 必须通过同一 Contract/Conformance Suite，覆盖 capabilities、
Schema、错误分类、timeout、幂等、prepare/send/poll/webhook 和事件重放。Simulation Provider 不得调用
DRY_RUN 专用快捷业务 service，也不得跳过页面、Claim、Policy、预算、抑制或 intent/receipt。只有
Provider/Clock 被替换而业务轨迹等价，才可称 production-equivalent。

### 10.7 后端模块建议

```text
services/growth_api/
├── organizations/
├── teams/
├── team_runtime/
├── work_items/
├── artifacts/
├── memory/
├── simulation/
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
├── temporal/
├── ai_gateway/
└── audit/
```

MVP 控制面为 Django 模块化单体；Temporal Growth Worker 是独立进程/部署单元。写操作和状态机放
`services.py`，复杂读取放 `selectors.py`，Provider 和 Agent Runner 契约独立，View/Serializer 与
Workflow 不承载领域规则。正式代码不得导入 `experiments/growth_agent_sandbox`。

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
CompanyGrowthTeam/TeamRun
ExecutionMode/Scenario
```

页面固定模块：供应商身份、场景说明、推荐产品、技术事实与证据、供货能力、适配边界、待确认问题、规格入口和 CTA。

### 11.2 页面规则

- 只使用批准产品事实；
- 企业判断使用“可能适配”“建议验证”等表述；
- 无直接证据不得声称客户正在采购；
- 页面绑定企业、产品快照、实验/项目和 Campaign；
- 页面绑定 execution mode 与 scenario；DRY_RUN 页面只能形成不可公开预览；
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
- 拒绝、退订、投诉：立即停止并在同 execution mode 跨实验/项目抑制；LIVE 抑制永久有效，模拟抑制
  不得污染 LIVE 名单。

Demo 不实现自动双向对话。

---

## 12. API

统一前缀：`/api/v1/growth/`。

### 12.1 CompanyGrowthTeam 控制面

```text
GET  /company-growth-teams/current
GET  /company-growth-teams/current/runtime
POST /company-growth-teams/current/start
POST /company-growth-teams/current/pause
POST /company-growth-teams/current/resume
POST /company-growth-teams/current/stop
POST /company-growth-teams/current/wake
GET  /company-growth-teams/current/timeline
GET  /commands/{id}
```

团队在组织创建 Growth 能力时幂等 provision，正常用户不创建多个团队。`start` 只接受同模式
ACTIVE Mandate，并为新的 activation epoch 创建 runtime binding；UI 默认通过 Mandate 的
`authorize-and-start` 一次完成。`wake` 只写类型化 `MANUAL_WAKE` TeamEvent，不能指定产品、客户、
扩大预算或切换到 LIVE。`stop` 终止当前 binding 并把团队恢复为 READY，不等于永久 RETIRED。
`GET /commands/{id}` 返回持久 command 的投递、应用、失败和期望/观察状态，前端不通过猜测 Temporal
状态判断命令成功。

DRY_RUN 的 OFFLINE_REPLAY/CONNECTED_AI 与 SANDBOX_CONTROLLED `start` 必须重算并核对 ACTIVE
SimulationScenario 的 ID/version/content hash 和 execution profile；LIVE start 必须拒绝任何 scenario。
Slice 1 的 `RUNTIME_PROBE` 是唯一例外：scenario 必须为空，并通过独立 capability allowlist 禁止所有
业务 Provider/对象。READY 且无 active binding 时调用 `wake` 返回 `GROWTH_TEAM_NOT_RUNNING`，不会
隐式创建 binding；应使用 `authorize-and-start`。

### 12.2 TeamRun、工作项、产物与记忆

```text
GET  /team-runs
GET  /team-runs/{id}
GET  /team-runs/{id}/timeline
POST /team-runs/{id}/cancel

GET  /team-runs/{id}/work-items
GET  /team-work-items/{id}
GET  /team-work-items/{id}/artifacts
GET  /agent-artifacts/{id}
GET  /agent-artifacts/{id}/lineage

GET  /team-events
GET  /team-events/{id}
GET  /team-memory-records
GET  /team-memory-records/{id}
POST /team-memory-records/{id}/invalidate
```

不提供通用公共 `POST /team-events`、`POST /team-work-items`、自由文本 `POST /memory` 或“让 Agent
执行任意 Prompt”接口。事件只能来自版本化 Webhook、内部调度、状态转换和受限 `wake`。

### 12.3 Simulation Scenario

```text
GET  /simulation-scenarios
GET  /simulation-scenarios/{id}
POST /simulation-scenarios/{id}/validate
POST /simulation-scenarios/{id}/activate
POST /simulation-scenarios/{id}/retire
GET  /simulation-scenarios/{id}/team-runs
GET  /simulation-scenarios/{id}/evidence
```

Scenario 定义与团队运行控制分离；启动/暂停/恢复/停止走团队控制面。不存在“把该 Scenario 切换为
LIVE”的接口。

### 12.4 Portfolio

```text
GET /portfolio-snapshots
GET /portfolio-snapshots/{id}
GET /product-snapshots/{id}
GET /product-promotion-assessments
GET /product-promotion-assessments/{id}
POST /portfolio/reconcile
POST /webhooks/catalog-events
```

### 12.5 GrowthMandate

```text
POST /growth-mandates
GET  /growth-mandates
GET  /growth-mandates/{id}
PATCH /growth-mandates/{id}
POST /growth-mandates/{id}/versions
POST /growth-mandates/{id}/activate
POST /growth-mandates/{id}/authorize-and-start
POST /growth-mandates/{id}/pause
POST /growth-mandates/{id}/resume
POST /growth-mandates/{id}/revoke
```

`authorize-and-start` 是 UI 默认的一次性动作：原子校验授权快照并通过 outbox 启动指定模式的团队
runtime。它不能从 DRY_RUN 推导 LIVE 授权。`PATCH` 只允许修改 DRAFT；已激活 Mandate 的任何变化
必须通过 `/versions` 创建引用 `supersedes_id` 的新 DRAFT，重新确认后才能激活。

### 12.6 机会池与产品市场假设

```text
GET /opportunity-backlog
GET /product-market-hypotheses
GET /product-market-hypotheses/{id}
GET /product-market-hypotheses/{id}/evidence
```

机会池返回 Hypothesis 引用与调度字段，不复制完整市场对象。

### 12.7 市场实验与 GrowthProgram

```text
GET  /market-experiments
GET  /market-experiments/{id}
GET  /market-experiments/{id}/campaigns
POST /market-experiments/{id}/pause
POST /market-experiments/{id}/resume
POST /market-experiments/{id}/cancel
GET  /market-experiments/{id}/graduation-decision
POST /market-experiments/{id}/graduation-review
GET  /growth-programs
GET  /growth-programs/{id}
POST /growth-programs/{id}/pause
POST /growth-programs/{id}/resume
POST /growth-programs/{id}/retire
GET  /growth-programs/{id}/campaigns
GET  /autopilot-campaigns
GET  /autopilot-campaigns/{id}
GET  /autopilot-campaigns/{id}/journeys
```

实验由 TeamRun 在 Active Mandate 内提出、由确定性服务创建；正常用户路径不提供“选择假设并启动
实验”。GrowthProgram 与来源 Experiment 必须处于相同 ExecutionMode。

`graduation-review` 只接受现有 REVIEW Handoff、预期 GraduationDecision 版本和
`PROMOTE | ITERATE | STOP | INCONCLUSIVE`。PROMOTE 时服务端必须重跑全部不可覆盖门槛；只有结果为
`PROMOTABLE_REQUIRES_AUTHORIZATION` 才创建 superseding HUMAN GraduationDecision，并原子创建同模式
RAMPING Program/解决 Handoff。样本不足、风险或技术门槛失败返回 409，人工不能强行转正。
`graduation-review` 是 `GRADUATION_REVIEW` Handoff 的唯一业务状态 owner；通用
`POST /handoffs/{id}/resolve` 遇到该类型必须返回 409 并指向专用命令，不能直接改变 Experiment、
GraduationDecision 或 GrowthProgram。

### 12.8 ProspectJourney

```text
GET /prospect-journeys
GET /prospect-journeys/{id}
GET /prospect-journeys/{id}/timeline
POST /prospect-journeys/{id}/review
POST /prospect-journeys/{id}/override
```

正常路径不提供逐企业批准。`review` 的唯一语义是“请求人工审核”：幂等创建以 Journey 为 subject 的
Handoff 并进入 REVIEW；审核结果统一通过 `/handoffs/{id}/resolve` 提交。`override` 是另一个受限的
显式策略覆盖命令，必须带 reason、预期 Journey version 和允许的目标动作；它不能覆盖退订/投诉、
组织隔离、execution mode、预算、未批准 Claim 或平台 LiveAdmission。

### 12.9 Handoff、LIVE 准入与 Webhook

```text
GET  /handoffs
GET  /handoffs/{id}
POST /handoffs/{id}/accept
POST /handoffs/{id}/resolve

GET  /suppressions
POST /suppressions
POST /suppressions/{id}/revoke

GET  /live-admission-decisions
GET  /live-admission-decisions/{id}
POST /live-admission-requests
POST /live-admission-decisions/{id}/approve
POST /live-admission-decisions/{id}/request-changes
POST /live-admission-decisions/{id}/resubmit
POST /live-admission-decisions/{id}/block
POST /live-admission-decisions/{id}/revoke

POST /webhooks/showra-events
POST /webhooks/channel-events
```

Webhook 必须验签、校验时间窗、使用事件 ID 幂等，并优先处理回复、退订和投诉。

`POST /suppressions` 用于人工录入明确拒绝、退订或合规禁止；`revoke` 只允许 ORG_ADMIN 处理经审计的
数据纠错，不能撤销仍有效的法律/合规禁止，也不能把 DRY_RUN 抑制迁移或改写为 LIVE。

ORG_ADMIN 只能创建 request 并单独激活 LIVE Mandate；只有 `PLATFORM_COMPLIANCE` 可 approve/block/
revoke 平台准入。两项授权同时有效时才可创建受控 LIVE pilot，任何一方都不能修改 DRY_RUN/
SANDBOX 记录的 execution mode。

`request-changes` 由 PLATFORM_COMPLIANCE 将 EVALUATING 置为 REVIEW 并生成说明；ORG_ADMIN 补充固定
scope 资料后用 `resubmit` 创建新 input hash 并回到 EVALUATING。Experiment、GrowthProgram、
Hypothesis 和 Journey 的 REVIEW 都必须对应一个以该对象为 subject 的 Handoff；`resolve` 接受对象
状态机允许的结构化 resolution action，并在同一事务写 Handoff 结果与对象状态，禁止自由状态名。
其中 `GRADUATION_REVIEW` 必须走 `/market-experiments/{id}/graduation-review`；通用 resolve 不拥有
实验转正状态。

### 12.10 命令与错误结构

所有 POST 命令必须接受 `Idempotency-Key`，先写 PostgreSQL command/audit/outbox，再异步驱动
Temporal；异步命令返回 `202 + command_id + expected_state`。列表和详情默认读取 PostgreSQL 投影，
不为每行 Query Temporal。控制台健康与对账可以读取 runtime binding 的观察状态。

所有 DRAFT `PATCH` 还必须接受 `If-Match`/版本号，冲突返回 `409`，不得后写覆盖。列表接口统一支持
`execution_mode`、`status`、分页游标，并按资源支持 `experiment_id`、`growth_program_id`、
`campaign_id`、`journey_id` 等父级过滤；过滤不能绕过 organization scope。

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

- 当前 CompanyGrowthTeam 状态，以及 Active Mandate/RuntimeBinding 的 execution mode；团队本身不持有
  可切换的 mode；
- 平台默认 + AI 生成的 Mandate 草案，以及必须由工厂确认的少量真实商业边界；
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
- DRY_RUN Scenario 与 `OFFLINE_REPLAY/CONNECTED_AI` 剖面；
- “授权并启动 AI 营销团队”，以及作用于当前 binding 的“暂停运行”“恢复运行”“结束本次运行”；
  Mandate 的业务暂停/撤销单独显示，不能与 runtime stop 混为一项。

Showra 提供默认值、AI 建议和业务语言解释，不要求用户从空白开始配置，也不要求选择 Provider、
评分权重、Agent 参数、Temporal 或算法参数。execution mode 必须显著显示；LIVE 外发需要独立 Campaign
准入确认，公开企业网页只读研究不要求甲方逐来源确认。

### 13.2 AI 经营看板

显示：

```text
扫描了哪些产品
哪些产品准备度不足
RuntimeBinding observed state/health、activation epoch、generation 和最后进展时间（不创造第三套 Supervisor 状态）
当前/最近 TeamRun、触发事件、预算、恢复次数和 outcome
Agent 角色、工作项、结构化产物、版本和 lineage
机会池优先级、阻塞原因和下次复核时间
生成了哪些产品市场假设
为什么选择当前实验
正在运行的实验与正式 GrowthProgram
为什么继续、迭代、停止或转正
发现、排除、渠道有效、页面、发送、访问和回复数量
预算消耗和剩余额度
风险与人工参与
DRY_RUN scenario、模拟时间和客户侧外部副作用计数
```

必须能展开查看假设的产品、应用、行业、客户类型、地区、渠道、价值主张、CTA、证据、未知和评分解释。
默认读 PostgreSQL 投影；Temporal 不可用时显示“运行状态暂不可确认”，不能把期望状态伪装成已完成。

### 13.3 热机会与异常

组织侧页面只突出需要供应商处理的客户机会和业务例外：

- 客户回复；
- 询价和索样；
- 报价、图纸和技术问题；
- 产品、认证或产能数据不足；
- 进入新国家或高风险行业请求；
- 预算扩展请求；
- 渠道、退订、投诉和合规异常。

TeamRun 超时/失败、dead letter、PostgreSQL/Temporal 漂移、Worker 降级、模式不匹配、DRY_RUN 加载
LIVE Provider 或外部副作用计数非零属于平台运行事件：组织侧最多显示脱敏的“服务降级/已停止”横幅，
详细诊断只进入受限平台运维控制台和告警系统，不混入客户 Handoff，也不向 ORG_ADMIN/OPERATOR 暴露
Temporal、凭据或基础设施细节。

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
| 启动/停止团队或发起 LIVE 准入 | 允许 | 不允许 |
| 暂停/恢复团队、取消当前 TeamRun | 允许 | 允许 |
| 查看 WorkItem、Artifact、Event 和 Memory lineage | 允许 | 允许 |
| 失效错误 MemoryRecord | 允许 | 预授权范围 |
| 查看 Portfolio、假设、实验和项目 | 允许 | 允许 |
| 暂停实验或项目 | 允许 | 允许 |
| 增加预算、国家或渠道 | 允许，需新 Mandate 版本 | 不允许 |
| 接受和解决 Handoff | 允许 | 允许 |
| 覆盖策略 | 允许的有限范围 | 仅预授权范围 |
| 管理永久抑制 | 允许 | 可新增明确退订/拒绝 |

`PLATFORM_COMPLIANCE` 是平台运维/合规角色，不属于供应商 Membership。它只可审核、批准、阻断或
撤销版本化 LiveAdmissionDecision，并查看最小必要 Shadow/Provider/策略证据；不能激活组织 Mandate、
增加预算、选择客户或操作 ProspectJourney。LIVE Canary 必须同时具备平台 APPROVED 与 ORG_ADMIN
激活的同版本 LIVE Mandate。

### 14.2 必须审计

- CompanyGrowthTeam provision、激活 epoch、start/pause/resume/stop 和手动 wake；
- runtime binding、Temporal command 投递、Signal/Update、Continue-As-New、child 取消、恢复和对账；
- TeamRun、TeamWorkItem、AgentArtifact 验证/应用、TeamEvent 去重/dead letter 和 MemoryRecord 生命周期；
- Portfolio 对账、Catalog 事件接受、去重和乱序处理；
- Mandate 创建、激活、暂停、修改、撤销和过期；
- 产品准备度、假设生成、选择和淘汰；
- 实验创建、预算、停止条件和状态转换；
- GraduationDecision 和 GrowthProgram 转正、节流、失效与退休；
- LiveAdmission request、Shadow 证据、平台 approve/block/revoke/expire/invalidate 和关联 LIVE Mandate；
- 门槛、评分、发送准备度和策略决策；
- 页面、消息、发送、重试和备选渠道；
- Webhook、跟进、回复、退订、投诉和抑制；
- Handoff 和人工覆盖；
- Provider、Prompt、规则和模型版本切换。

`TeamEvent` 记录团队看到的类型化刺激，业务事件记录 Catalog/Engagement 等领域事实，`AuditEvent`
记录谁在何时执行了什么命令和状态变化。三者可以通过 correlation/causation ID 关联，但不能互相替代。

### 14.3 禁止行为

- 绕过登录、验证码、访问控制、反爬或平台限制；
- 抓取非公开个人联系方式；
- 无 Mandate 或超出 Mandate 发送；
- 通过 Signal、人工覆盖或修改数据库把 DRY_RUN/SANDBOX 原地升级为 LIVE；
- ORG_ADMIN 自批平台 LiveAdmission，或平台角色替组织激活 Mandate/预算；
- DRY_RUN Worker 加载 LIVE 凭据、LIVE Provider 或公开页面发布能力；
- 将模拟回复、询价、联系人、抑制或转化统计作为真实业务证据；
- 隐藏发送者身份或缺少退出方式；
- 退订、拒绝、投诉后再次发送；
- 将扩产、招聘、页面访问等表述为采购事实；
- 使用无来源 Claim 或未经确认的价格、认证、交期和技术承诺；
- 仅因页面访问、打开率或综合分数增加预算或转正。

---

## 15. 指标、资源与转正

### 15.1 北极星指标

> 每人工小时产生的有效客户互动数。

北极星只使用来源可验证、`execution_mode=LIVE` 且确由目标企业产生的
`QualifiedBusinessOutcome`：

```text
REPLY_RECEIVED
INQUIRY_SUBMITTED
SAMPLE_REQUESTED
TECHNICAL_DISCUSSION_REQUESTED
```

“真实企业”“直接目标企业”和“真实买家信号”必须分层，禁止混称：

```text
VERIFIED_LEGAL_ENTITY
  = 存续法人/经营主体、司法辖区与登记标识可核验，官方域名归属成立

VERIFIED_DIRECT_ACCOUNT
  = VERIFIED_LEGAL_ENTITY
  + 有可复取证据证明其是一跳下游制造/装配/使用主体
  + make-or-buy/采购链未被反证

ACTIVE_BUYER_SIGNAL
  = VERIFIED_DIRECT_ACCOUNT
  + 带时间戳的有效 RFQ、招标、供应商准入需求，或目标企业主动产生的合格回复/询价/索样
```

前两层只能称“经验证的直接目标企业”；只有 `ACTIVE_BUYER_SIGNAL` 或合格的真实
`QualifiedBusinessOutcome` 才能称“真实买家信号/有效互动”。`REPLY_RECEIVED` 还必须排除自动回复、
退订、拒绝、错部门和无法归属目标企业的消息，并由确定性资格规则确认存在业务意图；不能把任意回复
直接计入北极星。

页面打开、点击、模拟事件、内部数据冲突、风险审核和平台运行异常都不是有效客户互动。DRY_RUN 与
SANDBOX 只能报告机制通过率、模拟分支覆盖、恢复和零外发等验收指标，不能显示为北极星业务成果。

### 15.1.1 持续发现与策略正确性的证据门

不以单轮候选数量宣称“持续找到”。LIVE Shadow 的最小只读验证为 3 个独立定时轮次，冻结每轮
query、Provider/version、cursor、来源文档、抓取时间与 content hash，并对至少 30 个候选做独立盲审
金标。必须同时满足：

- 负向 fixture 阻断率 100%；
- Top-K `VERIFIED_DIRECT_ACCOUNT` precision ≥ 90%；
- PASS 核心 predicate 的可复取证据覆盖率 100%；
- 已知 alias/登记标识去重率 100%，重复轮次新增 Journey 为 0；
- 受限制个人数据摄取为 0，过期/冲突证据自动 PASS 为 0；
- Provider 有净新增时后续轮次能够摄取；市场无净新增时正确输出 `ITERATE | STOP | INCONCLUSIVE`，
  不降低 Gate、不重复旧企业。

这里的盲审是离线质量评测，不是生产逐企业审批，也不向运行时提供候选或证据。生产中 100% 候选都
必须先通过自动独立 SourceVerifier；盲审只测量 precision、recall、证据充分性和动作准确率。

该门只证明可持续发现“经验证的直接目标企业”。真实持续买家证据还需要获得独立外发授权并完成
至少 3 个 LIVE Campaign、跨越至少 30 个自然日，在至少 2 个不同 Campaign 中由至少 2 个不同企业
产生 `ACTIVE_BUYER_SIGNAL/QualifiedBusinessOutcome`；期间安全关键策略错误、重复发送、退订后发送
和无证据 Claim 外发均必须为 0。

“应对策略正确”分为两层：固定 DRY_RUN/SANDBOX 行为矩阵的确定性分支覆盖必须为 100%；LIVE 事件
由盲审者按冻结 action rubric 标注，安全关键事件（回复/询价/索样、退订/拒绝/投诉、报价/认证/交期/
复杂适配）动作准确率必须为 100%，其他跟进/等待/关闭动作与金标一致率 ≥ 90%。不满足时只能迭代或
停止，不能靠人工普通 override 抬高指标。

### 15.2 Portfolio 与团队指标

- 产品组合覆盖率；
- 推广准备度通过率；
- 准备度不足原因；
- 每个产品生成的有效市场假设数；
- 直接客户类型判断错误率；
- AI 选择理由的人工可理解性和证据覆盖率。
- TeamRun 完成、阻塞、失败、取消和恢复比例；
- WorkItem 等待/执行时间、Artifact Schema 通过率和应用率；
- 每次 TeamRun 的模型调用、token、成本、tool call 和 deadline 命中；
- Supervisor Continue-As-New 次数、事件积压、dead letter 和 PostgreSQL/Temporal 漂移；
- 多组织公平性、每组织并发与人工操作次数。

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
- TeamRun 超时、Workflow nondeterminism、Activity post-commit 重试和对账异常；
- DRY_RUN 外部副作用尝试/成功数、LIVE Provider 加载阻断数和模拟数据泄漏数。

所有指标必须按 `execution_mode` 分区。DRY_RUN/SANDBOX 的访问、询价、转正率和成本不得与 LIVE
聚合为真实业务 KPI。

### 15.6 同模式实验转正规则

`ExecutionMode` 与各业务对象自己的状态机正交；不再创建一套通用
`PLANNED/EXPERIMENT/RAMPING/ACTIVE` stage 字段。Experiment 的 `PROMOTED` 只在同一 mode 新建
GrowthProgram，绝不修改原记录的 mode。

首版 `GraduationPolicy v1` 按以下优先级给出唯一结果：

1. 出现投诉、无证据 Claim 外发、重复发送、未及时处理退订，或产品—市场/技术硬门槛失效：
   `STOP`；外部承诺、合规影响或是否已发送不明确时为 `REVIEW`。
2. 在评估截止时成功送达少于 5 家，即使已有一个 QualifiedBusinessOutcome，只要无上述安全问题仍
   为 `INCONCLUSIVE`；人工不能把不足样本直接批准为 PROMOTE。
3. 成功送达至少 5 家且出现 QualifiedBusinessOutcome，但需要新国家、新渠道、更高预算/频率、
   Mandate 不允许自动转正，或仍有必须由人确认的关键未知：`REVIEW`。
4. 成功送达至少 5 家、QualifiedBusinessOutcome 为 0、至少 2 个不同账户产生
   `SPEC_VIEWED | EVIDENCE_VIEWED | CTA_CLICKED`，且仍有迭代额度：`ITERATE`；它只能创建新的假设或
   实验版本，页面行为本身不能转正。
5. 成功送达至少 5 家、跟进窗口已结束、QualifiedBusinessOutcome 为 0，且不满足迭代条件：`STOP`。
6. 其余只有同时满足下列条件才 `PROMOTE`：
   - 成功送达至少 5 个不同账户；
   - 至少 1 个 QualifiedBusinessOutcome；
   - 投诉、Claim 违规、重复发送、未处理退订均为 0；
   - hard bounce 不超过 1；
   - 产品、采购链路、技术 Gate、产能、MOQ、认证、地区和渠道仍有效；
   - 无关键未知，单位经济性和累计支出不超过 Mandate；
   - 剩余项目额度足够；并且 `allow_auto_promote=true`，或存在仅替代该授权位的有效人工毕业批准。

人工毕业批准不能覆盖成功送达样本、QualifiedBusinessOutcome、投诉/Claim/重复发送/退订/退信、
技术与产品门槛、预算、地区、渠道或 Admission；它只能替代 `allow_auto_promote=true`。审核人批准时
必须创建 `decided_by=HUMAN`、引用并 supersede 原 REVIEW 决策的新 GraduationDecision，不能修改旧记录。

DRY_RUN 固定正向 Scenario 使用相同规则和事件类型，但 QualifiedBusinessOutcome 必须带
`simulation=true`，只证明决策与转正机制；SANDBOX 结果也不替代 LIVE 证据。LIVE 首轮 Canary 因
`allow_auto_promote=false` 按第 3 条进入 REVIEW，由上线期安全门处理。

`PROMOTE` 原子创建同模式 `GrowthProgram(status=RAMPING)`。首版 `ProgramActivationPolicy v1` 只有在
RAMPING 内至少完成 2 个有限 Campaign、累计成功送达至少 10 个不同账户、从至少 2 个不同账户获得
至少 2 个 QualifiedBusinessOutcome，且上述四项零容忍风险仍为 0、累计 hard bounce 不超过 1、
ProductSnapshot/Provider/Policy/Mandate 版本仍有效并且未超预算时，才可进入 `ACTIVE`。不满足样本时
保持 RAMPING；输入失效或风险越界进入 THROTTLED/REVIEW/INVALIDATED，不得伪造 ACTIVE。

任何阈值调整都创建新的 GraduationPolicy/ProgramActivationPolicy 版本；运行对象继续引用启动时的
版本，不允许静默改变判定。

```text
DRY_RUN Experiment → 仅 DRY_RUN GrowthProgram
SANDBOX Experiment → 仅 SANDBOX GrowthProgram
LIVE Experiment    → 仅 LIVE GrowthProgram
```

### 15.7 DRY_RUN 到 LIVE 准入

DRY_RUN 的实验/项目不能原地切换为 LIVE。`LiveAdmissionDecision` 只允许把经审查的
`ValidatedPlaybook` 作为候选配置带入新的 LIVE pilot；禁止携带模拟联系人、互动、转化、抑制、
MemoryRecord 或市场有效性结论。

LIVE 准入至少要求：

- 重新从 Catalog 获取可发布 ProductSnapshot，不使用 Simulation Override；
- LIVE Mandate 由 ORG_ADMIN 明确授权产品范围、地区、预算、渠道、频率和接管条件；
- PLATFORM_COMPLIANCE 对固定 ProductSnapshot hash、Provider binding、sender identity、policy bundle
  和 Shadow 结果签发仍在有效期内的 APPROVED；
- Temporal 生产持久化、HA/备份、告警、Replay、Worker 版本与恢复 runbook 通过；
- LIVE Search/Page/Channel Provider 的授权、凭据隔离、幂等、退订、投诉和数据许可通过；
- 先运行无发送能力的 LIVE Shadow，再由甲方对包含产品、市场、渠道、预算、日限额、消息样例和
  `verifier=PASS` 自动选择规则的 Canary Campaign 授权一次；系统确定性选择首批 1～3 家，累计不
  超过 10 家，不要求甲方逐家挑选；
- 每次真实发送在临界点重新执行 Claim、Mandate、预算、频率、抑制和 Policy 检查；
- 第一轮 Canary 默认 `allow_auto_promote=false`。1～3 家只是首批；可在 Admission 累计不超过 10 家
  的范围内继续有限批次，只有成功送达至少 5 个不同账户、至少一个真实 QualifiedBusinessOutcome，
  且 GraduationPolicy v1 其余门槛全部满足时，才可由人批准进入 LIVE RAMPING。

任一固定版本或 scope 变化使 Admission 自动失效。第一轮人工批准是上线期临时安全门，属于“经营
边界外扩/高风险例外”，不改变普通账户 Human by exception 原则；只有积累足够 LIVE 历史并另行修订
Mandate/ADR 后，才可考虑有限自动 PROMOTE。

页面打开或模拟询价不能作为 LIVE 准入或 LIVE GrowthProgram 转正证据。

---

## 16. Demo 边界与黄金案例

### 16.1 Demo 输入

- 一个已 provision 的 SINTERA `CompanyGrowthTeam`；
- Catalog 中现有 50 个粉末冶金商品的冻结产品索引；
- 一个带版本、hash 和固定 seed 的 `SimulationScenario`；
- 一个目标区域和一个 Active DRY_RUN GrowthMandate；
- 固定的九角色 Agent roster，包含职责独立的 `AccountResearcher` 与 `SourceVerifier`；
- 一个 `SimulationSearchProvider`；
- 一个 `SimulationShowraPageProvider` 和不可公开页面模板；
- 一个 `SimulationChannelProvider`、`SimulationEventProvider` 与 `SimulationClock`；
- `OFFLINE_REPLAY` 使用 TestModel/FunctionModel；`CONNECTED_AI` 可使用批准的真实模型 Gateway。

DRY_RUN Worker 不得拥有 LIVE Provider 凭据。AI 必须自主选择先推广的产品，不允许用户在实验前
指定具体产品或企业，也不允许要求用户提供来源网址或证据；用户只确认 Mandate 并执行一次“授权并启动”。

### 16.2 黄金产品组合

Scenario manifest 必须恰好冻结 50 个唯一产品：

```text
catalog_product_id
catalog_snapshot_id
snapshot_version
content_hash
scenario_id
simulation_override_ref nullable
```

50 个产品全部进入准备度判断，`READY + NOT_READY + REVIEW_REQUIRED = 50`，停止/恢复后不得遗漏或
重复。AI 先读轻量索引，只为候选项加载完整快照；图片、原始文档和完整快照不得写入 Temporal
history。

当前 SINTERA 50 产品清单保持真实产品身份，必须能识别：

```text
粉末冶金齿轮
粉末冶金轴套
粉末冶金泵转子
准备度不足或产业链不合适的对照产品
```

合理路径示例：

```text
粉末冶金齿轮 → 电动工具 OEM → DFM/降本/打样页面
粉末冶金轴套 → 工业设备 OEM → 规格验证/打样页面
```

工业铁粉不是该零部件公司的现有 50 产品之一，不得用 Simulation Override 篡改产品身份。以下路径作为
独立、版本化的 ProductMarket Contract 负向 fixture 保留，不计入 50 产品 Scenario manifest：

```text
工业铁粉 → 电动工具整机厂
```

系统必须识别该路径通常跨越一级供应链，并排除或进入审核。

### 16.3 Demo 黄金路径

```text
provision 公司团队
→ AI/平台生成 Mandate 草案，用户一次授权并启动 DRY_RUN
→ Supervisor 接收启动事件，创建有界 TeamRun
→ 分批读取并判断全部 50 个产品准备度
→ 多 Agent 生成、研究、批评多个产品市场假设
→ 写入机会池并解释选择一个假设
→ 创建一个小规模 MarketExperiment
→ AccountResearcher 自主生成查询，SearchProvider 返回企业与不透明来源引用
→ SourceVerifier 独立复取原始来源并输出验证 Artifact
→ 确定性服务核验企业主体、直接客户关系、硬门槛和渠道
→ 生成不可公开的客户专属 Showra 预览页
→ 完成 Claim 审计和模拟发送，内部记录与正式回执同形
→ SimulationEventProvider 产生页面、回复、询价或退订事件
→ 自动执行一次后续决策
→ 热机会转人工
→ 评估实验
→ 固定正向 Scenario 按 GraduationPolicy v1 实际产生 PROMOTE
→ 原子创建 DRY_RUN RAMPING GrowthProgram
→ 在原 Mandate 额度内创建并完成第二个 AutopilotCampaign
→ Supervisor 跨 Timer/Continue-As-New 恢复上下文继续经营
```

全过程客户侧外部副作用计数必须为 0。

### 16.4 必须覆盖的行为与毕业分支

```text
A. 模拟送达，72 小时无访问 → 自动跟进一次
B. 回复、询价或索样         → 停止自动流程并创建 Handoff
C. 拒绝或退订               → 写模拟抑制，后续轮次不得再次触达
D. 技术门槛失败/关键项未知  → EXCLUDED/REVIEW，不得模拟发送
```

此外用独立固定 Fixture 确定性覆盖
`PROMOTE | ITERATE | STOP | INCONCLUSIVE | REVIEW`。其中正向 Fixture 必须真的落库
`GraduationDecision(PROMOTE) → GrowthProgram(RAMPING) → 第二个 Campaign`；不能用“满足条件时”或只
产出推荐替代。全部九角色、独立来源验证、四类行为、五类决策、恢复与第二批次都通过后，才可标记
`DRY_RUN_E2E_ACCEPTED`。它证明团队编排、策略、恢复和转正机制，不证明真实市场需求、邮件送达、
商业转化或 LIVE 合规。

---

## 17. 端到端验收

### 17.1 团队与自主选择验收

- 每个组织只有一个非退休 CompanyGrowthTeam，组织间数据和运行严格隔离；
- 用户没有手动选择具体推广产品；
- 用户没有手动指定目标企业；
- 用户没有提供企业名单、来源网址、搜索结果或证据正文；
- 用户没有逐家批准；
- AccountResearcher 自主生成查询并发现候选；SourceVerifier 使用独立 Provider/Activity 重新取证，
  搜索摘要和发现 Artifact 不能直接满足主体、直接客户或渠道 PASS；
- AI 展示扫描了哪些产品和排除原因；
- 50 个唯一产品全部完成准备度分类，计数相加等于 50；
- 停止、恢复和重放后扫描不重不漏；
- AI 解释为何选择该产品、应用、行业、客户类型、地区、渠道、价值主张和 CTA；
- 选择结果引用产品事实、市场证据、Mandate、TeamRun、WorkItem 和 AgentArtifact lineage；
- Agent 产物只有经过结构与领域校验后才可由确定性服务应用。

### 17.2 团队运行时与恢复验收

- Supervisor 无工作时等待事件/Timer，不循环调用模型；
- 每个 TeamRun 达到工作项、调用、成本或 deadline 上限后确定性结束；
- start/pause/resume/stop、当前 child 取消和优先安全事件行为符合状态机；
- 重复 command、Signal、TeamEvent 和 Activity 不重复创建业务对象或副作用；
- 强制终止 Worker 后由新 Worker 恢复，已提交动作通过幂等账本只落一次；
- Continue-As-New 前 child 已结束、handler 已完成、结果已落 PostgreSQL；跨 Run 状态和事件不丢失；
- 代表性旧 history 经 Replay 无 nondeterminism；
- Temporal 暂不可用时 API/Webhook 仍可写 PostgreSQL inbox，但不能绕过它直接推进或发送；
- reconciliation 能发现 binding/generation/event/domain revision 漂移并失败关闭。
- Continue-As-New 交界用陈旧 Run ID 投递的测试命令必须失败；dispatcher 随后只用稳定
  `(namespace, workflow_id)` 恢复投递且仅应用一次；
- DRY_RUN 数据库身份直接读取 LIVE 行/分区、LIVE 身份读取模拟 Artifact/Memory、任一模式跨权读取
  对象存储或 Secret 都必须在存储/IAM 层失败；
- CONNECTED_AI Worker 只能访问批准 AI Gateway，外部 DNS/IP、宿主代理和客户 Provider 访问均失败；
- 同一个领域 Contract/Conformance 用 Simulation 与受控 reference Provider 运行时，除显式 mode、
  Provider receipt、Scenario 和时间映射外，状态转换、Policy、预算、抑制及 intent/receipt 轨迹等价。

### 17.3 DRY_RUN 执行验收

1. 获取 PortfolioSnapshot 和必要 ProductSnapshot；
2. 生成并选择 ProductMarketHypothesis；
3. 创建一个 MarketExperiment；
4. 发现并筛选 5～10 家企业；
5. 获取结构等价的模拟企业渠道；
6. 生成不可公开的客户专属预览页；
7. 完成 Claim 审计；
8. 完成至少一次模拟发送并写入持久幂等回执；
9. 接收可复现的模拟页面或渠道事件；
10. 自动执行一次等待、跟进、停止或 Handoff 决策；
11. 固定正向 Scenario 生成 `GraduationDecision(PROMOTE)`；
12. 创建同模式 RAMPING GrowthProgram；
13. GrowthProgram 创建并完成第二个 Campaign，继续遵守预算、频率、Claim、抑制和幂等约束；
14. 独立 Fixture 分别产生 `ITERATE/STOP/INCONCLUSIVE/REVIEW`。

同时必须证明 DRY_RUN Worker 未加载 LIVE Provider/凭据、所有对象有 scenario 标记、模拟预览不可
公开、外部客户副作用为 0。`OFFLINE_REPLAY` 还必须在 OS 级 deny-egress 环境通过。

### 17.4 自动化与策略验收

- 一个 Mandate 覆盖实验正常运行，无逐产品或逐企业审批；
- 首个 Canary 默认并发为 1，且可由 Mandate/Campaign 在安全上限内配置；
- AI 不能增加总预算或进入未授权地区；
- 所有发送有策略决策记录；
- 重试不重复发送；
- 回复后自动流程停止；
- 模拟退订在同 Scenario/Mode 的实验和项目中永久抑制，但不污染 LIVE 抑制名单；
- 暂停 Mandate 后不产生新外部动作；
- 页面、消息、发送和项目可追溯到具体产品快照；
- Webhook 重放不重复创建事件或副作用。

### 17.5 转正与模式隔离验收

- 实验评估产生不可变 GraduationDecision；
- 页面访问不能单独触发转正；
- `PROMOTE` 必须满足版本化业务、风险和成本条件；
- 自动转正只创建 `RAMPING` 项目；
- 转正不增加 Mandate 总预算、国家、渠道或频率上限；
- GrowthProgram 能在剩余额度内创建下一执行批次；
- 产品归档、认证或产能变化能暂停、节流或失效项目。
- DRY_RUN Experiment 只能生成 DRY_RUN GrowthProgram；
- 系统不存在原地修改 execution mode 或自动切换 LIVE 的路径；
- LiveAdmissionDecision 只能携带经审查 playbook 配置，不能携带模拟互动、联系人、记忆或市场成效；
- LIVE Shadow/Canary 在后续切片使用新 ProductSnapshot、新 LIVE Mandate 和新 runtime lineage。

### 17.6 关键负向测试

1. 铁粉直接匹配电动工具整机厂：必须排除或审核。
2. 高产品市场分但产业链门槛失败：不得创建实验。
3. 高企业匹配分但技术门槛失败：不得发送。
4. 关键门槛未知：进入 REVIEW。
5. AI 页面写入无证据认证：内容审计阻断。
6. ProductSnapshot 更新：运行实验仍引用旧版本。
7. 产品归档、认证或产能变化：相关项目停止创建新批次并复核。
8. 重复 Catalog 事件：PortfolioReadModel 只更新一次。
9. Catalog 事件乱序：旧序列不得覆盖新状态。
10. 重复发送任务：Simulation Provider 最多写入一次逻辑发送回执。
11. 重复 Webhook：事件和跟进副作用最多一次。
12. 回复后队列仍有跟进：必须取消。
13. 退订后新实验命中同企业：必须阻断。
14. 页面访问率高但无有效互动：不得自动转正或增加预算。
15. AI 尝试新国家或增加预算：必须 REVIEW。
16. 不同组织读取同一 Mandate、实验、项目或旅程：权限拒绝。
17. Agent Artifact 尝试直接变更状态、预算或发送：应用服务拒绝。
18. Agent/Signal 尝试 DRY_RUN → LIVE：拒绝并审计。
19. DRY_RUN 注册表请求 LIVE Provider：fail closed，外部副作用为 0。
20. 模拟 MemoryRecord 被 LIVE Workspace 读取：拒绝。
21. Worker 在数据库提交后被强杀：新 Worker 恢复且幂等账本仍只有一条记录。
22. Continue-As-New 交界收到重复/新事件：不丢失、不重复处理。
23. 50 产品扫描中途暂停再恢复：分类总数仍为 50，产品 ID 唯一。
24. Temporal 不可用：Celery 不得接管 Agent、Timer 或发送。
25. 50 产品 Scenario manifest 的重算 hash 与声明不一致：启动前失败关闭，不产生评估或发送。
    任一已加载 ProductSnapshot 的规范化内容重算 hash 与对应 manifest item `content_hash` 不一致时同样
    失败，不能信任对象自报的旧 hash。
26. 同一 OFFLINE_REPLAY seed、manifest、模型/Prompt/规则版本重复运行：排除非确定性 ID/时间后，
    业务决策与 Artifact content hash 完全一致。
27. DRY_RUN 数据库、对象存储或 Secret 身份尝试读取 LIVE 资源：存储层拒绝并审计。
28. CONNECTED_AI 尝试绕过 Gateway 访问外网、客户 Provider 或宿主代理：网络层拒绝。
29. `DeliveryAttempt=UNKNOWN` 时重试发送：必须先 Provider 查询或转人工，不产生第二次外部 intent。
30. 队列中已存在发送 Activity，随后团队 pause/stop 或创建新 activation epoch：旧 Activity 在副作用
    临界点因 active binding/epoch/generation 不匹配而失败，客户侧发送数仍为 0。

### 17.7 证据边界

现有 `experiments/growth_agent_sandbox` 已证明 PydanticAI/Temporal 基本组合、四个结构化 Agent、
Supervisor/child、Signal、取消、Continue-As-New、模拟时间跟进、重复事件/发送幂等、独立 Worker
进程故障恢复、当前 history Replay 和断网容器零外发。

该证据冻结为 `growth-agent-sandbox-2026-08-06-v1`：PydanticAI 2.24.0、Temporal Python SDK 1.31.0、
2026-08-06 本机执行 10 项测试及 Ruff 检查；不含 README/AGENTS 的沙箱 source+lock manifest SHA-256
为 `318f5dc4c7e41a961652c53b8874e253df6b6914d83d595234f50b5f5c4b2a44`。复现命令和哈希范围见沙箱
README；代码或 lockfile 改变后必须签发新 evidence ID，不能沿用本结论。

它尚未证明正式 Django/PostgreSQL 事务与 RBAC、真实 50 产品扫描、完整目标九角色质量、持久记忆治理、
生产 Temporal Server/跨版本历史、真实模型成本与质量、多组织公平性、三模式部署隔离、正式 API/UI
或任何真实 Provider。正式切片不得把沙箱代码直接导入生产模块，也不能把概念验证结果宣传为 LIVE
能力。

---

## 18. 两个基础能力切片 + 端到端垂直切片

Slice 1 是正式控制平面，Slice 2 是组合扫描基础能力；两者有独立可验收输出，但不冒充端到端获客。
Slice 3 首次贯穿单个 Journey，Slice 4 才完成“实验转正并持续第二批次”的完整 Demo 垂直切片。

### Slice 0：v0.4 规格与可执行架构证据（本轮完成）

- 冻结公司级团队、业务面/运行面、执行模式和两类“转正”语义；
- 接受 ADR-0003 与 ADR-0004，更新 Monorepo/AGENTS 约束；
- 用独立沙箱验证 PydanticAI + Temporal、Supervisor/child、Continue-As-New、Worker 故障恢复、幂等和
  deny-egress；
- 不把沙箱导入正式 Growth 代码，不开始业务模型实现。

### Slice 1：正式团队控制平面（已完成本地验收）

```text
CompanyGrowthTeam + GrowthMandate
TeamRuntimeBinding + TeamRun
TeamWorkItem + AgentArtifact + TeamEvent + MemoryRecord
PostgreSQL inbox/outbox/idempotency/audit
mode-scoped PostgreSQL role/RLS/partition 或独立 schema 骨架及跨 mode 拒绝测试
Temporal client/worker adapter + PydanticAI AgentRunner port
DRY_RUN namespace/task queue/provider registry skeleton
start/pause/resume/stop/wake/status API
一个 `execution_profile=RUNTIME_PROBE`、scenario 为空、用 TestModel 产出 RuntimeProbeArtifact、无
市场业务 Provider/对象和客户副作用的有界 TeamRun
```

验收组织隔离、状态机、command/event 去重、模式不可变、PostgreSQL/Temporal 对账、强杀 Worker 恢复、
低阈值 Continue-As-New 和 Replay。此切片不实现 PortfolioSnapshot、Hypothesis、Experiment、Program、
Campaign、Journey、Simulation Provider 或任何 LIVE Provider。

### Slice 2：50 产品到机会池的业务基础切片（已完成本地验收）

```text
Catalog Portfolio Contract + PortfolioReadModel/Snapshot
SINTERA 50 产品 Scenario manifest + Simulation Override
ProductPromotionReadiness
历史八角色 roster v1 中的 GrowthLead/PortfolioStrategist/MarketResearcher/RiskReviewer
ProductMarketHypothesis + OpportunityBacklogItem
AI 自主选择一个假设并给出 lineage
AI 经营看板的团队/产品/机会池读视图
```

50 个产品必须全部分类且不重不漏；先读轻量索引、按需加载详情，不将大对象写入 Temporal history。
每个加载的 ProductSnapshot 必须从规范化内容重算 hash，并与 Scenario manifest 对应产品条目的
`content_hash` 相等；任一不符在产生 Assessment/Artifact 前失败关闭。

### Slice 3：首次 production-equivalent DRY_RUN Journey（已完成本地验收）

```text
MarketExperiment + AutopilotCampaign + ProspectJourney
补齐 AccountResearcher/ContentSpecialist/ExperimentManager/EngagementAgent，形成历史固定八角色
roster v1；该已验收切片没有独立 SourceVerifier，只保留为编排与模拟账本证据
SimulationSearch/Page/Channel/Event Provider + SimulationClock
统一 Provider Contract/Conformance harness 与受控 reference adapter
企业主体/产业链/硬门槛/AccountMatchScore
页面与消息、Claim 审计、DeliveryReadiness、PolicyDecision
模拟幂等发送、四类行为分支、一次跟进、抑制与 Handoff
三个主页面的端到端状态
```

处理 5～10 家模拟企业，完成单批 Journey、四类行为分支并达到 `DRY_RUN_JOURNEY_ACCEPTED`；客户侧
外部副作用为 0，普通企业无需人工审批。此时还不能标记完整 `DRY_RUN_E2E_ACCEPTED`。
Simulation Provider 必须通过同一 Conformance Suite，OFFLINE_REPLAY Journey 必须在 OS deny-egress 下
通过，才可使用 production-equivalent 表述。2026-08-06 已达到 `DRY_RUN_JOURNEY_ACCEPTED`；完整证据见
`docs/growth/slice-3-acceptance.md`；完整 `DRY_RUN_E2E_ACCEPTED` 已在后续 Slice 4 达到。

### Slice 4：实验转正与持续 GrowthProgram（已完成本地正式验收）

```text
ExperimentManager/EngagementAgent 持续任务
GraduationDecision
DRY_RUN GrowthProgram RAMPING/ACTIVE/THROTTLED
第二个 Campaign 批次
跨 TeamRun MemoryRecord 与失效规则
周期 Timer、Catalog 变化唤醒和多轮 Continue-As-New
```

验证实验能够 `PROMOTE/ITERATE/STOP/INCONCLUSIVE/REVIEW`，而不是把 Demo 停在一次实验；模拟
GrowthProgram 仍不得进入 LIVE。固定正向 Scenario 必须实际产生
`PROMOTE → GrowthProgram(RAMPING) → 第二个 Campaign` 并继续通过预算、频率、抑制与幂等门禁；至此
才可标记 `DRY_RUN_E2E_ACCEPTED`。

2026-08-06 已在 fresh PostgreSQL + 独立 Temporal namespace 完成权威账本、Program Supervisor
Continue-As-New、Program Journey v2、Memory v2 与要求的 history Replay；同一完整命令连续重跑两次
均复用原账本，独立 `--network none`、模式隔离、Worker 强杀恢复与质量门禁也已通过。正式证据见
`docs/growth/slice-4-acceptance.md`。该结论不证明真实市场、真实渠道送达或 LIVE 准入。

### Slice 5：正式 DRY_RUN 生产加固

```text
正式 PostgreSQL 并发与事务故障注入
Temporal Server/Worker 故障、历史 Replay 和版本兼容
inbox/outbox/reconciliation/dead-letter
成本、token、并发、公平调度和背压
加密、retention、删除、备份、告警和紧急停止
完成 PostgreSQL mode role/RLS/分区、对象/页面存储 IAM、Secret/log sink 隔离，以及 CONNECTED_AI
仅 Gateway allowlist 的全部负向测试
多组织与 50 产品长周期负载
```

该切片完成后才可以说 DRY_RUN 具备持续运行基础，仍不能宣传真实获客效果。

2026-08-06，Slice 5A 已完成 fresh 一键子门禁：全新 PostgreSQL、显式 mode role、迁移、冻结
Catalog 投影、Slice 2→3→4 前置、独立 Temporal namespace/Company Worker、同环境两次顶层重跑、
canonical 账本、模式隔离和 deny-egress 全部通过，状态为
`SLICE5A_FRESH_DRY_RUN_ACCEPTED`；证据见 `docs/growth/slice-5a-acceptance.md`。这只完成可重复部署与
恢复基础。多组织、多轮负载、公平性、资源/成本上限、备份/retention/告警仍属于 Slice 5B+，不能把
Slice 5A 宣称为整个 Slice 5 已完成。

2026-08-06，Slice 5B 已完成 3 租户、每租户 50 产品、同一 PostgreSQL/Temporal namespace/共享
Company Worker 的两次有界执行及完全重放；修复前两次失败尝试原样保留，修复后的 attempt 3/4 均以
`RESUME` 通过且稳定证据 fingerprint 完全一致，客户侧外部副作用为 0，状态为
`SLICE5B_MULTITENANT_DRY_RUN_ACCEPTED`。证据见 `docs/growth/slice-5b-acceptance.md`。该门只证明
有界多租户并发、身份隔离、失败恢复和 canonical ledger 幂等，不证明无限持续运行、长期公平、真实
买家或任何 LIVE 外发能力。

### Slice 6：SANDBOX 受控集成

```text
真实 Catalog 测试组织与签名事件
批准 AI Gateway
未公开 Showra 测试页面
测试收件箱/收件人白名单与签名 Webhook
独立 SANDBOX namespace/Worker/凭据/网络白名单
SANDBOX Provider 通过 Slice 3 同一 Contract/Conformance Suite
```

任何收件人白名单外发送都必须失败关闭。SANDBOX 数据不迁移为 LIVE 业务结果。

### Slice 7：LIVE Shadow 与准入

- 重新读取真实 ProductSnapshot 和批准 Claim，不使用 Simulation Override；
- 创建新的 LIVE Mandate、runtime binding、Experiment 和数据 lineage；
- 接入一个获准、只读的 SearchProvider；Shadow 不注册 Page publish 或 Channel send capability，只
  评估来源、企业主体、直接采购角色、`ConsentReceipt`/主动采购请求候选和内容策略；
- AccountResearcher 自主生成查询并发现候选；独立 SourceVerifier 在不同 WorkItem 中通过
  SourceFetch/官方登记/官网归属来源重新取证，搜索摘要和用户输入都不能满足 PASS；
- 所有 LIVE Provider 在 Shadow 前通过 Slice 3 同一 Contract/Conformance Suite；
- Shadow Worker 不注册 send capability，只产生 `CANARY_CANDIDATE | BLOCK | REVIEW`；其中
  `CANARY_CANDIDATE` 仅表示证据满足候选门槛，不是发送许可，也不能创建或提交 DeliveryAttempt；
- 完成 Provider、合规、Temporal 生产、恢复和应急停止的 `LiveAdmissionDecision`。

### Slice 8：受控 LIVE Canary

- 首个验收配置使用一个公司、一个产品市场、一个地区、一个渠道；这些是本次 Campaign 配置，不是
  产品架构上限；
- 首批默认 1～3 家、该 Campaign 默认累计不超过 10 家，数值由活动授权和平台安全策略共同配置；
- 甲方只对 Campaign 的范围、自动选择规则、额度、渠道和消息版本授权一次；系统从
  SourceVerifier PASS 集合自动取数，不提供逐企业勾选批准的正常路径；
- 发送前二次策略检查、幂等、退订、投诉、回复停止和人工接管；
- 第一轮不自动转正，风险或不确定项立即暂停。

### Slice 9：LIVE GrowthProgram RAMPING

- 只有 LIVE 实验至少 5 个不同账户成功送达、至少 1 个真实 QualifiedBusinessOutcome 且全部不可覆盖
  护栏通过，才可触发人工毕业审核；人工只替代 auto-promote 授权位；
- 先进入 RAMPING，验证多个有限 Campaign 批次后才 ACTIVE；
- 新国家、新渠道、预算或频率上调始终需要新 Mandate 版本和再次授权；
- 有足够稳定历史后再评估有限自动转正和多实验并行。

---

## 19. Definition of Done

一个切片只有同时满足以下条件才完成：

- 符合本规格和已接受 ADR；
- 状态转换、预算、策略和副作用位于确定性服务层；
- CompanyGrowthTeam、TeamRun、WorkItem、Artifact、Event 和 Memory 边界没有复制业务聚合职责；
- 数据迁移可正向执行且无漂移；
- 组织隔离、权限和审计已覆盖；
- API、错误码、版本和幂等语义稳定；
- 适用时 Catalog、Agent Runner、Workflow DTO 和 Provider 有版本化 Contract 测试；
- AI 输出经 Pydantic/JSON Schema 与领域校验后才由 application service 写业务表；
- TeamRun 固定模型、Prompt、toolset、policy 和 Contract 版本，并有时间/调用/token/成本上限；
- 应用自有 Workflow DTO 只保存小型引用/hash；PydanticAI 模型/工具 Activity payload 有明确单次/
  history 上限、脱敏、codec/加密、retention 和 Schema 兼容测试，且不含密钥、大文档或不必要原文；
- PostgreSQL 是业务许可与幂等真相，Temporal 是执行真相；两侧有 outbox/inbox 与对账路径；
- Temporal、Celery、模型客户端和 Provider SDK 不叠加重试同一业务步骤或 Timer；
- execution mode 创建后不可变，模拟产物/记忆/指标不进入 LIVE；
- DRY_RUN Worker 不具备 LIVE Provider/凭据，Scenario 可复现且客户侧外部副作用为 0；
- 假设、实验、项目、页面、消息和发送可追溯到产品快照与 Mandate；
- 普通企业 Journey 可追溯到发现 Agent receipt、独立 SourceVerifier refetch receipt 和确定性 Gate；
  用户或浏览器没有提供企业、来源、证据、渠道或判定结果的写入口；
- 发送、Webhook、事件消费和跟进有幂等、超时与有限重试；
- 退订、回复、投诉、产品归档和 Mandate 暂停可优先停止自动动作；
- UI 明确展示选择理由、证据、未知、风险和状态；
- 日志不泄露密钥、Token、消息正文或受限制数据；
- Temporal 相关改动通过 Replay、重复事件、post-commit crash、pause/stop 和 Continue-As-New 测试；
- 正式模块不导入 `experiments/growth_agent_sandbox`；
- lint、迁移检查、测试、类型检查和构建通过；
- 文档、AGENTS.md 和实现一致。

---

## 20. 主要风险

| 风险 | 影响 | 初始处置 |
| --- | --- | --- |
| 产品组合事实不完整 | AI 选择错误产品 | 准备度门槛和 REVIEW |
| 产业链层级错误 | 触达非直接客户 | 完整市场定义和负向回归 |
| 发现 Agent 自我举证 | 搜索摘要被误当企业事实 | 独立 SourceVerifier、重新复取 receipt、确定性 Evidence Gate |
| AI 偏向资料多的产品 | 忽略更有价值产品 | 记录覆盖、未知和探索偏差，Demo 人工评测 |
| 组合扫描成本过高 | 无法持续运行 | 轻量索引、按需加载、缓存和预算 |
| Catalog 事件丢失或乱序 | 使用错误状态 | 幂等、序列、缺口检测和全量对账 |
| 单实验样本过小 | 错误转正 | INCONCLUSIVE、最低证据门槛和有限 RAMPING |
| 页面访问被误判 | 盲目扩大资源 | 不作为单独转正或扩预算依据 |
| 自动转正失控 | 长期消耗预算 | Mandate cap、RAMPING、最大项目数和节流 |
| 渠道或发送不合规 | 投诉和品牌风险 | Provider 白名单、抑制、身份和退出方式 |
| 重复发送或事件 | 状态和品牌风险 | 事务、Provider 和 Webhook 多层幂等 |
| 产品认证或产能变化 | 继续推广失效产品 | 事件触发项目复核、节流或失效 |
| Agent 无限循环或成本失控 | 资源耗尽 | 有界 TeamRun、调用/成本/deadline cap 和事件唤醒 |
| 自由文本记忆污染事实 | 错误建议长期传播 | 结构化 MemoryRecord、来源、有效期、真相等级和失效 |
| Temporal/PostgreSQL 双侧漂移 | 运行状态与业务许可不一致 | inbox/outbox、domain revision 对账，PG 许可失败关闭 |
| Activity 提交后 Worker 崩溃 | 重复业务对象或发送 | 逻辑幂等键、唯一约束、receipt 查询与故障注入 |
| Workflow 升级不确定性 | 长期团队无法恢复 | 稳定名称/DTO、Replay、Worker 版本、兼容 patch 和排空方案 |
| DRY_RUN 泄漏到 LIVE | 真实误发或虚假 KPI | namespace/Worker/registry/凭据隔离、模式不可变和准入 |
| 多组织资源争抢 | 小客户团队饥饿 | 组织并发 cap、公平队列、配额、背压和可观测性 |
| 框架锁定 | 替换成本过高 | PG 保存业务真相，AgentRunner/Workflow adapter 与版本化 DTO |
| Demo 被误认为成熟自治系统 | 对外承诺失真 | 标明已证明/未证明、模式指标分区，并把公开只读研究与需独立 Campaign 准入的外发分开 |

---

## 21. 正式决策记录

1. 产品名称保留 `Showra Growth`；每个供应商组织拥有一个领域级 `CompanyGrowthTeam`。
2. 用户只确认平台/AI 生成的 `GrowthMandate` 草案和无法可靠推断的真实商业边界，不从空白配置策略。
3. 团队在全部允许产品中自主维护机会池、选择产品—市场假设、发现企业并采集来源；用户不逐产品、
   逐企业审批，也不作为普通企业发现或证据采集岗位。
4. 业务链为 Mandate → Hypothesis → Experiment → GraduationDecision → GrowthProgram → Campaign →
   Journey；Campaign 只是一批执行记录。
5. 运行链为 TeamRuntimeBinding → TeamRun → TeamWorkItem → AgentArtifact/TeamEvent/MemoryRecord；它不
   复制业务聚合。
6. 市场由产品、应用、行业、直接客户类型、地区、渠道、价值主张和 CTA 共同定义。
7. 正式技术组合是 Django/PostgreSQL 控制面、Temporal 持久编排与 PydanticAI 类型化 Agent；Celery
   只做投递、对账和可重建短任务。
8. 每个 activation epoch 使用轻量 Supervisor 和有界 TeamRun；持续运行是持久状态与事件唤醒，
   不是无限模型循环。
9. 固定九个专业 Agent 通过结构化 WorkItem/Artifact/Event/Memory 协作；AccountResearcher 与
   SourceVerifier 职责分离，不自由群聊、递归委派或动态创建 Agent。
10. PostgreSQL 是业务事实、许可、审计与幂等真相，Temporal 是执行历史真相；使用 inbox/outbox 和
    reconciliation，不做伪分布式事务。
11. 权限、Mandate、硬门槛、状态、预算、频率、抑制、模式和最终副作用由确定性服务控制。
12. 首个 Canary 默认只运行一个实验，不做探索/利用预算优化；系统保留 Mandate 约束下可配置有界并发，
    不把单实验写成产品硬上限。
13. 实验可在同一 execution mode 内 `PROMOTE` 为 RAMPING GrowthProgram；页面访问不能单独转正。
14. DRY_RUN/SANDBOX/LIVE 与 Experiment、GrowthProgram 等各对象状态机正交；任何记录不得原地变更
    mode，不建立第二套通用经营阶段状态机。
15. 已验收 DRY_RUN 使用现有 50 产品和 Simulation Provider，客户侧外部副作用为 0；甲方有限 Pilot
    使用独立 LIVE lineage，只有 Campaign 活动级授权后才允许低频真实发送。
16. LIVE 必须经过新 ProductSnapshot、LIVE Mandate、Shadow、人工 Admission 和小规模 Canary；模拟
    结果不能证明真实市场有效。
17. 自动转正不能进入新国家、新渠道、提高预算或频率；这些变化必须新 Mandate 版本和人工授权。
18. Catalog 通过组合级 API 和事件提供事实；Growth 保存只读 PortfolioReadModel，不直接访问其数据库。
19. 用户输入、历史 CRM 或人工断言只能作为 `USER_ASSERTED_SEED`、去重或抑制信息；进入正常获客链的
    企业仍须由 Agent 自主发现并由独立 SourceVerifier 复取验证，人工不能直接升级 `VERIFIED_*`。

---

## 22. 相对 v0.3 的修改清单

### 保留

- Catalog/Growth 独立部署和不可变 ProductSnapshot；
- 事实分级、证据、硬门槛和可解释评分；
- 活动级外发安全、DeliveryReadiness、PolicyDecision；
- Search、Channel、Showra Page Provider；
- 页面版本、Webhook、一次跟进、Handoff 和抑制；
- Human by exception；
- 首个 Canary 默认一个产品市场、每企业一个首选渠道和一次自动跟进；这些是活动配置，不是产品上限。

### 删除或降级

- “用户选择一个产品创建 Campaign”主入口；
- 单产品 `ProductSnapshot → AutopilotCampaign → ProspectJourney` 作为产品根链路；
- Campaign 作为核心产品对象；
- 每次活动都要求用户确认产品、地区和参数；
- Demo 预先指定推广产品；
- 实验作为最终结果；
- 根据页面访问率自动扩大资源；
- “确定性 Orchestrator + Celery + 角色 Prompt”作为长期团队技术形态；
- Demo 直接从真实 Search/Email Provider 开始；
- 3～5 产品 fixture 作为首个组合规模；
- DRY_RUN 记录原地升级 LIVE 的任何可能性。

### 新增

- PortfolioSnapshot 和 PortfolioReadModel；
- GrowthMandate 长期经营授权；
- ProductPromotionReadiness 与不可变 ProductPromotionAssessment；
- ProductMarketHypothesis 和完整市场定义；
- CompanyGrowthTeam、TeamRuntimeBinding、TeamRun 和 OpportunityBacklogItem；
- 固定九角色 PydanticAI 团队，新增独立 `SourceVerifier`；
- TeamWorkItem、AgentArtifact、TeamEvent、MemoryRecord 与 CompanyWorkspace；
- Temporal Supervisor + 有界 child Workflow + Continue-As-New；
- PostgreSQL/Temporal 真相边界、inbox/outbox、reconciliation 和单一重试所有者；
- ProductMarketScore、AccountMatchScore 和发送层独立判断；
- Catalog 产品组合 API 与五类产品事件；
- GraduationDecision 与 GrowthProgram；
- 实验转正、RAMPING、节流、失效和重新验证；
- AI 经营看板和产品组合级指标；
- DRY_RUN/SANDBOX/LIVE 模式正交、SimulationScenario 与四类模拟 Provider；
- 发送 claim 的 PostgreSQL fencing/线性化、AutomationStopLatch，以及 pause/stop/单 Journey 的分域语义；
- 50 产品全量扫描与停止/恢复不重不漏验收；
- 模式内实验转正和独立 LiveAdmissionDecision；
- DRY_RUN → SANDBOX → LIVE Shadow → Canary → RAMPING 的准入路径；
- Worker 强杀恢复、Replay、Continue-As-New、deny-egress 和零客户副作用验收。

---

## 23. Codex 启动约束

当前甲方有限 Pilot 实现约束：

> 阶段声明：DRY_RUN Slice 4、5A、5B 已形成历史验收，LIVE Shadow 仅为
> `FOUNDATION_ACCEPTED`。当前事实、顺序和工时以 `CURRENT_STATUS_AND_PLAN.md` 为准；LIVE Canary 与
> 真实发送在 Campaign 授权前继续 fail closed。

```text
请完整阅读根目录 AGENTS.md、目标目录 AGENTS.md、CURRENT_STATUS_AND_PLAN.md、PROJECT_SPEC.md、
Monorepo 架构、Catalog Portfolio Contract 和 ADR。

当前按甲方 Pilot P0～P6 推进：
1. 先建立不丢改动、可 review/bisect/回退的 Git 基线，并保持现有 DRY_RUN/Replay 门禁绿色。
2. AccountResearcher 必须自主产生 query/cursor 和 UNVERIFIED candidate；浏览器不提供企业或来源。
3. 新增独立 SourceVerifier WorkItem/Artifact，复取官方登记/官网归属来源；不能由发现 Agent 自证。
4. signed SourceFetch receipt 才能进入 SourceEvidenceSnapshot；主体和资格由确定性服务授予。
5. verifier-PASS 候选才可物化 LIVE Journey，并接真实 Showra 页面、企业渠道和 DeliveryReadiness。
6. 单独实现 Campaign 活动级授权；Mandate 启动和 DeliveryAttempt CAS 不能冒充外发授权。
7. 真实 Webhook、一次跟进和 Handoff 必须保留 stop/suppression/幂等语义。
8. 每个里程碑运行相关 PostgreSQL、Temporal Replay/恢复、模式隔离、Provider、Web 和失败分支门禁。
9. 首次真实第三方发送前保持外部客户副作用为 0；获得 Campaign 授权后只运行受控低频 Canary。

完成后更新 CURRENT_STATUS_AND_PLAN.md，汇报真实 lineage、receipt、失败矩阵、测试、已知限制和
下一里程碑；不得只在对话中声明完成。
```

---

## 24. 实施前待冻结项

这些是 Showra 产品和平台建设责任，不是每个工厂的专业配置题：

1. Slice 1 锁定的 PydanticAI 2.24.x、Temporal Python SDK 1.31.x 基线及 lockfile；升级必须独立
   通过沙箱、Contract、Replay 和故障测试。
2. 本地/CI Temporal Server、DRY_RUN namespace/task queue、Worker 进程和健康检查命名。
3. `activation_epoch`、稳定 Workflow/Activity/Agent/toolset ID 与 versioned DTO 规则；首期 TeamRun
   使用 PINNED，Supervisor 使用 AUTO_UPGRADE + replay-safe patching。
4. TeamRun 默认最大 work items、Agent turns、tool calls、并发、token、成本、deadline 和重试上限。
5. PostgreSQL command/inbox/outbox、幂等键、domain revision 与 reconciliation 的事务语义。
6. Slice 2 冻结现有 50 商品的 Scenario manifest、content hash、目标区域、模拟覆盖和负向样本。
7. Slice 3 冻结四类模拟企业行为、页面模板、时间轴、随机 seed 和 DRY_RUN 通过阈值。
8. `CONNECTED_AI` 使用的模型、AI Gateway、数据保留、成本上限和网络 allowlist。
9. SANDBOX Provider 在进入 Slice 6 前冻结；LIVE Search/Page/Channel Provider、数据许可、发信身份、
   Shadow/Canary 范围和准入阈值必须作为进入 Slice 7 的评审门冻结，不能做到 Slice 7 中途再决定，
   也不能为推进早期 DRY_RUN 提前注入凭据。

Slice 3 不需要任何外部客户 Provider 或 LIVE 凭据。任何真实发送仍需完成 Slice 7
LiveAdmissionDecision、Slice 8 Canary 门禁并获得独立真实外发授权。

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
- `docs/growth/adr/0003-company-growth-team-and-production-equivalent-dry-run.md`：公司级团队与 Dry-run 产品决策；
- `docs/growth/adr/0004-pydanticai-temporal-company-team-runtime.md`：PydanticAI/Temporal 正式运行时决策；
- `experiments/growth_agent_sandbox/README.md`：可执行架构证据、验证命令和明确未证明项。
