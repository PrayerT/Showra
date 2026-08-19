# Showra Growth 甲方真实试点交付计划

状态：`ACTIVE`  
修订日期：2026-08-19
交付性质：`CLIENT PILOT / LIMITED LIVE`  
核心原则：范围可以小，但甲方看到的业务值必须真实

当前事实、运行快照和续接任务以 [`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md) 为准；
本文件保留详细交付顺序和验收边界。

> **2026-08-19 公开读取边界更新：** 通用公开企业网页的只读 Search/SourceFetch 已按
> Mandate/Study、Provider/来源政策、预算和只读网络规则受控开放，不再等待完整三 Worker、transfer
> store 或 opaque locator 基础设施。甲方不选择底层 Provider，也不逐站授权；平台负责来源合规和
> 运行审计。该变化不授权 Canary、发送或任何第三方写操作。
>
> **检查点 A 当前实现状态：** 产品内 LIVE 启动、结果投影、`PUBLIC_READ` 独立复取准入、通用 HTML
> SourceFetch V2、后台有界复取/图册物化和生产 Worker 配置已实现；本地 PostgreSQL 已实际应用迁移。
> 在两个差异产品—市场垂类形成真实 LIVE lineage、部署并完成甲方可见验收前，状态仍是“待验收”，
> 不得标记为 Demo/Pilot 完成。
>
> **2026-08-10 ownership 与正式接线纠偏：** 本文原有“P0～P6 全部完成”只能视为历史组件与
> DRY_RUN/局部 conformance 记录，不代表 Agent-led 真实买家链或甲方真实 Pilot 已完成。正式控制面、
> ProductTruth、六个 proposal Agent、Mandate-bound official bridge 和 SourceVerifier child 已完成一次
> 正式真实运行；它只验收 receipt-bound buyer-evidence proposal，不等于主体/地域资格、在该 lineage
> 中完成通用 SourceFetch、Journey 或真实 Pilot。当前状态以
> [`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md) §4.11、§6 为准。

## 0. 当前交付预估（2026-08-10 接线复审）

本轮按四条互不重叠的工作线并行推进：运行基线与业务启动链、甲方可操作 Web、真实只读研究与
Showra 页面、真实渠道与事件。停止新增与首个 Pilot 无关的安全抽象和未来协议。

| 当前阶段 | 状态 | 可验收结果/剩余阻断 |
| --- | --- | --- |
| 正式控制面与产品事实 | **已接线** | 授权 API → Supervisor → ProductTruth → TeamRun V2；零 READY 九岗位 BLOCK；生产 Django port/Replay 已验证 |
| Agent 团队 | **有限真实主链已验收** | 正式 qwen-max TeamRun 中 7 个研究岗位成功，Content/Engagement 按门禁 DEFER；7 Artifact/Application 落账 |
| 真实 Account Discovery | **公开只读路径已开放；两垂类 E2E 待验收** | 无企业 seed 的 CNInfo 1 次检索、签名 receipt 与有界 PDF 复取已通过；通用公开页可走受控直连，完整三 Worker exact-operation 路径属于后续生产加固 |
| 真实买家证据 | **proposal 已验收；qualification 未完成** | SourceVerifier 的 DIRECT_ACCOUNT_ROLE/MAKE_OR_BUY 为 SUPPORTED；issuer/region/active signal 仍 UNVERIFIED/UNKNOWN，零 Journey |
| 展示公司切换 | **新正式 history 已运行；旧 legacy binding 保留** | SINTERA 新 binding/TeamRun 已通过；另一个展示组织的旧 binding 仍需独立退休，不能混为同一 lineage |

正式 E2E 跑通前的 `28～44h` 估算已经失效。剩余主体/地域验证、canonical evidence、多轮研究与下游
Canary 要在契约和 Provider 数据许可冻结后重新估算；域名 DNS、邮件服务商审核、外部数据许可和甲方
业务事实确认的等待时间不计入工程工时。

当前审计基线：

- P0 运行基线已通过、Git 基线仍进行中：已有 PostgreSQL 数据卷可幂等补齐六个最小权限运行角色，
  `market_research.0012` 已在真实
  PostgreSQL 应用；迁移漂移、49 项迁移/生命周期测试、模式隔离与 Broker 三 RPC 门禁通过。启动 Growth
  API 后，`make growth-smoke` 已完整通过 PostgreSQL、Catalog/Growth 数据库隔离、Redis、Temporal、
  API liveness/readiness、Celery、Agent Worker、Company Worker、Runtime probe 与 latest binding 的 5 条
  history replay；全 binding Replay 使用 `make growth-runtime-check`，不能归因给 smoke。外部客户副作用
  保持为 `0`。
- 当前 Catalog 中 `50/50` 个 `PM-BATCH-*` 产品均为 `ACTIVE` 且存在当前 `PUBLISHED` snapshot head，
  可以通过正式契约同步。
- 这 50 个批量快照当前 `approved_claims`、`applications`、已知商业约束、已知产能和 CTA 均为
  `0/50`；因此全部扫描，但不能伪造为全部 `READY`。组合中另有已发布的黄金产品
  `PM-GEROTOR-001 粉末冶金内外转子组件`：当前快照已包含 1 条批准 Claim、1 个应用、已确认商业
  约束、有效的 `AVAILABLE` 产能快照和 2 个 CTA，可直接用于首个准备度与营销链路。其余产品保持
  真实的 `REVIEW/NOT_READY`，后续由 AI 提出草案、甲方只确认无法可靠推断的真实事实。
- DashScope 与 Catalog 服务签名配置已存在；尚未发现真实邮件服务商、发信域名和 LIVE Webhook 配置。
  第三方发送继续等待产品内 Campaign 授权。
