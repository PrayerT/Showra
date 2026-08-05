# Showra Growth：工业采购机会发现系统

> Codex 工程规格 / Product & Engineering Specification  
> 文档版本：v0.1  
> 日期：2026-08-05  
> 状态：可进入 MVP 实施  
> 目标读者：Codex、产品负责人、后端工程师、前端工程师、AI 工程师、测试人员

---

## 0. Codex 执行摘要

本项目是从 Showra 产品数字化平台中拆分出的第二条产品线，暂定名称为 **Showra Growth**。

Showra Growth 的职责不是制作图册，而是：

> 从供应商提供的可信产品事实出发，动态建立行业与应用模型，发现潜在下游企业，收集公开或授权的需求信号，执行技术与商业准入判断，形成可解释的采购机会及下一步验证任务。

Codex 实施时必须遵守以下总原则：

1. 将 Showra Catalog 与 Showra Growth 视为两个独立业务域，通过稳定的数据契约连接。
2. 不预先穷举行业；实现通用的行业建模协议。
3. 将事实、推断、假设和未知项分开存储。
4. AI 生成的营销文案、场景图和历史推断不能反向充当事实证据。
5. 先执行硬门槛，再执行机会评分；总分不能覆盖技术不适配。
6. 机会评分只用于排序，不得表述为采购概率或成交概率。
7. 将确定性校验、状态转换、权限和审计放在服务端代码中，不交给大模型决定。
8. 所有面向外部使用的关键事实必须可追溯到证据对象或外部来源。
9. MVP 不实现自动群发，不抓取受限制的个人数据，不承诺采购需求已经存在。
10. 以电动工具厂和铁粉厂作为跨行业回归用例，证明方法论具备通用性。

---

## 1. 产品定义

### 1.1 产品定位

Showra Growth 是面向工厂、贸易商和工业供应商的“工业采购机会发现与销售验证平台”。

系统回答五个核心问题：

1. 供应商真正具备哪些可交付能力？
2. 这些能力可能适用于哪些产品、工艺和下游应用？
3. 哪些企业理论上具备采购适配性？
4. 哪些公开或授权信号表明该企业值得在当前阶段验证？
5. 销售下一步应验证什么、向谁验证、使用什么材料验证？

### 1.2 与 Showra Catalog 的关系

Showra Catalog 负责把仓库实物转化为可信产品事实、销售素材和询价页面；Showra Growth 消费这些事实，但不依赖 Catalog 的 UI 或工作流。

```text
Showra Catalog
  原始照片/标签/语音/检测报告/ERP
          ↓
Product Fact Contract
          ↓
Showra Growth
  能力模型/行业模型/目标账户/需求信号/采购机会
```

Showra Growth 还必须支持以下替代输入：

- Excel 或 CSV 产品表；
- PDF 产品目录；
- 厂家官网；
- 图片与检测报告；
- API 导入的结构化产品数据；
- 人工创建的供应商能力档案。

这保证 Growth 可以作为独立产品销售。

### 1.3 核心价值主张

对供应商：

- 从“泛找客户”转向“可解释的目标账户验证”；
- 减少销售研究、行业分析和客户筛选时间；
- 把产品事实转化为账户级技术方案；
- 记录从假设到送样、报价和订单的验证过程；
- 通过真实结果持续校准客户画像和评分规则。

### 1.4 非目标

MVP 明确不建设：

- 通用 CRM 的完整替代品；
- 全自动邮件、短信、私信或电话群发；
- 个人手机号、私人邮箱等受限制数据的抓取系统；
- 完整 ERP、WMS、采购、生产或财务模块；
- 营销图片、产品场景图和产品图册生产线；
- 对采购意向或成交概率的保证；
- 无证据支持的自动报价、材料适配或工程承诺；
- 大规模通用搜索引擎。

---

## 2. 用户与核心任务

### 2.1 主要角色

| 角色 | 主要任务 | 关键输出 |
|---|---|---|
| 工厂老板 | 判断新行业、新客户是否值得投入 | 市场假设、重点账户、机会漏斗 |
| 销售负责人 | 分配账户和跟进资源 | 账户分级、验证任务、进展状态 |
| 业务员 | 研究客户并开展一对一触达 | 客户档案、触达材料、下一步动作 |
| 产品/技术人员 | 验证技术适配和准入条件 | 硬门槛结果、缺失参数、送样要求 |
| 数据审核员 | 审核 AI 提取、外部来源和推断 | 事实确认、驳回、修订、审计记录 |
| 平台管理员 | 管理组织、模型、数据源和成本 | 权限、配额、任务运行、审计日志 |

### 2.2 核心用户故事

1. 作为销售负责人，我希望导入一组产品资料后得到结构化能力模型，并看到哪些字段有证据、哪些字段缺失。
2. 作为工厂老板，我希望系统在不了解该行业的情况下，动态建立产业链、应用和买家模型，而不是要求我选择预制行业模板。
3. 作为业务员，我希望看到目标企业为什么值得验证、证据是什么、仍有哪些不确定性。
4. 作为技术人员，我希望任何技术适配结论都列出所需参数和缺失项，避免销售过度承诺。
5. 作为审核员，我希望可以批准、驳回或修正 AI 生成的行业节点、关系和机会结论。
6. 作为销售负责人，我希望系统从送样、报价、失单结果中更新规则，但不能自动篡改已批准事实。

---

## 3. 领域原则

### 3.1 行业不可穷举，方法论必须通用

系统不将“电动工具”“铁粉”等行业写成业务代码分支。行业模型由以下通用步骤动态生成：

```text
产品事实
→ 可交付能力
→ 可采购输出
→ 下游应用
→ 生产工艺
→ 企业类型
→ 采购角色
→ 准入门槛
→ 需求信号
→ 转化路径
```

行业知识可以被缓存和复用，但缓存只是带版本、来源和有效期的研究成果，不是不可修改的系统常量。

### 3.2 事实分级

所有 Claim 必须使用以下类型之一：