- 真实 DashScope Web Search 探针已收到正式接口 `200` 且 Provider receipt 校验通过。已修复客户端默认请求
  压缩、适配器却禁止编码响应的矛盾，并补充随机 hash 不应误判为手机号的回归门禁（Provider 定向测试
  `71 passed`）。当前粉末冶金查询的真实搜索元数据能返回 `3～9` 条原始命中，但旧 Buyer Evidence
  路径在缺少可信发布时间时为 `0` 条可接纳 observation；不得把原始命中伪装成合格企业。独立的
  `live-account-discovery-contract-v1` 与 DashScope `discover_accounts()` 已实现并通过定向测试，允许
  常青企业页面以 `captured_at + SEARCH_METADATA_HINT` 进入未验证企业候选层，且固定 Buyer Signal 为
  `UNKNOWN`、无发送权限。P2 当前缺口是把该独立结果类型接入 LIVE exact-operation 账本、加密 transfer、
  PostgreSQL 持久化和 SourceFetch/主体核验，而不是放宽旧 Buyer Evidence 契约。
- Catalog 已提供真实 Growth 页面服务边界：创建、发布、校验和停用均使用组织绑定的短期服务令牌；页面
  冻结 ProductSnapshot、批准 Claim、证据 hash 与已通过 QA 的公开素材。2026-08-08 已用正式产品
  `PM-GEROTOR-001` 和真实企业主体“江苏恒立液压股份有限公司”完成 HTTP 实测：创建 `201`、发布
  `200`、校验 `READY/reachable=true`、公开读取 `200`。该企业仅用于隔离的 PageProvider SANDBOX
  集成验证，不构成 LIVE 候选、客户证据或发送许可；若进入 Pilot，仍必须由 Agent 自主发现并由
  SourceVerifier 重新核验。该次未执行外部发送。
- 正式 Catalog 产品 `PM-GEROTOR-001` 已通过 Growth 的 LIVE readiness HTTP 线性化边界完成物化：
  `execution_mode=LIVE` 且 `simulation=false`，`STRICT_V2` 的 11 个产品准备度门槛全部 `PASS`，最终为
  `READY`。重复请求使用同一幂等键返回同一 run/snapshot，未重复写入。该预评估固定为
  `authorization_effect=NONE` 且 `delivery_limit=0`，不授权市场研究或客户触达。
- 已为该正式产品建立并激活一份 `LIVE / LIVE_SHADOW_RESEARCH` Mandate v2：范围仅限 `CN-JS` 和液压
  设备 OEM，`allowed_channels=[]`、发送额度为 0、禁止客户触达；只额外准入一次 CNInfo disclosure 和
  最多 6 次官方 PDF 只读复取。正式 TeamRun 已按该边界完成，候选地域仍为 `UNKNOWN`，因此结果为
  `NOOP` 而不是 qualification。
- `authorize-and-start` 的正式 START 已由 Company Worker 送达 Temporal，固定 Mandate v2、Scenario v1
  和 runtime binding，接管 4 个 Agent WorkItem/Artifact 并返回所选产品—市场假设；重复派发同一
  outbox 返回 `noop`。失败分支 execution 已通过精确 Workflow ID/Run ID/epoch/generation/STOP intent
  fence 收口，不会卡死控制面。2026-08-08 的全新 R4 lineage 已由一次 Mandate/团队启动命令自动产出 1 个
  `PROMOTED` Experiment、1 个 `PROMOTE` GraduationDecision、1 个 `RAMPING` GrowthProgram、2 个
  Completed Campaign、16 条 Journey、14 条 Delivered 模拟账本、12 个行为事件和 6 个 Handoff；
  幂等重放返回原 START command，标准 STOP 后 Binding=`STOPPED`、Team=`READY`，客户侧外部副作用为 0。
- 新版 Root 已在 Temporal 测试中打通 `Portfolio → Experiment/Journey v1 → Graduation →
  GrowthProgram → Program Supervisor/Journey v2`。新 START 显式开启垂直切片；旧输入保持 Portfolio-only，
  只有管理员在新 patch marker 下发出 WAKE 才会升级。完整 history Replayer 已通过；Worker 滚动发布
  也已增加“同 build 由新 Worker 接管时不回退 current”的保护。R4 已在 PostgreSQL 最小权限 Worker
  下验收该完整链；同时移除了只读 Team/Mandate 与 append-only Graduation/Event/Clock receipt 上错误的
  `FOR UPDATE`，没有扩大数据库授权。该证据仍严格属于 `DRY_RUN/OFFLINE_REPLAY`，外部影响为 0。
- Catalog Showra PageProvider 已完成跨 Worker 重启一致性：create/publish/validate 均回显并校验
  组织、mode、simulation、content hash 和 controlled preview ref；disable 在服务端持锁校验后返回严格
  `204`。狭范围 SANDBOX 页面服务已经能从标准 `CHANNEL_READY` Journey 调用 Catalog
  `create → publish → validate`，持久化版本化 `PersonalizedPageVersion` 并进入 `PAGE_READY`；全程
  不创建消息或发送。当前没有 SANDBOX/LIVE 的服务器侧消息、策略和 DeliveryReadiness 准备服务，
  因此不能表述为标准 Journey 已自动到 `DELIVERY_READY`。SMTP Provider 已具备严格 TLS、企业身份、
  收件人白名单、不可变审计内容、CAS at-most-once 持久账本和 `UNKNOWN` 禁止盲重试语义，默认关闭；
  它只能消费已经存在的 SANDBOX DELIVERY_READY Journey，尚未进行任何真实网络发信。
- 已新增零客户副作用的 LIVE 边界：管理员可把严格零预算、零渠道、零发送额度的研究型 Mandate 激活，
  并从正式 Catalog 物化只读运行上下文；API 在 SourceFetch、页面、渠道和发送对象出现时 fail closed。
- 甲方 Web 所依赖的组织上下文、Mandate、Portfolio dashboard、Journey 列表/详情/时间线与 Handoff
  列表/详情已用真实 JWT 和组织头逐项 HTTP 验证，均返回 `200`；当前组织可读取 8 条 DRY_RUN Journey
  和 3 条 Handoff。