| 类型 | 代码 | 定义 | 外部使用规则 |
|---|---|---|---|
| 已验证事实 | `VERIFIED_FACT` | 有原始证据或可靠外部来源直接支持 | 可使用，必须保留来源 |
| 有依据推断 | `SUPPORTED_INFERENCE` | 多项事实支持，但来源未直接声明 | 必须标注为推断 |
| 待验证假设 | `HYPOTHESIS` | 用于研究、筛选或销售验证的假设 | 不得表述为事实 |
| 未知 | `UNKNOWN` | 当前资料不足 | 必须生成补充任务 |

禁止把以下内容作为一级事实证据：

- AI 生成文案；
- AI 生成场景图；
- 没有来源的模型历史回答；
- 搜索结果标题但未读取正文；
- 无法追溯到原页面的聚合摘要；
- 销售人员未经确认的主观猜测。

### 3.3 硬门槛优先

硬门槛采用三态判断：

- `PASS`：已有足够证据证明兼容；
- `FAIL`：已有足够证据证明不兼容；
- `UNKNOWN`：证据不足，必须人工或外部验证。

决策规则：

```text
任一强制门槛 FAIL       → EXCLUDED
无 FAIL，但关键门槛 UNKNOWN → REVIEW
全部关键门槛 PASS        → 可进入评分与优先级队列
```

流量、企业规模、新闻热度、联系人可达性不能覆盖技术、合规、产能、区域或买家角色不兼容。

### 3.4 评分不是概率

机会分数是确定性的资源排序指标，不是成交概率。所有 UI、API 和报告必须使用“机会优先级分数”，不得使用“采购概率”“成交概率”等误导性字段名。

---

## 4. 核心业务流程

### 4.1 供应商冷启动

输入：产品图册、图片、标签、语音、检测报告、Excel、ERP 数据或官网。

流程：

1. 创建供应商档案。
2. 上传或引用原始证据。
3. AI 提取候选产品事实。
4. 运行格式、单位、枚举和冲突校验。
5. 人工审核重要事实。
6. 从多个产品事实归纳供应商能力。
7. 输出缺失字段和补充采集任务。

输出：`SupplierCapabilityProfile`。

### 4.2 动态行业建模

输入：已审核或带置信度的供应商能力档案。

流程：

1. 生成能力到应用的初始假设。
2. 制定研究问题与搜索计划。
3. 使用公开或授权数据检索应用、工艺、企业类型和准入要求。
4. 为每个行业节点与关系保存来源。
5. 识别冲突来源和知识缺口。
6. 生成买家角色、硬门槛和需求信号体系。
7. 进入人工审核。
8. 审核通过后发布一个有版本的行业模型。

输出：`IndustryModelVersion`。

### 4.3 目标账户发现

输入：供应商能力档案、已发布行业模型、区域和商业限制。

流程：

1. 根据账户画像生成候选企业查询。
2. 获取企业公开信息或授权商业数据。
3. 去重并完成企业主体归一化。
4. 识别企业在产业链中的角色。
5. 验证其产品、工艺或业务范围是否适配。
6. 保存正向、反向和未知证据。
7. 生成候选账户档案。

输出：`TargetAccount` 和 `AccountEvidence`。

### 4.4 需求信号研究

支持的信号类型包括但不限于：

- 扩产、新建基地、项目备案；
- 新产品、新品类、新市场；
- 招标或供应商招募；
- 招聘采购、研发、质量、供应链岗位；
- 出口增长、渠道扩张；
- 融资、并购、上市募投；
- 认证变化；
- 供应链中断或替代需求；
- 官网产品线与工厂能力变化。

所有信号都只能证明“值得验证”，不能直接证明当前采购。

### 4.5 机会筛选与评分

依次执行：

1. 买家角色门槛；
2. 产品或工艺适配门槛；
3. 技术规格门槛；
4. 认证与合规门槛；
5. 产能、MOQ、交期和区域门槛；
6. 竞争方/合作方角色判断；
7. 机会优先级评分；
8. 人工审核；
9. 生成下一步验证动作。

### 4.6 账户级触达准备

系统不直接群发。系统生成：

- 目标账户简报；
- 适配产品与证据摘要；
- 需要向客户确认的问题；
- 一对一价值假设；
- 技术资料包、选品页或送样建议；
- 推荐接触角色；
- 禁止使用或证据不足的表述。

只有 `QUALIFIED` 且外部表述通过审核的机会可以进入触达准备。

### 4.7 结果反馈

支持以下标准结果事件：

- `ACCOUNT_VERIFIED`
- `WRONG_ACCOUNT_TYPE`
- `NO_CURRENT_DEMAND`
- `TECHNICAL_MISMATCH`
- `CONTACT_ESTABLISHED`
- `SAMPLE_REQUESTED`
- `SAMPLE_SENT`
- `TRIAL_PASSED`
- `TRIAL_FAILED`
- `QUOTE_REQUESTED`
- `QUOTE_SENT`
- `SUPPLIER_ONBOARDING`
- `WON`
- `LOST`

模型校准必须基于这些真实结果事件，而不是邮件打开率或页面浏览量单独判断。

---

## 5. 状态机

### 5.1 行业模型状态

```text
DRAFT
  → RESEARCHING
  → REVIEW
  → APPROVED
  → STALE
  → RESEARCHING

任意未发布状态 → ARCHIVED
```

约束：

- 只有 `APPROVED` 版本可以用于正式账户评分。
- 修改已发布模型时必须创建新版本。
- 来源过期、关键标准变化或人工标记后进入 `STALE`。
- 旧版本必须可追溯，不允许覆盖式修改。

### 5.2 机会状态

```text
DISCOVERED
  → SCREENING
  → REVIEW
  → QUALIFIED
  → ENGAGEMENT_READY
  → CONTACTED
  → VALIDATING
  → QUOTED
  → WON

任意活动状态 → LOST
任意筛选状态 → EXCLUDED
QUALIFIED/CONTACTED/VALIDATING → PAUSED
PAUSED → QUALIFIED 或 CONTACTED
```

关键约束：