2026-08-09 曾记录“P0～P6 全部完成”；2026-08-10 ownership 复审已撤销该总体结论。随后正式
TeamRun 已证明 Agent 团队能自主形成 receipt-bound 买家证据 proposal，但尚未证明 verified account、
qualification、Journey 或外发。外部客户副作用仍为 `0`；真实 Pilot 当前首先受主体/地域/活跃信号、
canonical evidence 和 Campaign 授权阻断。

## 1. “Demo”的正式定义

本项目中的 Demo 不是用假产品、假企业、假发送和假事件制作的展示环境，而是供甲方真实使用的受控
试点版。它应当使用真实产品事实、真实公开企业来源、真实企业渠道、真实 Showra 页面和真实行为回传，
并在甲方活动级授权后进行低频真实触达。

Simulation Provider、fixture、TestModel 和 MockProvider 继续用于开发、回归和故障测试，但不得混入
甲方 Pilot 的业务对象、指标或页面，不得被展示为真实企业、真实买家、真实发送或真实互动。

甲方 Pilot 的目标用户旅程：

```text
登录并选择供应商企业
→ Growth 通过版本化 Catalog API 读取全部真实可推广产品
→ AI 生成并解释产品—市场机会与 GrowthMandate 建议
→ 甲方确认真实商业边界并激活 Mandate
→ AI 对多个产品—市场组合排序，并在授权并发度内启动实验
→ AccountResearcher 自主生成查询并运行三轮真实公开信息研究
→ SourceVerifier 独立复取官方/获准来源，核验企业主体、直接客户关系和企业渠道
→ 为目标企业生成真实客户专属 Showra 页面
→ 完成 Claim、渠道、频率、抑制和内容审计
→ 甲方对本次 Campaign 进行一次活动级授权
→ 系统按 Campaign 授权额度发送，并根据质量与风险动态调节后续批次
→ 接收真实送达、页面访问、回复、询价或退订事件
→ 自动执行一次允许的跟进，或创建真实 Handoff
→ AI 根据真实结果继续、调整或停止下一轮
```

## 2. 真实值规则

甲方可见业务结果必须同时满足：

- `execution_mode = LIVE`、`simulation = false`，并使用独立 LIVE lineage。
- 产品来自 Catalog 版本化 HTTP API 的真实 `ProductSnapshot`，保留 snapshot ID、版本和 hash。
- 企业由 Agent 通过获准 Search Provider 自主发现，再由独立 SourceVerifier 复取真实公开来源；同时
  保留 discovery/verification 两条 receipt、URL、抓取时间、Provider/version 和证据 hash。
- `VERIFIED_LEGAL_ENTITY`、`VERIFIED_DIRECT_ACCOUNT` 与 `ACTIVE_BUYER_SIGNAL` 分层展示，不把公司名单
  称为买家意向。
- 企业渠道只能是公开企业渠道或甲方已授权的商业数据，保留来源、验证时间和授权依据。
- Showra 页面真实创建、可访问、版本化并绑定企业、Campaign 和产品快照。
- 发送必须有真实 Provider receipt；页面、送达、退信、回复、询价和退订必须来自真实 Provider/Webhook。
- AI 推断、应用假设和未知项继续明确标注，不能伪装为企业事实。
- Pilot 页面不得读取或汇总 DRY_RUN/SANDBOX 对象；测试结果只能出现在测试报告中。

### 2.1 企业来源必须由 Agent 自主发现并独立验证

正常路径的业务输入只有 Catalog 产品事实、GrowthMandate 与活动级授权，不包含用户上传的企业名单、
网址、搜索结果或证据正文：

```text
AccountResearcher
→ 自主生成 query 并调用获准 Search Provider
→ 只产生 UNVERIFIED candidate + opaque source locator
→ SourceVerifier 使用独立 SourceFetch/官方登记/官网归属来源重新取证
→ 确定性 Evidence Gate 计算主体、直接客户关系和渠道资格
→ PASS 才能创建后续 Journey；UNKNOWN 自动换来源/换企业或进入异常
```

Search metadata、摘要和发现 Agent 的判断只能用于排队，不能直接升级为企业事实。用户只处理真正的
商业事实冲突、高价值机会和超出 Mandate 的异常，不承担日常找来源与验证工作。任何产品 API 都不得
接收由浏览器提交的任意 source/evidence JSON；只能接受服务端签发并可追溯的引用。

## 3. 首个 Pilot 的启动范围与扩展能力

系统能力从首版就必须支持：

- 多个甲方组织；每个组织有独立 `CompanyGrowthTeam`、Mandate、预算、Provider binding 和数据 lineage。
- Catalog 全产品组合、多个产品—市场假设、可配置的实验并发度和跨实验企业去重。
- 多地区、多直接客户类型、多价值主张和多语言模板；所有范围都受版本化 Mandate 约束。
- 可替换并可并存的 Search、Showra Page、Channel 和 Event Provider registry。
- 可配置 `target_count`、每日上限、总预算、企业频率、最大跟进次数和活动截止时间，不在代码中硬编码
  “最多 10 家”。
- 统一页面模块、Claim 审计、渠道能力、事件和 Handoff 契约，使新产品、行业和 Provider 通过配置与
  conformance 接入，而不是复制业务链路。

首个甲方从当前粉末冶金企业启动。系统不得设置永久的产品数量上限；每个运行窗口的有效额度由多层
授权和实时状态共同计算：

```text
EffectiveCapacity = min(
    Mandate允许额度,
    Campaign授权额度,
    剩余预算可支持额度,
    Provider当前配额与并发容量,
    企业级频率与抑制后可用额度,
    当前合格目标企业数量,
    风险与质量控制允许额度
)
```

长期团队可以无限期持续工作，但每个 Campaign、批次、时间窗和 Provider 调用必须有界，以便暂停、
对账、重试、去重和重新验证事实。下一批只重复同一任务模板，不修改领域模型或重新开发“大规模版本”。
新国家、新渠道、预算上调和并发度提升需要新的 Mandate/Campaign 授权；AI 不能越权自行扩张。

## 4. 当前代码基线与断点

已经存在且应复用：