- `EXCLUDED` 必须包含门槛失败原因。
- `REVIEW` 不允许生成自动发送任务。
- `QUALIFIED` 必须引用行业模型版本、评分卡和全部关键门槛结果。
- `WON` 必须有人工确认的业务结果事件。

---

## 6. 机会评分规范

### 6.1 评分构成

沿用已验证的 100 分结构：

| 维度 | 分值 | 含义 |
|---|---:|---|
| 产品/工艺适配 | 0–35 | 供应商能力与目标企业产品、工艺的适配程度 |
| 需求信号强度 | 0–30 | 公开或授权信号对“值得验证”的支持程度 |
| 信号新鲜度 | 0–15 | 信号距当前时间及其可能所在采购周期 |
| 账户价值 | 0–10 | 规模、战略价值、复购潜力与示范价值 |
| 可触达性 | 0–10 | 官方商务渠道、公开组织角色和可执行入口 |

```text
total_score = product_fit
            + demand_signal
            + freshness
            + account_value
            + reachability
```

### 6.2 初始决策规则

```text
product_fit < 20                  → EXCLUDED
关键硬门槛存在 UNKNOWN            → REVIEW
total_score >= 75 且 signal >= 20 → A / PRIORITY
total_score >= 60                 → B / VERIFY_FIRST
其他                              → OBSERVE
```

所有分项必须保存：

- 分数；
- 计算版本；
- 规则版本；
- 证据 ID；
- 解释；
- 计算时间；
- 人工调整及原因。

### 6.3 分数使用边界

- 不跨不同供应商直接比较绝对分数，除非评分规则和行业模型一致。
- 不把高信号、低适配企业提升为可行动机会。
- 不将网站访问、新闻数量或企业热度直接等同于采购意向。
- 任何人工改分必须记录原分、改后分和业务理由。

---

## 7. 领域数据模型

### 7.1 核心实体

#### Organization

```text
id: UUID
name: string
slug: string
type: SUPPLIER | CUSTOMER | PLATFORM
status: ACTIVE | SUSPENDED
created_at / updated_at
```

#### SupplierProfile

```text
id: UUID
organization_id: FK
legal_name: string
regions: string[]
business_modes: OEM | ODM | OWN_BRAND | MATERIAL_SUPPLIER | TRADER[]
supported_languages: string[]
commercial_constraints: JSONB
status: DRAFT | REVIEW | APPROVED
```

#### EvidenceObject

```text
id: UUID
organization_id: FK
source_type: PHOTO | LABEL | AUDIO | PDF | COA | CERTIFICATE | ERP | WEBSITE | PUBLIC_SOURCE
storage_uri: string
source_url: string nullable
content_hash: string
captured_at: datetime nullable
accessed_at: datetime nullable
mime_type: string
metadata: JSONB
created_by: FK nullable
```

#### Claim

```text
id: UUID
subject_type: string
subject_id: UUID
predicate: string
value: JSONB
unit: string nullable
epistemic_type: VERIFIED_FACT | SUPPORTED_INFERENCE | HYPOTHESIS | UNKNOWN
confidence: decimal(0..1)
review_status: PENDING | APPROVED | REJECTED | SUPERSEDED
valid_from / valid_to: datetime nullable
created_by_type: HUMAN | AI | IMPORT
```

#### ClaimEvidence

```text
claim_id: FK
evidence_id: FK
support_type: SUPPORTS | CONTRADICTS | CONTEXT_ONLY
locator: JSONB
excerpt_hash: string nullable
```

#### Capability

```text
id: UUID
supplier_id: FK
capability_type: MATERIAL | PROCESS | EQUIPMENT | QUALITY | CAPACITY | COMMERCIAL | CERTIFICATION
name: string
normalized_key: string
parameters: JSONB
status: SUPPORTED | UNSUPPORTED | UNKNOWN
```

#### IndustryModel

```text
id: UUID
name: string
scope: string
status: DRAFT | RESEARCHING | REVIEW | APPROVED | STALE | ARCHIVED
current_version_id: FK nullable
created_for_supplier_id: FK nullable
```

#### IndustryModelVersion

```text
id: UUID
industry_model_id: FK
version: integer
input_snapshot: JSONB
method_version: string
status: DRAFT | REVIEW | APPROVED | SUPERSEDED
published_at: datetime nullable
valid_until: datetime nullable
```

#### IndustryNode

```text
id: UUID
model_version_id: FK
node_type: CAPABILITY | OUTPUT | APPLICATION | PROCESS | SEGMENT | BUYER_ROLE | GATE | SIGNAL_TYPE
name: string
normalized_key: string
attributes: JSONB
epistemic_type: enum
confidence: decimal
```

#### IndustryEdge

```text
id: UUID
model_version_id: FK
source_node_id: FK
relation_type: string
target_node_id: FK
epistemic_type: enum
confidence: decimal
explanation: text
```

#### TargetAccount

```text
id: UUID
organization_id: FK
legal_name: string
normalized_name: string
registration_region: string nullable
website: string nullable
account_type: BUYER | DISTRIBUTOR | BRAND | OEM | ODM | COMPETITOR | PARTNER | UNKNOWN
identity_keys: JSONB
profile: JSONB
```

#### DemandSignal

```text
id: UUID
target_account_id: FK
signal_type: string
title: string
description: text
event_date: date nullable
observed_at: datetime
source_evidence_id: FK
freshness_score: integer
confidence: decimal
status: ACTIVE | EXPIRED | REJECTED
```

#### Opportunity

```text
id: UUID
supplier_id: FK
target_account_id: FK
industry_model_version_id: FK
status: enum
priority_band: A | B | OBSERVE | EXCLUDED
total_score: integer
scorecard_version: string
value_hypothesis: text
next_validation_action: text
owner_id: FK nullable
```

#### GateResult

```text
id: UUID
opportunity_id: FK
gate_key: string
result: PASS | FAIL | UNKNOWN
required: boolean
explanation: text
evidence_ids: UUID[]
evaluated_by_type: HUMAN | RULE | AI
```

#### OpportunityScoreComponent

```text
id: UUID
opportunity_id: FK
dimension: PRODUCT_FIT | DEMAND_SIGNAL | FRESHNESS | ACCOUNT_VALUE | REACHABILITY
score: integer
max_score: integer
explanation: text
evidence_ids: UUID[]
rule_version: string
```

#### EngagementPlay

```text
id: UUID
opportunity_id: FK
buyer_role: string
offer_type: TECHNICAL_REVIEW | SAMPLE | DFM | COST_REDUCTION | SECOND_SOURCE | CHANNEL_PROPOSAL
approved_claim_ids: UUID[]
questions: JSONB
draft_content: JSONB
review_status: PENDING | APPROVED | REJECTED
```

#### OutcomeEvent

```text
id: UUID
opportunity_id: FK
event_type: enum
occurred_at: datetime
payload: JSONB
source: HUMAN | CRM | API
created_by: FK nullable
```

#### ResearchJob

```text
id: UUID
organization_id: FK
job_type: EXTRACT_FACTS | BUILD_CAPABILITIES | BUILD_INDUSTRY_MODEL | DISCOVER_ACCOUNTS | RESEARCH_SIGNALS | SCREEN_ACCOUNT | GENERATE_PLAY
status: QUEUED | RUNNING | WAITING_REVIEW | SUCCEEDED | FAILED | CANCELLED
input: JSONB
output: JSONB nullable
provider_usage: JSONB
error_code: string nullable
idempotency_key: string
```

#### AuditEvent

```text
id: UUID
organization_id: FK
actor_type: USER | SYSTEM | AI
actor_id: string nullable
action: string
entity_type: string
entity_id: UUID
before: JSONB nullable
after: JSONB nullable
created_at: datetime
```

### 7.2 数据约束

- 所有业务主键使用 UUID。
- 所有表具有 `created_at` 和 `updated_at`，不可变事件表除外。
- 组织数据必须通过 `organization_id` 隔离。
- Claim 没有 ClaimEvidence 时不得被批准为 `VERIFIED_FACT`，人工直接确认除外，但必须记录确认人和理由。
- IndustryEdge 必须至少引用一个 Claim 或 EvidenceObject。
- Opportunity 进入 `QUALIFIED` 前必须有完整 GateResult 集合。
- 所有 AI 结构化输出必须先通过 JSON Schema 和领域校验器。
- EvidenceObject 使用内容哈希去重；来源 URL 不是唯一标识。

---

## 8. 系统架构

### 8.1 技术选型

与现有技术栈保持一致：

- 后端：Django、Django REST Framework；
- 异步任务：Celery；
- 任务与缓存：Redis；
- 数据库：PostgreSQL；
- 语义检索：MVP 使用 PostgreSQL 全文检索，必要时增加 pgvector；
- 前端：React、Vite、TypeScript；
- 文件存储：Amazon S3；
- 部署：Docker、AWS ECS/Fargate；
- 数据库托管：Amazon RDS PostgreSQL；
- 日志与指标：CloudWatch 或兼容 OpenTelemetry 的实现；
- AI 模型：通过统一 AI Gateway 接入 DashScope，禁止业务模块直接依赖具体模型名称。

Flutter 移动端不属于 Growth MVP；产品事实采集继续由 Showra Catalog 提供。

### 8.2 架构原则

- MVP 采用模块化单体，不提前拆微服务。
- 领域模块之间通过服务层和事件契约交互，禁止跨模块直接操作内部表。
- 所有长时间研究任务异步执行。
- AI Gateway 负责模型路由、结构化输出、重试、成本、日志和内容脱敏。
- 外部研究 Provider 通过统一适配器接入。
- 业务写操作使用幂等键。
- 核心状态转换必须经过 Domain Service。

### 8.3 后端建议目录

```text
backend/
├── manage.py
├── config/
│   ├── settings/
│   ├── urls.py
│   ├── celery.py
│   └── logging.py
├── apps/
│   ├── organizations/
│   ├── suppliers/
│   ├── evidence/
│   ├── claims/
│   ├── capabilities/
│   ├── industry_models/
│   ├── accounts/
│   ├── signals/
│   ├── opportunities/
│   ├── engagement/
│   ├── outcomes/
│   ├── research_jobs/
│   ├── ai_gateway/
│   ├── source_providers/
│   └── audit/
├── common/
│   ├── enums.py
│   ├── exceptions.py
│   ├── pagination.py
│   ├── idempotency.py
│   └── observability.py
└── tests/
    ├── fixtures/
    ├── contract/
    ├── integration/
    └── regression/
```

每个 Django app 至少采用：

```text
app/
├── models.py
├── services.py
├── selectors.py
├── serializers.py
├── views.py
├── urls.py
├── tasks.py
├── schemas.py
├── admin.py
└── tests/
```

其中：

- `services.py` 负责写操作、状态转换和事务；
- `selectors.py` 负责复杂查询；
- `schemas.py` 负责 AI 或外部 Provider 的结构化契约；
- View 不直接承载业务规则。

### 8.4 前端建议目录

```text
frontend/
├── src/
│   ├── app/
│   ├── api/
│   ├── components/
│   ├── features/
│   │   ├── supplier-profile/
│   │   ├── evidence-review/
│   │   ├── capability-model/
│   │   ├── industry-model/
│   │   ├── account-discovery/
│   │   ├── opportunity-pipeline/
│   │   ├── engagement-review/
│   │   └── research-jobs/
│   ├── hooks/
│   ├── routes/
│   ├── types/
│   └── utils/
├── tests/
└── e2e/
```

### 8.5 Showra Catalog 接口边界

Growth 仅依赖版本化的 Product Fact API：

```json
{
  "supplier_id": "uuid",
  "snapshot_id": "uuid",
  "generated_at": "2026-08-05T00:00:00Z",
  "products": [
    {
      "product_id": "uuid",
      "name": "还原铁粉",
      "facts": [
        {
          "key": "iron_content",
          "value": 98,
          "unit": "%",
          "epistemic_type": "VERIFIED_FACT",
          "evidence_ids": ["uuid"]
        }
      ]
    }
  ]
}
```