- `CompanyGrowthTeam`、`GrowthMandate`、多 Agent WorkItem/Artifact/Event/Memory。
- PostgreSQL 领域账本、Temporal Workflow、Activity、Replay 和 Continue-As-New。
- ProductSnapshot、准备度、产品市场假设、Experiment、GraduationDecision、GrowthProgram、Campaign、
  Journey、Followup、Suppression 和 Handoff。
- Search、Showra Page、Channel、Event Provider 契约和 Simulation conformance suite。
- LIVE Product Truth、Provider admission、operation fence、加密 transfer 和 Broker 安全基础。
- Autopilot 设置、AI 经营看板和接管中心三个控制页面。

必须补齐的产品断点：

- Web 已具备登录、组织选择、Mandate 编辑/授权启动、Journey 详情/时间线和 Handoff 接受/解决；仍缺
  自主发现/验证双来源链、LIVE-only 漏斗、Campaign 外发授权和完整甲方 Pilot 验收。
- LIVE research 的正常“授权并启动”已切到独立 Supervisor root、ProductTruth child 与九岗位 TeamRun
  V2；START 经 ref-only outbox/Temporal dispatcher 幂等投递。旧 Autopilot/management-command 路径仅
  保留历史兼容或显式 diagnostic，不再是新授权默认入口。
- DRY_RUN 50 产品验收仍使用测试 fixture；当前 Catalog 的 50 个 `PM-BATCH-*` 与黄金产品均已有真实
  ACTIVE/PUBLISHED 快照，且黄金产品已完成 LIVE readiness 物化，但尚未接入完整 LIVE 获客链。
- DRY_RUN 继续使用 FunctionModel/TestModel；正式 LIVE Worker 已强制要求获准 DeepSeek 配置，缺 key
  不启动。本轮尚未产生新的正式 LIVE model run。
- Root 已能通过 `authorize-and-start` 进入 Experiment、Graduation、GrowthProgram 和后续 Campaign；
  仍需将长期 Program 控制、停止和 LIVE Pilot 状态完整暴露到甲方控制面。
- QueryPlan 与确定性 Risk gate 已接入；通用公开页 Search/SourceFetch 已按受控只读规则开放，但
  TeamRun→两个垂类→evidence sink 的正式 E2E lineage 尚未验收，完整三 Worker exact-operation 路径
  继续作为生产加固；真实 Showra 页面服务边界和 SANDBOX
  `CHANNEL_READY→PAGE_READY` 已接入，LIVE verifier-PASS Journey 仍未接入。
- Journey 详情/时间线和 Handoff 接受/解决已实现；当前缺口是让它们承载真实、独立验证后的 LIVE 数据。

## 5. 实施顺序

| 阶段 | 当前状态 | 完成提交 |
| --- | --- | --- |
| P0 | 已完成 | `43dd194`、`a6e2b32`：运行基线与可 review Git 基线 |
| P1 | 组件完成；新 LIVE 运行证据待验收 | 真实 Catalog 契约、ProductTruth 与授权启动链已接线 |
| P2 | 有限主链已验收 / `QUALIFICATION_NOT_READY` | official one-shot→PDF→SourceVerifier proposal 已正式通过；通用公开页只读路径已开放，仍需完成两个垂类 E2E、主体/地域与确定性 qualification 验收 |
| P3 | 组件完成 / LIVE 主链未准入 | `DELIVERY_READY` 服务存在，但没有 verifier-PASS 新链 Journey |
| P4 | 组件完成 / 真实 Canary 待独立授权 | Campaign 活动级授权与提交门禁存在，未授权发送为 0 |
| P5 | 组件完成 / LIVE 事件链未验收 | 事件、跟进、Handoff 规则存在，尚无真实 Pilot event lineage |
| P6 | Web 组件完成 / 甲方真实 Pilot 未验收 | 控制页面与历史 smoke 存在，未展示新 Agent-led canonical buyer lineage |

### P0：Git 与运行基线

- 停止扩展与首个 Pilot 无关的未来协议和通用平台能力。当前 encrypted transfer V3 只用于冻结
  `SEARCH/ACCOUNT_DISCOVERY` 显式路由 conformance，不作为受控公开页只读采集的交付前置。
- 盘点 tracked/untracked 改动，按可审查边界建立基线提交。
- 在一次性 PostgreSQL 17 环境完成现有 P0 安全迁移测试，但不让 P1 证明矩阵阻塞业务主线。
- 运行 Ruff、迁移漂移、后端测试、Growth Web 门禁和当前 DRY_RUN 回归。

完成标准：工作树可 review、bisect 和回退，现有 DRY_RUN 能力没有回归。

### P1：真实产品组合与甲方授权

1. 创建或复用甲方用户、供应商组织、Membership 和唯一 `CompanyGrowthTeam`。
2. 通过 Catalog 版本化 HTTP API 同步全部真实可推广产品，不直接读取 Catalog 数据库。
3. 对真实 ProductSnapshot 执行准备度评估；不完整产品保持 `REVIEW/NOT_READY`，不得为了展示通过。
4. 使用获准真实模型生成 GrowthMandate 和产品—市场建议，保存模型、Prompt、输入和输出版本。
5. AI 提议客户类型和渠道策略；甲方只确认禁止/允许边界、预算、可用发送身份、供应商自身产能事实和
   转人工条件，不提供目标企业、来源或正向适配证据。
6. `authorize-and-start` 必须启动正式 Portfolio Autopilot，而不是 `RUNTIME_PROBE`。

完成标准：甲方不手选产品，AI 能根据真实产品事实排序多个产品—市场组合，并在 Mandate 允许的并发度
内启动、暂停或替换实验。

### P2：真实企业发现与验证

- 首先接入一个获准、只读的 Search Provider 跑通真实链路，同时保持 registry 可注册多个 Provider；
  每个新增 Provider 必须通过同一 conformance、数据许可、版本、限额和来源政策门禁。