Growth 保存输入快照 ID，不对 Catalog 原始事实执行静默修改。

---

## 9. AI Gateway 与 Agent 工作流

### 9.1 模型能力接口

业务代码依赖能力，不依赖模型名称：

```python
class AIProvider(Protocol):
    def extract_structured(self, request: ExtractionRequest) -> ExtractionResult: ...
    def reason_structured(self, request: ReasoningRequest) -> ReasoningResult: ...
    def summarize_grounded(self, request: GroundedSummaryRequest) -> SummaryResult: ...
    def embed(self, texts: list[str]) -> list[list[float]]: ...
```

AI Gateway 必须实现：

- Provider 与模型配置；
- JSON Schema 约束；
- 超时、有限重试和失败分类；
- Token/调用次数/成本记录；
- Prompt 版本；
- 输入输出审计；
- 组织级配额；
- 敏感信息脱敏；
- 可替换模型回归测试。

### 9.2 AI 可执行任务

AI 适合执行：

- 图片、语音、PDF 和网页中的候选事实提取；
- 同义词、单位和产品分类标准化建议；
- 从产品事实生成能力假设；
- 生成行业研究问题和查询计划；
- 构建应用、工艺、企业类型之间的候选关系；
- 对外部资料做带来源摘要；
- 生成账户适配解释；
- 生成下一步验证问题；
- 在批准事实范围内生成账户级触达草稿。

### 9.3 AI 不得决定的任务

以下任务必须由确定性代码或人工完成：

- 权限判断；
- 组织数据隔离；
- 状态转换是否合法；
- JSON 和领域约束校验；
- 硬门槛最终状态；
- 总分计算；
- 是否允许外发；
- 证据是否缺失；
- 计费、配额和退款；
- 审计记录；
- 删除或覆盖已批准事实。

### 9.4 Agent 流程定义

MVP 不使用不可控的无限自治 Agent。所有工作流都必须：

- 有明确输入 Schema；
- 有最大步骤数；
- 有最大检索次数；
- 有预算；
- 有截止时间；
- 有中间产物；
- 可暂停审核；
- 可重放；
- 可取消；
- 输出结构化结果。

建议工作流：

```text
CapabilityBuilder
  输入：ProductFactSnapshot
  输出：CapabilityProfileDraft

IndustryResearchPlanner
  输入：CapabilityProfile
  输出：ResearchPlan

IndustryModelBuilder
  输入：CapabilityProfile + ResearchEvidence
  输出：IndustryModelDraft

AccountDiscoveryAgent
  输入：ApprovedIndustryModel + Constraints
  输出：AccountCandidates

AccountScreeningAgent
  输入：Supplier + Account + Evidence
  输出：GateHypotheses + ScoreComponentDrafts

EngagementComposer
  输入：QualifiedOpportunity + ApprovedClaims
  输出：EngagementPlayDraft

ClaimAuditor
  输入：ExternalDraft + Claims + Evidence
  输出：UnsupportedClaims + SafeDraft
```

---

## 10. 外部数据与合规边界

### 10.1 可使用来源

- 企业官网和官方产品页；
- 政府项目、备案、环评和公开公告；
- 招投标公开信息；
- 企业公开招聘；
- 展会和协会公开名录；
- 新闻媒体原始报道；
- 依法获得授权的工商、企业和联系人数据服务；
- 客户主动提供的数据。

### 10.2 来源记录

每个外部来源至少保存：

```text
url
source_domain
title
publisher
published_at
accessed_at
content_hash
relevant_locator
license_or_access_basis
```

页面更新后不得覆盖旧证据，应创建新的 EvidenceObject。

### 10.3 禁止行为

- 绕过登录、验证码、访问控制或反爬限制；
- 抓取非公开个人联系方式；
- 把第三方数据库内容重新公开分发；
- 未经审核自动批量发送商业信息；
- 把项目、扩产、招聘直接宣称为采购事实；
- 使用无法回溯的搜索摘要支持关键结论。

---

## 11. API 设计

统一前缀：`/api/v1/growth/`

### 11.1 供应商与证据

```text
POST   /suppliers/
GET    /suppliers/{id}/
POST   /suppliers/{id}/fact-snapshots/import/
GET    /suppliers/{id}/capabilities/
POST   /suppliers/{id}/capabilities/generate/
POST   /capabilities/{id}/review/

POST   /evidence/
GET    /evidence/{id}/
GET    /claims/?subject_type=&subject_id=
POST   /claims/{id}/review/
```

### 11.2 行业模型

```text
POST   /industry-models/
GET    /industry-models/{id}/
POST   /industry-models/{id}/research/
GET    /industry-models/{id}/versions/{version}/
POST   /industry-models/{id}/versions/{version}/review/
POST   /industry-models/{id}/versions/{version}/publish/
POST   /industry-models/{id}/refresh/
```

### 11.3 账户与信号

```text
POST   /account-discovery-jobs/
GET    /accounts/
GET    /accounts/{id}/
POST   /accounts/{id}/merge/
POST   /accounts/{id}/signals/research/
GET    /accounts/{id}/signals/
```

### 11.4 机会与触达

```text
POST   /opportunities/screen/
GET    /opportunities/
GET    /opportunities/{id}/
POST   /opportunities/{id}/rescore/
POST   /opportunities/{id}/transition/
POST   /opportunities/{id}/review/
POST   /opportunities/{id}/engagement-play/
POST   /engagement-plays/{id}/review/
POST   /opportunities/{id}/outcomes/
```

### 11.5 任务

```text
GET    /research-jobs/
GET    /research-jobs/{id}/
POST   /research-jobs/{id}/cancel/
POST   /research-jobs/{id}/retry/
```

### 11.6 异步任务响应

创建长任务统一返回：

```json
{
  "job_id": "uuid",
  "status": "QUEUED",
  "idempotency_key": "string",
  "status_url": "/api/v1/growth/research-jobs/uuid/"
}
```

### 11.7 错误结构

```json
{
  "code": "INDUSTRY_MODEL_NOT_APPROVED",
  "message": "当前行业模型尚未通过审核，不能用于正式机会评分。",
  "details": {},
  "request_id": "uuid"
}
```

---

## 12. 前端信息架构

### 12.1 页面

1. 供应商概览
2. 产品事实与证据审核
3. 工厂能力模型
4. 行业模型画布
5. 研究任务中心
6. 目标账户列表
7. 账户详情与证据档案
8. 机会筛选与评分解释
9. 机会看板
10. 触达方案审核
11. 结果事件与复盘
12. 数据源、模型和配额设置

### 12.2 行业模型画布

第一版不实现自由拖拽图编辑器。使用可审核的分层列表：

```text
能力
  → 可采购输出
    → 下游应用
      → 企业类型
        → 采购角色
          → 门槛与需求信号
```

每个节点展示：

- 名称和类型；
- 事实等级；
- 置信度；
- 来源数量；
- 支持与反对证据；
- 审核状态；
- 缺失验证项。

后续再增加图可视化。

### 12.3 机会详情页

必须同时展示：

- 为什么匹配；
- 为什么现在值得验证；
- 哪些结论已经证实；
- 哪些只是推断；
- 哪些门槛尚未确认；
- 为什么得到当前分数；
- 为什么被排除或进入审核；
- 推荐的下一步验证动作；
- 所有外部来源。

---

## 13. 权限与审计

### 13.1 初始角色

| 角色 | 权限 |
|---|---|
| `ORG_ADMIN` | 组织设置、用户、数据源、模型、全部审核 |
| `SALES_MANAGER` | 账户、机会、任务分配、触达审核、结果查看 |
| `SALES_REP` | 分配账户、验证任务、草稿创建、结果录入 |
| `TECH_REVIEWER` | 技术事实、硬门槛、送样和适配审核 |
| `DATA_REVIEWER` | 证据、Claim、行业模型审核 |
| `VIEWER` | 只读 |

### 13.2 必须审计的操作

- 产品事实和 Claim 的批准、驳回和修改；
- 行业模型发布；
- 账户合并；
- 硬门槛人工覆盖；
- 机会分数人工调整；
- 状态转换；
- 触达内容批准；
- 结果事件创建和撤销；
- 数据导出；
- AI Prompt 或规则版本切换。

---

## 14. 可观测性与成本控制

### 14.1 指标

系统指标：

- API 延迟、错误率；
- 任务成功率、重试率、平均运行时间；
- Provider 错误率；
- 每组织 AI 调用量、Token 和成本；
- 外部来源成功率和重复率；
- JSON Schema 验证失败率。

产品指标：

- 供应商冷启动完成时间；
- Claim 审核通过率；
- 行业模型审核通过率；
- 候选账户到 `QUALIFIED` 的比例；
- `REVIEW` 原因分布；
- 排除原因分布；
- 送样、报价、准入和订单结果；
- 每个有效机会的综合成本。

### 14.2 成本护栏

- 每种 ResearchJob 配置最大查询次数和 Token 预算；
- 相同输入和版本优先命中缓存；
- 文档按内容哈希去重；
- 长文先检索相关段落，再进行模型处理；
- 低价值账户不进入深度研究；
- 失败重试有上限，禁止无限循环；
- 所有模型调用必须记录 `purpose` 和 `job_id`。

---

## 15. MVP 实施阶段

### Phase 0：工程基线

交付：

- Django/React 项目基线；
- PostgreSQL、Redis、Celery；
- 组织隔离和基础 RBAC；
- API 错误规范；
- Docker 本地环境；
- CI：lint、类型检查、单元测试、迁移检查；
- 根目录与 Growth 子项目 `AGENTS.md`、`docs/growth/PROJECT_SPEC.md` 和 ADR 目录。

验收：

- 一条命令启动本地环境；
- 后端、Worker、前端、数据库健康检查通过；
- CI 在空功能基线上通过。

### Phase 1：可信事实与能力模型

交付：

- SupplierProfile、EvidenceObject、Claim、Capability；
- Product Fact Snapshot 导入；
- Claim 审核；
- 能力模型生成任务；
- 事实/推断/假设/未知的 UI 标识。

验收：

- 可以导入铁粉和电动工具测试图册；
- AI 生成内容不能成为 `VERIFIED_FACT`；
- 关键 Claim 可以追溯到证据；
- 缺失字段会生成验证任务。

### Phase 2：动态行业模型

交付：

- IndustryModel 与版本；
- 研究计划、来源保存、节点和关系；
- 审核、发布和过期机制；
- 行业模型分层视图。

验收：

- 不使用行业硬编码，分别从电动工具和铁粉输入生成模型；
- 两个模型均包含应用、账户类型、买家角色、硬门槛和信号；
- 所有关键关系存在证据或被标记为假设；
- 未批准模型不能用于正式评分。

### Phase 3：账户发现与需求信号

交付：

- TargetAccount、DemandSignal、去重；
- 外部 Provider 接口；
- 账户发现和信号研究任务；
- 账户证据档案。

验收：

- 每个测试供应商生成至少 20 个候选账户；
- 企业主体去重准确；
- 信号保留来源、日期和证据边界；
- 扩产信号不会被表述为采购订单。

### Phase 4：机会筛选与评分

交付：

- Opportunity、GateResult、ScoreComponent；
- 硬门槛引擎；
- 100 分评分引擎；
- 状态机和审核；
- 机会列表与详情页。

验收：

- 适配分低于 20 的高热度账户仍被排除；
- 关键参数缺失进入 `REVIEW`；
- 分数计算完全确定且可回放；
- UI 可解释每个分项及其证据。

### Phase 5：触达准备与结果反馈

交付：

- EngagementPlay；
- 账户级材料草稿；
- Claim 审计；
- OutcomeEvent；
- 基础机会看板和转化报表。

验收：

- 只有批准的 Claim 可以进入外部材料；
- `REVIEW` 和 `EXCLUDED` 不生成可发送任务；
- 可以记录送样、报价、准入、赢单和失单；
- 反馈不会自动修改已批准事实。