- 默认拒绝代理环境和任意外网，只允许 Provider 精确域名/IP/端口及安全重定向策略。
- 运行三个独立定时研究轮次，冻结 query、cursor、Provider/version、来源、抓取时间和 content hash。
- 归一化企业主体、官方域名和登记标识，保存直接采购关系证据，过滤竞争企业和产业链错层。
- 禁止摄取受限制个人邮箱、电话或个人资料；只保留公开企业渠道或授权商业数据。
- 重复企业不创建第二个 Journey；来源无净新增时输出 `ITERATE | STOP | INCONCLUSIVE`。
- AccountResearcher 必须自主生成 query/cursor，不接受用户提供的企业或 URL；SourceVerifier 必须以
  独立 WorkItem 和 Artifact 复取原始来源，不能复述 Search snippet 作为验证。
- 主体、直接客户和渠道任一关键 predicate 为 UNKNOWN 时，系统在限额内自动尝试其他来源或企业；
  日常来源不足不要求用户补链接，只有预算耗尽、来源冲突或高价值异常才创建 Handoff。

实现顺序与有效开发工时：

1. 新建可回放的 roster/runtime contract v2，增加 `SOURCE_VERIFIER`、WorkItem、Artifact 和数据库迁移：
   `3～4h`。
2. 将已有 `discover_accounts()` 接入 LIVE exact-operation 账本、加密 transfer 和
   `SearchCandidateObservation` 持久化：`4～5h`。
3. 接通 SourceFetch registry、Temporal Activity、`SourceFetchAttempt`、签名 receipt 和
   `SourceEvidenceSnapshot` verified sink：`6～8h`。
4. 复用 `LegalEntityIdentity` 与 `ShadowQualificationDecision` 完成确定性证据门和 Journey 幂等物化：
   `3～5h`。
5. 补只读双来源链 UI、换源/耗尽/歧义失败分支及恢复测试：额外 `4～8h`。

前四项构成 `16～22h` 的最小自主发现与独立验证链；第五项完成后为 `20～30h` 的甲方可观察版本。

完成标准：至少形成 5～10 个证据可复取的真实直接目标企业，且所有硬门槛和未知项有明确结果。

### P3：真实 Showra 页面与企业渠道

- 接通真实 `ShowraPageProvider`，为每个目标企业创建独立、版本化、可停用和可过期的页面。
- 页面只使用批准 Claim；企业适配判断使用“可能适配”“建议验证”等边界表述。
- 首先接通一个真实企业渠道 Provider，发现并验证公开企业邮箱或甲方授权渠道；统一能力契约必须支持
  继续注册多个渠道，并由策略引擎为每个企业选择首选和最多一个备选渠道。
- 建立真实发信身份、退订入口、抑制名单、企业级去重、每日限额和 Campaign 预算。
- 完成页面可访问性、Claim 审计、内容审计和 DeliveryReadiness。

完成标准：目标 Journey 达到 `DELIVERY_READY`，页面和渠道均可真实使用，但此时仍不得自行发送。

### P4：活动级授权与真实 Canary

- 甲方在界面明确看到产品、地区、客户类型、目标数、渠道、预算、每日上限和消息样例。
- 甲方点击一次“授权本次 Campaign”，形成不可变授权快照和审计记录。
- 授权冻结 SourceVerifier PASS 选择规则和额度；UI 不提供上传企业名单或逐家勾选批准作为正常路径，
  REVIEW 企业不会进入自动发送集合。
- Canary 批次大小由甲方和平台策略共同配置；`target_count`、每日额度和并发度来自 Campaign 授权，
  不写死任何企业数量。
- 发送前重新验证产品当前性、技术门槛、Claim、页面、渠道、频率、抑制、预算和策略决定。
- 每个 DeliveryAttempt 使用幂等键和 Provider receipt；未知提交结果必须先查询或转人工，不能盲重发。
- 真实拒绝、退订或投诉立即停止并进入跨 Campaign 抑制名单。

说明：本计划授权实现真实发送能力，但不等于现在替甲方联系第三方。首次真实发送仍必须由甲方在产品
内完成上述 Campaign 授权；开发测试不得代替该授权。

扩量门根据甲方配置和观测指标决定，至少包括：直接客户证据覆盖、去重、受限制个人数据、退信、退订、
投诉、重复发送、Provider 错误、预算和频率。安全关键指标不合格时自动降级或暂停；合格时可以从
后续批次动态调节流量，不需要修改代码。

完成标准：至少一封真实企业触达成功提交并可追溯；系统能够在不重新部署的情况下调整授权目标数，
且重复发送和未授权发送均为 0。

### P5：真实行为、跟进与 Handoff

- 接收真实页面事件和 Channel webhook，验签并以 Provider event ID 幂等去重。
- 已送达且达到跟进条件时最多自动跟进一次；回复、询价、索样、退订或投诉立即停止自动流程。
- 真实高价值事件创建 Handoff，保存 Journey 时间线、原因码、证据和建议动作。
- 接管中心支持详情、accept、resolve；只有服务端成功回执后更新界面。
- AI 根据真实结果提出 `CONTINUE | ITERATE | STOP | PAUSE`，但不能自行扩大国家、渠道或总预算。

完成标准：至少接收一个真实行为或渠道状态事件，并正确执行一次后续决策或人工接管。

### P6：甲方可操作 Web 与试点验收

- 完成登录、组织上下文和角色权限。
- Autopilot 页面支持 Mandate 建议、确认、启动、暂停、恢复、唤醒和停止。
- 经营看板有限轮询真实运行状态，展示来源、选择理由、漏斗、预算和 Provider 健康度。
- Web 展示 discovery receipt 与独立 verification receipt，不提供把人工录入直接标成 VERIFIED 的入口。
- 增加 Journey 列表、详情、证据、页面、DeliveryAttempt、事件和时间线。
- 接管中心完成真实 Handoff 操作。
- 每个数值显示 `LIVE`、来源和更新时间；不得混入 fixture 或 Simulation 数据。
- 提供甲方账号、五分钟试用说明、授权说明、停止开关和已知限制。

完成标准：甲方无需终端命令即可完成从激活 Mandate 到查看真实 Journey、授权 Campaign 和处理 Handoff
的完整路径。

## 6. Pilot 验收标准

### 真实性

- 所有产品来自真实 Catalog ProductSnapshot。
- 所有企业和渠道有真实来源、时间戳和 Provider receipt。
- 所有页面、发送和事件来自真实 Provider，`simulation=false`。
- 不把企业名单、页面访问或普通回复表述为真实采购意向。
- 甲方页面中 DRY_RUN/SANDBOX 业务记录数量必须为 0。

### 自动化

- 用户没有提供企业候选、来源网址、搜索结果或目标企业正向证据。
- 所有普通 Journey 均由 AccountResearcher 自主发现并经独立 SourceVerifier 复取验证；人工参与只计入
  异常和 Handoff。
- 用户不手选产品或企业，不逐企业批准普通账户。
- 用户或 CRM 导入的企业只能作为 `USER_ASSERTED_SEED`，不能直接变为 `VERIFIED` 或绕过验证；Campaign
  授权冻结自动选择规则和额度，由系统从 SourceVerifier 通过的候选中自动选取。
- 一个 Mandate 激活后，AI 自动完成产品选择、企业发现、筛选、页面和发送准备。
- 每个 Campaign 最多一次甲方外发授权。
- 三轮研究能够摄取净新增企业；没有新增时不重复创建 Journey。
- pause/stop、回复、退订和投诉能及时停止后续动作。

### 风险护栏

- 未授权真实发送、重复发送、退订后发送和无证据 Claim 外发均为 0。
- 技术门槛 FAIL、关键 UNKNOWN、渠道无效或页面不可用的 Journey 不得发送。
- 价格、认证、交期、样品、合同和复杂适配必须转人工。
- 受限制个人数据摄取为 0。

## 7. 数量扩展与通用化要求

数量和通用性属于交付能力，不作为“以后重写”的后续版本：

- 组织、产品、假设、实验、Campaign 和 Journey 必须支持多租户、有界并发、分页和批处理。
- 同一企业跨产品、跨 Campaign、跨渠道必须使用统一 legal-entity key 去重并共享频率/抑制状态。
- Provider 通过 capability registry 和 conformance 接入；业务服务不能出现针对某个厂商的分支。
- 行业差异通过版本化产品事实、硬门槛、页面模块、Prompt 和策略模板表达，不复制状态机。
- 调度器必须同时支持探索新产品市场与利用已验证市场，并受组织预算和最大并发度约束。
- Web 必须允许甲方配置目标量、批次、地区、客户类型、渠道、预算和并发度，并展示预计成本与风险。
- 使用多个数量级完成容量、并发与恢复测试；具体测试规模是压测参数而非产品上限。测试数据可以模拟，
  但甲方 Pilot 页面只展示真实 LIVE Journey。
- 分级放量失败时保留已完成真实证据，暂停新增外部动作，不回退成模拟数据。

自动报价、自动合同/NDA、无人监督复杂技术答复仍属于人工接管范围；这不是通用性不足，而是明确的
责任边界。

## 8. 停止规则

以下事件立即暂停相关 Campaign 或整个 Pilot：

- 产品事实、认证、产能或批准 Claim 失效。
- 未授权发送、重复发送、跨租户访问、受限制个人数据或凭据泄漏。
- 退订后仍发送、投诉、异常退信率或 Provider 数据许可变化。
- 页面内容与冻结产品快照不一致。
- AI 尝试扩大地区、渠道、预算或绕过 `BLOCK/REVIEW/DEFER`。

除可复现 P0 外，不得用与首个 Pilot 无关的通用安全抽象或未来平台能力中断 P1～P6。

## 9. 交付物

- 可审查的 Git Pilot 基线。
- 真实 Catalog、模型、Search、Showra Page、Channel 和 Event Provider 配置。
- 甲方可操作的三个 Growth Web 页面。
- 三轮真实研究、可配置批次的真实 Journey 和真实来源证据。
- Campaign 授权、Canary 发送、事件、跟进和 Handoff 审计链。
- 多租户、多产品市场、多 Provider 和多数量级 Journey 的容量与恢复证据。
- Pilot 账号、试用说明、停止/恢复手册和已知限制。

## 10. 验收记录

### 2026-08-11：专属私有页面代码切片

结论：`DEDICATED_CONTENT_SPECIALIST_PRIVATE_PAGE_CODE_GO /
LIVE_PRIVATE_LANDING_PAGE_RUNTIME_NO_GO / ZERO_SEND`。

- Catalog 已固定 `GROWTH_PERSONALIZED_V1 / sintera-pm-dfm-v1` 页面 variant；Showroom 已接入
  专用 renderer，区分已核验事实、有依据推断与未知项，不展示 evidence ref 或内部
  token。Growth Web 已在 Journey 详情中接入页版本的只读状态与受控 HTTPS 预览；
  Campaign `PAUSED` 或 runtime binding `STOPPED` 时服务端会立即隐藏预览链接。
- Growth API LIVE page-only application service 只接受标准六门业务 Gate 精确全 PASS
  的 `LIVE / simulation=false / ELIGIBLE` Journey；不允许用 SourceVerifier 八个 proposal
  predicate 替代这六门。页面成功后 Journey 仍为 `ELIGIBLE`、发送准备度仍为
  `NOT_READY`，不创建 channel、message、policy、DeliveryAttempt 或 send command。已记录
  upstream 身份的尝试不会在重试时再发 create，Provider preview origin 与冻结请求不一致时
  失败关闭。
- 九岗位中的 ContentSpecialist 已实现为专门的商品研究/页面策划 Agent：它只读取 Growth 通过
  版本化 HTTP 契约物化的 Catalog ProductSnapshot 和批准 Claim，模型一次请求、零 tool，只选择
  Claim ordinal、页面角度、CTA intent 与未知项披露位置；完整 lineage、evidence、正文和页面请求
  均由服务端确定性重建，模型不能直接发布页面或制造商品事实。