### Phase 6：生产加固

交付：

- 配额、成本、可观测性；
- 数据导出与删除；
- 备份恢复；
- 安全测试；
- 模型和 Prompt 回归；
- AWS 部署配置。

---

## 16. 测试与验证

### 16.1 固定回归案例 A：电动工具厂

输入特征：

- 成品工厂；
- 具备 OEM/ODM、无刷产品、电池平台或装配能力；
- 下游消费需求通过品牌商、进口商、零售商和经销商传导；
- 采购关注认证、MOQ、目标成本、专利和交付。

必须验证：

- 系统能够识别渠道型 B2B 账户，而不是直接面向零散消费者；
- 能区分品牌商、渠道商、经销商和竞争工厂；
- 触达建议偏向选品、系列化、渠道方案和 OEM/ODM 合作。

### 16.2 固定回归案例 B：铁粉厂

输入特征：

- 工业原材料供应商；
- 具备牌号、粒径、纯度、产能、包装和 COA 信息；
- 下游可能涉及粉末冶金、焊材或其他工艺；
- 采购依赖技术资格、样品、小试和批次稳定性。

必须验证：

- 系统优先生成技术门槛和缺失参数；
- 不能仅凭“铁粉”名称断言适配粉末冶金；
- 触达建议偏向技术资料、送样和试验，而不是泛目录推广。

### 16.3 关键负向测试

1. 账户扩产新闻很新，但产品明显不适配：结果必须 `EXCLUDED`。
2. 产品适配很高，但没有近期信号：可以进入观察，不得宣称采购意向。
3. 技术规格缺失：必须 `REVIEW`，不能自动通过。
4. AI 生成文案写有某认证，但原始证据没有：Claim 必须被拒绝。
5. 同一新闻被多个聚合站转载：应去重为同一信号簇。
6. 页面内容更新：保留旧证据并创建新版本。
7. 人工改分：必须产生 AuditEvent。
8. 不同组织访问同一机会：必须被权限层阻止。
9. 重复提交相同 ResearchJob：幂等返回原任务。
10. 模型返回非法 JSON：任务失败或修复重试，不写入领域表。

### 16.4 验证分层

- 单元测试：状态机、门槛、分数、数据约束；
- Contract 测试：Product Fact、AI Gateway、Source Provider；
- 集成测试：从证据导入到机会生成；
- 回归测试：电动工具和铁粉；
- E2E：审核、发布、评分、触达准备和结果反馈；
- 人工评测：行业模型合理性、证据忠实度、账户适配解释。

---

## 17. Codex 项目适配

### 17.1 Monorepo 目录

```text
Showra/
├── AGENTS.md
├── docs/
│   └── growth/
│       ├── PROJECT_SPEC.md
│       ├── architecture/
│       ├── adr/
│       └── api/
├── services/
│   ├── api/                 # Showra Catalog API
│   └── growth_api/          # Growth 独立 Django 服务
├── apps/
│   ├── admin_web/           # Showra Catalog 管理端
│   ├── showroom_web/        # Showra Catalog 买家端
│   ├── mobile_flutter/      # Showra Catalog 采集端
│   └── growth_web/          # Growth 独立 React 前端
├── packages/
│   ├── contracts/           # Product Fact 等版本化共享契约
│   └── ui/
├── infra/
├── Makefile
└── .env.example
```

Catalog 与 Growth 位于同一仓库以共享上下文、契约和本地基础设施，但保持独立部署单元。Growth 不得直接导入 Catalog 领域代码或读取 Catalog 数据表；跨域数据只通过版本化 API 与共享契约传递。

### 17.2 AGENTS.md 必须包含

- 项目定位和非目标；
- 可信证据和事实等级规则；
- 硬门槛优先规则；
- 后端与前端目录约定；
- 本地启动、迁移、测试、lint 和构建命令；
- 不得修改的生成文件或外部接口；
- 数据迁移纪律；
- 安全与合规边界；
- Definition of Done；
- 当前 Phase 和允许实现的范围。

### 17.3 可选项目 Skill

可以在仓库内创建：

```text
.agents/skills/showra-industrial-opportunity/
├── SKILL.md
├── references/
│   ├── evidence-standard.md
│   ├── industry-model-protocol.md
│   ├── opportunity-scoring.md
│   └── source-policy.md
├── scripts/
│   ├── validate_claims.py
│   ├── score_opportunity.py
│   └── run_regression.py
└── assets/
    ├── industry-model.schema.json
    └── opportunity-case.schema.json
```

Skill 只承载通用方法和确定性验证脚本，不存放无限增长的行业知识。行业模型存储在业务数据库中。

### 17.4 Codex 工作纪律

Codex 每个实施任务必须：

1. 先读取根目录 `AGENTS.md` 和本规格相关章节。
2. 检查现有代码和未提交改动，避免覆盖无关工作。
3. 给出文件级实施计划。
4. 一次只完成一个有验收标准的垂直切片。
5. 模型变更同时创建迁移、序列化、服务和测试。
6. 状态转换通过服务层，不在 View 或 Serializer 内散落规则。
7. AI 输出先落暂存结构，通过验证后才能写领域表。
8. 新增外部 Provider 时必须实现 Contract 测试。
9. 完成后运行与改动相关的最小充分测试集。
10. 汇报修改文件、测试结果、已知限制和下一步。

### 17.5 推荐的首批 Codex 任务

#### Task 001：初始化工程

```text
根据 docs/growth/PROJECT_SPEC.md Phase 0，在 services/growth_api 与 apps/growth_web 初始化 Django、React、PostgreSQL、Redis、Celery 和 Docker 环境。
只完成工程基线、健康检查、CI 和基础组织模型，不实现业务功能。
```

#### Task 002：实现证据与 Claim

```text
实现 EvidenceObject、Claim、ClaimEvidence、审核服务和审计事件。
确保 VERIFIED_FACT 必须具有可接受证据或人工确认记录。
添加单元测试和 API 测试。
```