- 新建且精确满足六门的 LIVE ELIGIBLE Journey 会在事务提交后触发独立 PINNED Temporal Workflow；
  专用 Worker 不注册 Search、SourceFetch、Channel 或 Send。proposal 先落 Artifact/Application，
  再由 page Activity 调用 create→publish→validate；任何阶段失败由幂等 failure-finalize 收口。
  Celery 只负责丢失 dispatch、失败孤儿和生命周期的短对账；pause/stop/revoke/expiry/stop latch
  只触发 disable，存在历史页面的 Journey 不会被自动重建。pre-call 与 post-call Provider 账本分离；
  deadline 会覆盖迟到 finalize，并使失败 READY 页进入 disable lifecycle。
- 定向门禁为 Catalog CTA/page bridge `14/14`；Growth backend 商品 Agent、Temporal Replay、
  Django port、page application、生产调度、Worker、生命周期和 runtime replay 联合 `149/149`，相邻
  架构/Journey 回归 `16/16`；
  Web 全量 `37/37`（Showroom `5` + Growth `32`）。Catalog 与
  Growth 两个 Python 项目的 Ruff 和 `makemigrations --check`、两个 Web 应用的
  typecheck/build，以及 CSS lint/format 均通过。
- 本次没有调用真实 Catalog HTTP。当前自动三轮发现的候选仍为
  `UNVERIFIED/UNKNOWN`，canonical qualification、LIVE Journey 和真实 page 仍为 `0`；因此
  不得宣称已自动生成真实客户专属页。
- canonical qualification→标准六门 Journey bridge 已完成代码接线，但当前 official 数据缺少
  事前 canonical exact-operation、官方登记/地域、ACTIVE buyer signal 及账户级补充事实，预检只能
  `REVIEW`，不能得到 `ELIGIBLE`。此外仍需用获准真实模型、正式 Catalog 凭据和唯一专用 Worker
  对一个真实合格 Journey 完成 create→publish→validate、受控预览、disable 与 Replay/恢复验收。
  feature 仍默认关闭；完成这些运行门前继续保持 `RUNTIME_NO_GO`。

### 2026-08-11：official→canonical readiness 与标准六门接线

结论：`OFFICIAL_CANONICAL_SINK_READINESS_CODE_GO /
CANONICAL_APPLICATION_BLOCKED / RUNTIME_NO_GO / ZERO_SEND`。

- 三个正式多轮 TeamRun 已真实、幂等地把 readiness receipt 写入各自 `TeamRun.usage`；三条均为
  `BLOCKED`。完整 `preparation_receipt_hash` 依次为
  `176e2c2be70fed675469ab3df602eb91aaaaaed3a498c62ebe3f0bef4642d526`、
  `f1dac5a7dda9805d7609418ba9c65d7777713a07241b9caa02bffd1ae8617c30` 和
  `ed940046664b2e3f92a5be086ee1b1958f332147df4464fce72bd95ebb53dbc6`。
- readiness 明确记录：外部 I/O 前没有 canonical Search/SourceFetch exact-operation graph，缺少
  V1 staged snapshot、官方登记主体/地域和有时效的 ACTIVE buyer signal；系统禁止事后补造
  SearchRun、Search receipt 或 SourceFetchAttempt。
- 写入后以 PostgreSQL `transaction_read_only=on` 重查该 Pilot organization 的 11 类 LIVE、
  非模拟对象；Search/candidate/fetch/snapshot/entity/signal/qualification/link/Journey/Gate/Page
  全部仍为 `0`。Provider、模型、发送和客户侧副作用计数也均为 `0`，没有生成真实专属页。
- 标准六门 bridge 以 expected decision `id + hash` 双绑定，重验 BOUND Study 与 runtime fence；
  当前 Mandate 控制证据只允许支持 `REGION / ACCOUNT_TYPE / EXCLUSION`，且每门仍需独立公开或
  授权企业事实。自动 coordinator 只在 exact-six `ELIGIBLE` 时写 Journey；`REVIEW/UNKNOWN`
  保持 Journey/Handoff/page 为 `0`。
- 两个 canonical 自动 feature 与 page-content feature 均保持关闭。独立发布复核为 focused
  `81/81`、latest/fairness 补丁后 targeted `33/33`，相关 Ruff、Django system check 与迁移漂移
  检查通过；测试只用了本地数据库、monkeypatch 和 `httpx.MockTransport`，真实网络与发送为 `0`。
- 下一步必须把 canonical exact-operation 放到未来检索/复取 I/O 之前，再取得官方登记、地域、
  active signal 与标准六门补充事实；不得靠放宽 Gate 或把 proposal 升级成事实推进页面。
- v7 唯一正式 `SELECTED` Hypothesis 已在零网络、零 Provider 调用下物化为 BOUND
  LiveShadowStudy `c10f8456-3df3-4479-a2ab-08e737c59094`，并冻结独立
  SearchProviderBinding/Admission。该里程碑只建立网络前 authority；SearchAttempt、canonical
  candidate/SourceFetch/evidence、qualification、Journey 与 Page 仍为 `0`。

### 2026-08-09：获准真实模型（DeepSeek）接入

提交 `56b93fd`：建议层 12 个 Agent 可切换真实模型 `deepseek-v4-flash`（`GROWTH_LLM_PROVIDER=deepseek`
+ `GROWTH_LLM_API_KEY` env 注入；offline 默认确定性；缺 key 显式失败不静默回退）。risk_reviewer 保持
确定性 FunctionModel；契约 description 引导真实模型复制输入 ref/hash/code；真实端到端 12/12 一次通过。
测试使用 MockProvider，不产生真实调用。Pilot 交付物「获准真实模型配置」由此落地。

### 2026-08-09：真实搜索装载接线（DashScope Web Search）

新增 `providers/dashscope_loader.py`：env → `DashScopeWebSearchProvider` 装载 + `execute_real_search`
执行入口，把生产搜索执行链（`load_frozen_search_execution_request` → provider.search →
`commit_search_page_receipt`）的装载缺口补上。未配置 `GROWTH_LIVE_SEARCH_PROVIDER` 时报告当前部署没有
真实 Search Provider；
启用后缺 `DASHSCOPE_API_KEY`/两条独立 ≥32 字节 HMAC key/terms 内容哈希任一显式失败，绝不静默回退。
当时的全局 Network 关闭开关与 Network port 白名单未触碰（Slice 7B 尚未开放）。13 个定向 fail-closed
测试 + Growth 后端 1831 全过（MockTransport，无真实调用）。该全局开关已由 2026-08-19 的受控公开读取
决策删除。Pilot 交付物
这只证明旧 Search provider loader 与 ledger sink 的工程基础。剩余不只是填入凭据与甲方授权：正式
TeamRun 仍缺 QueryPlan→exact-operation materializer、隔离 Network worker/生产 Provider registry、
locator/evidence preparation 与 SourceFetch；这些现在属于完整三 Worker 加固，不再整体关闭公开企业读取。

### 2026-08-10：正式 Agent-led buyer-evidence proposal E2E

正式 TeamRun `8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e` 使用真实 Catalog ProductTruth、DashScope
`qwen-max` 和九岗位 Temporal/Django 主链完成：7 个研究 WorkItem `SUCCEEDED`，Content/Engagement
按门禁 `DEFER`；AccountResearcher 无企业 seed 生成官方 one-shot 查询，CNInfo 1 次、官方 PDF 复取
5 次、3 份验签成功，rank 5 的美湖 2025 半年报进入独立 SourceVerifier。其 proposal 为
`DIRECT_ACCOUNT_ROLE/MAKE_OR_BUY=SUPPORTED`、其余 6 项 `UNKNOWN`。

TeamRun 正确以 `COMPLETED / NOOP` 收口，因为 issuer=`UNVERIFIED`、region=`UNKNOWN`；qualification、
Journey、DeliveryAttempt 和客户侧副作用全部为 0。PostgreSQL `READ ONLY` + Temporal 只读验收返回
`accepted=true / failures=[]`。按 2026-08-10 当时边界，该里程碑只接受 Mandate-bound official
bridge，不包含通用 Network/canonical SourceFetch、Campaign Canary 或发送。自 2026-08-19 起，
前两项已改为受控公开读取；Canary 和发送仍未因此获准。详细证据见
`CURRENT_STATUS_AND_PLAN.md` §4.11 和
`real-buyer-evidence-test-2026-08-10.md` §5.3。

### 2026-08-09：历史 P0～P6 组件验收记录（2026-08-10 已纠偏）

下表保留当日提交与组件回归索引；“已完成”已不再作为真实 Pilot 总体验收结论。各阶段当前状态以
本文件 §5 和 `CURRENT_STATUS_AND_PLAN.md` §6 为准。

| 阶段 | 完成提交 | 验收证据 |
| --- | --- | --- |
| P0 Git 与运行基线 | `43dd194`、`a6e2b32` | PostgreSQL/Redis/Temporal/API/三类 Worker 运行基线；迁移漂移、模式隔离与 Replay 门禁通过；工作树可 review、可回退 |
| P1 真实产品组合与甲方授权 | `93f1e98`、`70753f4`、`eca1e0f`、`a438a30` | Catalog 版本化契约同步 50/50 批量产品与黄金产品；准备度评估保持真实 `REVIEW/NOT_READY`；Mandate 授权与正式 START 送达 Temporal 并幂等 |
| P2 真实企业发现与验证 | `487d869`、`4ff980d`、`d64b132`、`60d6e0f`、`d98ec46`、`3a98908` | 历史组件/账本记录；2026-08-10 ownership 审计确认当时未形成 Agent-led SourceVerifier 生产闭环，不能作为真实买家验收 |
| P3 真实页面与企业渠道 | `6e16c3a` | DELIVERY_READY 组件记录；没有新 Agent-led verifier-PASS LIVE Journey，不是当前主链验收 |
| P4 活动级授权与真实 Canary | `841debc` | Campaign 授权冻结选择规则与额度；`DeliveryAttempt PREPARED→SUBMITTED` 线性化点重验全部门槛；未授权发送为 0 |
| P5 真实行为、跟进与 Handoff | `a0dacc7` | 事件验签幂等；已送达后最多一次跟进；高价值事件创建 Handoff 并可接管 |
| P6 甲方可操作 Web 与试点验收 | `232b6b7`、`0690ac9` | Web/权限/刷新组件记录；没有新 Agent-led canonical buyer lineage，真实 Pilot 未验收 |

运行态验收（`./scripts/growth/smoke.sh`，2026-08-09 全绿）：

- PostgreSQL 数据库隔离，DRY_RUN/SANDBOX/LIVE 角色最小权限与 Artifact 上下文拒绝：通过
- Redis、Temporal（1.31.2）、Growth API liveness/readiness：通过
- Celery Worker、Agent Worker（mode isolation verified + runtime ready）、Company Worker：健康
- Runtime probe：`runs=2 artifacts=2 continue_as_new=2 side_effects=0`
- Runtime replay：`bindings=1 histories=5 optional_missing=0 expired=0`
- Growth Web（5174）可访问

本日修复（`0690ac9`）：

- Agent Worker 启动失败：mode isolation check 的 trigger 期望集合滞后于已应用迁移（0013 新增
  `growth_search_attempt_operation_contract_guard`；0016 将 reverse-v2 拆分为 attempt/grant 专用
  函数），已按迁移最终状态对齐。
- Runtime probe 不收敛：`SupervisorInputV1.continue_as_new_every` 在 Celery worker 进程内取值，
  而 smoke 只给 probe 进程设置了 `GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY=1`；dev.sh 现以
  `GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY=1` 启动 worker（仅影响 RUNTIME_PROBE supervisor，
  不影响真实 Campaign 的 autopilot 运行）。

Pilot 边界声明（保持不变）：以上均为运行态与开发回归验收，不构成真实外发许可。首次真实发送必须
由甲方在产品内完成 Campaign 活动级授权；DRY_RUN/SANDBOX 业务记录数量在甲方页面必须为 0。