#### Task 003：实现 Product Fact 导入

```text
实现版本化 Product Fact Snapshot 导入接口、Schema 校验、幂等和错误报告。
不得静默修正上游数据；标准化建议以候选 Claim 保存。
```

#### Task 004：实现能力模型

```text
实现 Capability 模型、生成任务和人工审核页面。
使用 AI Gateway 协议，不直接绑定具体 DashScope 模型。
```

#### Task 005：实现动态行业模型骨架

```text
实现 IndustryModel、Version、Node、Edge、状态机、审核和发布。
本任务不接真实网页研究，只使用 fixture 验证电动工具与铁粉能够生成不同模型。
```

#### Task 006：实现硬门槛和评分引擎

```text
实现 GateResult、ScoreComponent 和 Opportunity 状态机。
评分必须为纯函数，并加入电动工具、铁粉和高热度低适配负向回归测试。
```

---

## 18. Definition of Done

一个功能只有同时满足以下条件才算完成：

- 业务行为符合本规格；
- 数据库迁移可正向执行；
- 权限与组织隔离已覆盖；
- API Schema 和错误结构稳定；
- 关键业务规则存在单元测试；
- 至少一个集成或 Contract 测试覆盖主路径；
- 事实、推断、假设和未知项在 UI 中可区分；
- 关键结果可追溯到证据；
- 状态转换和人工覆盖已审计；
- 任务具备幂等、超时和有限重试；
- 日志不泄露敏感数据；
- 文档和 AGENTS.md 与实现一致；
- 相关 lint、类型检查、测试和构建通过。

---

## 19. MVP 成功标准

MVP 不以订单金额作为唯一验收，因为冷启动尚不足以证明成交因果。首阶段成功标准为：

### 产品层

- 两类差异显著的供应商可以使用同一套行业建模流程；
- ≥90% 的关键外部结论能够追溯到来源或明确标记为假设；
- 100% 的 `QUALIFIED` 机会具备完整硬门槛记录；
- 评分结果可确定性重放；
- AI 生成内容不会进入事实证据闭环。

### 业务验证层

- 每个试点供应商生成 20–50 个候选账户；
- 人工审核后，至少 30% 候选账户被判定为“值得进一步验证”；
- 销售可以在 10 分钟内理解单个账户的适配理由、证据和下一步；
- 30 天试点至少产生可记录的账户确认、技术沟通、送样或报价事件；
- 能明确区分“账户识别有效”和“采购机会已证实”。

上述比例仅作为 MVP 假设，需要通过真实试点校准，不能对外作为既有业绩宣传。

---

## 20. 主要风险与处置

| 风险 | 影响 | 初始处置 |
|---|---|---|
| 产品资料不足 | 行业模型建立在弱事实之上 | 强制显示缺失字段并进入 REVIEW |
| AI 过度推断 | 错误客户和错误承诺 | Claim 分级、证据审计、人工审核 |
| 外部信号误读 | 把扩产误认为采购 | 固定证据边界文案和负向测试 |
| 行业模型失效 | 使用过期标准和应用关系 | 版本、有效期、STALE 和刷新任务 |
| 数据成本过高 | 单个账户研究无法商业化 | 分级研究、预算、缓存和停止条件 |
| 账户去重失败 | 重复触达和错误归属 | 企业主体归一化与人工合并 |
| 销售不采用 | 输出停留在研究报告 | 强制生成下一步验证任务并记录结果 |
| 产品范围膨胀 | 变成 CRM、爬虫和营销平台混合体 | 坚持非目标与阶段边界 |

---

## 21. 实施决策记录

当前版本作出以下默认决策：

1. 项目暂名 `Showra Growth`，可在商业验证后重新命名。
2. 采用 Showra Monorepo 内的独立部署单元；允许共用身份体系、本地基础设施和 Product Fact API，但禁止跨域直接访问内部数据表。
3. 后端采用 Django 模块化单体，暂不拆微服务。
4. 前端采用 React + Vite + TypeScript。
5. AI 通过 Provider 抽象接入 DashScope。
6. 首版使用 PostgreSQL 搜索能力，不引入 OpenSearch。
7. 不硬编码行业；电动工具和铁粉只作为 fixtures 和回归用例。
8. 不在 MVP 中自动发送商业消息。
9. 行业模型、评分规则、Prompt 和来源均版本化。
10. 人工审核是首版产品能力，不视为临时补丁。

---

## 22. Codex 启动提示词

本文件位于仓库 `docs/growth/PROJECT_SPEC.md`。创建根目录与 Growth 子项目 `AGENTS.md` 后，可以使用以下任务启动：

```text
请先完整阅读根目录 AGENTS.md、当前 Growth 子项目 AGENTS.md 和 docs/growth/PROJECT_SPEC.md。

当前只实施 Phase 0：工程基线。开始前检查仓库现状，并给出文件级计划。

要求：
1. 后端使用 Django + Django REST Framework。
2. 前端使用 React + Vite + TypeScript。
3. 本地依赖 PostgreSQL、Redis、Celery，使用 Docker Compose。
4. 建立 Organization、UserMembership 和基础 RBAC，但不实现后续业务模型。
5. 提供健康检查、结构化错误响应、日志 request_id 和最小 CI。
6. 创建并运行测试、lint 和构建检查。
7. 不提前实现行业模型、账户发现、AI Gateway 或外部研究。
8. 保留现有用户改动，不修改与本阶段无关的文件。

完成后汇报：修改文件、运行命令、测试结果、已知限制和下一阶段建议。
```

---

## 23. 参考依据

- OpenAI Codex：通过项目说明、分阶段任务、稳定测试和可复用 Skill 为编码代理提供持久上下文。
- Showra Industrial ABM 方法：可信供应商事实、应用映射、目标账户假设、需求信号、硬门槛、可解释评分和账户级触达。
- 既有粉末冶金试验结论：公开信号适合用于账户优先级筛选，但不能证明当前采购；评分必须设置产品适配硬门槛，并保留证据边界。
