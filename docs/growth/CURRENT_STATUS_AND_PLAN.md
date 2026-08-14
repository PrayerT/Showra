# Showra 当前进度与交付计划

更新时间：2026-08-14 15:48 CST（UTC+08:00）
状态：`ACTIVE / LOCAL SOURCE OF TRUTH`  
范围：Showra Catalog、Showra Growth、首个粉末冶金甲方有限 Pilot

本文件是后续开发续接的当前台账。历史里程碑的完整证据仍以对应 acceptance 文档和本地 artifacts 为准；
本文件负责统一回答四个问题：已经完成什么、当前真实运行到哪里、还有什么没有完成、接下来按什么顺序
实施。每次里程碑、验收结论或交付预估发生变化时，应先更新本文件，再同步项目规格和阶段计划。

## 0. 当前结论

Showra Catalog 的粉末冶金主演示企业、54 个活跃产品、1 个归档产品、自动分类、图片生成/审核和发布链
已经可用。Showra Growth 已完成生产等价 DRY_RUN 的产品组合
扫描、实验、转正、持续 GrowthProgram、Journey、模拟送达、行为、跟进、抑制和 Handoff 闭环，也已
完成 PostgreSQL、Temporal、模式隔离、Replay、Worker 恢复及三页面 Web 控制面的主要基础。

当前距离甲方真实 Pilot 的核心断点不是“再造一套 Demo 数据”，而是把真实只读获客链接通：

```text
AccountResearcher 自主搜索
→ SearchCandidateObservation（只能 UNVERIFIED）
→ 独立 SourceVerifier 重新搜索和复取来源
→ 签名 receipt + SourceEvidenceSnapshot
→ 确定性主体/直接客户/渠道资格门
→ ProspectJourney
→ 真实 Showra 页面与企业渠道
→ Campaign 一次授权
→ 低频真实发送、事件、一次跟进和 Handoff
```

截至本次记录（2026-08-14）：

- 2026-08-14 已在当前阿里云账号的 `cn-beijing` 完成 Showra 专用有限 Pilot 上线：Catalog、Growth、
  InvenTree 三套物理独立 PostgreSQL RDS，专用 ARM64 ECS/EIP、私有 Release/Media OSS、6 个独立
  HTTPS Host 和 15 个容器均已运行。第二套重复验收租户清理后，Catalog 为 `1` 个主演示组织、`55`
  个产品/`163` 个媒体文件，Growth 为 `3` 个组织（主演示组织加 2 个技术探针组织），
  InvenTree `2` 个 Part/`1` 个 StockItem 已迁移；真实 ECS 重启后 6 个公网探针约 15 秒内全部恢复
  `200`，关键容器健康检查全绿。Foundation/Data/Runtime 三个 OpenTofu plan 均无漂移，既有其他项目
  资源未被引用或修改。Growth 的模型、长期 Agent Worker、自动 dispatch、LIVE page、canonical
  Journey、SMTP 与真实发送继续关闭，客户侧副作用为 `0`；这证明三产品基础服务上线，不证明甲方
  真实 Growth Pilot 已验收。TableStore state lock、KMS/实例角色、HA/ALB/SLS 与浏览器视觉验收仍未完成。
- 2026-08-14 已清理误作为第二套演示公司的重复 Catalog/Growth 租户：先为 Catalog RDS 创建可用手工
  全量快照 `3118798158`、为 Growth RDS 创建可用手工全量快照 `3118798181`，再把旧
  supervisor-less LIVE Shadow binding `27f817ef-cb16-48b9-820a-b12dfa47bc75` 经专用退休通道闭合为
  `STOPPED`、撤销 Mandate，确认 Temporal signal 和客户侧副作用均为 `0`。随后事务性删除 Growth
  `1,480` 行与 Catalog `1,688` 行，并清理该重复租户独占的 `104` 个媒体文件（`338,287,517` bytes）；
  `admin@jiaguang.cn` 已迁移为主演示组织 `EDITOR`。复验主演示 Catalog 仍为 `55` 产品、`163/163`
  媒体文件可读、`54` 个推广档案、`5` 个页面和 `1` 套 WMS 映射；主演示 Growth 仍为
  `ACTIVE / RUNNING`、`55` 个 PortfolioReadModel、`23` 个 ProductSnapshot、`48` 个 TeamRun，LIVE
  DeliveryAttempt/SMTP ledger 仍均为 `0`。清理过程中发现并修复 legacy retirement 在 PostgreSQL
  nullable reverse join 上的 `FOR UPDATE` 范围错误；完整门禁复跑还暴露了随机 UUID 数字段被误判为
  电话号码的既有不稳定点，现已只豁免标准 UUID component、继续扫描其余 identifier 文本。两个边界的
  定向回归合计 `11 passed`；最终完整 Growth 门禁为后端 `2678 passed / 294 skipped`、Web
  `32 passed`，并通过 Ruff、格式、迁移漂移、类型检查与生产构建。
- 2026-08-12 已按甲方最新口径完成最短真实 Demo 链：正式 LIVE Study
  `b03b5470-b966-485c-a1b7-46b96736440c` 的 CNInfo 搜索产出候选
  `1488edee-4786-4745-9f08-bf0f62360df3`（扬州海昌新材股份有限公司），并从公开半年报
  复取 SourceEvidenceSnapshot `7b77f19a-b032-4129-a525-c2557ab4af52`。新增的
  direct research-preview 命令随后执行 1 次真实 DashScope `qwen-plus` 内容决策，调用 Catalog
  `create → publish → validate` 三步，生成 `READY` 页面
  `8ca9c371-6d56-41ae-9e07-a042e492b991`；受控预览链接已返回给本次操作方，不把访问 token 持久化到仓库。
  页面使用真实 Catalog ProductSnapshot `837fb373-4c52-48e6-afac-f1ad3bc9150d`、1 条批准 Claim
  与 2 张公开 QA 图片；本次 Message、DeliveryAttempt 与 Provider send 均为 0。该快路径明确是
  搜索候选的研究预览，不伪造 qualification、ControlledPrivatePageCase 或 Journey。
- 2026-08-12 甲方再次明确交付优先级：先跑通“团队自主搜索公开企业信息 → 形成候选与证据 →
  生成受控专属落地页”的最短真实链路。除现有法律/数据边界、事实不可伪造、租户隔离、零外发和
  会直接阻断该 happy path 的可复现 P0 外，通用安全抽象、极端重放/篡改/并发完备性及未来平台化
  工作全部后移，不得继续抢占 Demo 页面交付。
- `docs/growth/demo-delivery-plan.md` 的 P0～P6 组件已有历史实施与运行记录（最终提交 `0690ac9`；
  `./scripts/growth/smoke.sh` 全绿，Runtime probe
  `runs=2 artifacts=2 continue_as_new=2 side_effects=0`，Replay `histories=5 expired=0`）；但 2026-08-10
  ownership 审计确认 P2 的正式运行主链没有由 Agent 团队接管，因此这些记录不能再解释为
  “Agent 自主发现并独立验证真实企业”或完整真实 Pilot 已验收。
- 没有发生真实第三方邮件、消息、联系表单或其他客户侧写操作；外部客户副作用保持为 `0`。
- 本地 Growth 业务对象中的 Journey、DeliveryAttempt、EngagementEvent 和 Handoff 全部是 `DRY_RUN`；
  甲方页面严格排除 DRY_RUN/SANDBOX 对象。
- LIVE 已有一份零渠道、零发送额度的 `ACTIVE / LIVE_SHADOW_RESEARCH` Mandate。正式 Agent-led
  TeamRun `8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e` 已经通过 ProductTruth、六个研究 proposal Agent、
  CNInfo 官方披露检索、官方 PDF 复取、独立 SourceVerifier 和 ExperimentManager，最终
  `COMPLETED / NOOP`；9 个 WorkItem 中 7 个成功、Content/Engagement 按门禁 `DEFER`。
- 真实 Search Provider 与账户发现账本已经跑通；2026-08-09 的持久化真实轮次仅发现两家粉末冶金同行
  供应商，没有形成经验证的直接目标企业或 `ACTIVE_BUYER_SIGNAL`。2026-08-10 的独立公开来源复取已
  找到一条真实买家证据（湖南美湖智造）；后续 official bridge 已把同一报告形成 SourceVerifier
  proposal，但该主体仍未验证为 `CN-JS` Mandate 内账户，因此不能计入 LIVE qualification 或 Journey。
- 2026-08-10 的最小搜索对比确认：DashScope 最新同预算调用为 `raw documents=7 / accepted
  documents=1 / official PDF=0`；CNInfo 官方全文 discovery 用一次公开 GET 在约 `0.59–0.82s` 内得到
  `upstream=46 / returned=30 / bounded official documents=10`，并能在无企业 seed 的情况下命中美湖
  官方报告。当前检索主路径应调整为“官方披露优先、通用网页索引补充、DashScope fallback”。这些都是
  文档命中，不是已核验企业；搜索阶段 `identity_verified_account_count=0`。
- 获准真实模型已接入：历史建议层支持 DeepSeek；本次正式 LIVE TeamRun 使用 DashScope
  `qwen-max`，7 个模型 WorkItem 均走真实 PydanticAI/Temporal Activity，未回退 FunctionModel/TestModel。
  各 Agent 的 semantic decision 由服务端从冻结输入确定性水合完整 lineage；RiskReviewer 的 `ALLOW`
  仍不能自行授权网络，所有外部读取继续由 Mandate 和确定性 admission 重验。
- 当前公开 Web/API 正常路径不要求用户提供企业、URL 或证据；内部测试 helper 接受结构化数据不代表
  产品契约。后续不得把这种测试输入暴露成用户找来源的功能。
- 正常的 LIVE research 授权入口现已切到新的 Supervisor history；每个有界运行先由独立 ProductTruth
  Worker 通过签名 Catalog HTTP 边界物化当前产品事实，再进入九岗位 TeamRun V2。生产
  Django/PostgreSQL port、确定性输入 projection、六个 proposal Agent、SourceVerifier V3 child bridge
  和 `RUN/DEFER/BLOCK` 时间轴已接线；岗位间只通过白名单 Artifact/Application ref 交接，SourceVerifier
  强制接收零个上游 Agent Artifact。
- 当前接受 `AGENT_LED_REAL_BUYER_EVIDENCE_PROPOSAL_E2E_ACCEPTED`：同一正式 TeamRun 内执行 1 次
  CNInfo discovery、5 次有界官方 PDF 复取（3 份验签成功，rank 5 的美湖半年报被选中），独立
  SourceVerifier 对 `DIRECT_ACCOUNT_ROLE` 与 `MAKE_OR_BUY` 提出 receipt-bound `SUPPORTED`，其余 6 项
  保持 `UNKNOWN`。该结论只接受 Mandate-bound TeamRun official bridge，不接受通用 Network/
  canonical SourceFetch、主体或地域 `VERIFIED`、qualification、Journey 或发送已完成。
- 修正后的只读验收命令对 PostgreSQL 与 Temporal 同时返回 `accepted=true`：终态 16 个 result refs
  精确对应 1 个 result、7 个 Artifact、7 个 Application 和 1 个 evidence snapshot；Supervisor 为
  `RUNNING / WAITING`，成功 child 为 `COMPLETED`。验收自身为 0 command、0 写入、0 Provider、0 模型调用。
- 2026-08-11 已在 epoch 6 binding
  `9be172b9-fda0-4b04-bf12-98074c87f40b` 完成一个正式
  `LIVE / simulation=false` 自动多轮发现 cycle
  `official-research-cycle:f04b4dba409a0b1e5bd1238d0dfb34c4`。Supervisor 依次创建 3 个
  TeamRun，策略结果为 `ITERATE → ITERATE → STOP`，三个不重叠披露时间窗为
  `2025-08-10..2026-08-10`、`2024-08-09..2025-08-09` 和
  `2023-08-10..2024-08-08`。后续轮由持久化轮次决策自动调度，操作员没有提供
  企业名、URL、搜索结果或证据正文。
- 三轮合计发起 `3` 次 CNInfo 公开检索，处理 `30` 份官方文档，对 `11`
  个发行人候选执行 `11` 次官方 PDF 只读复取；轮次统计为
  `observed=6/6/7`、`net-new=6/2/4`、`evidence-complete=1/0/0`。只有首轮的
  1 个候选进入独立 SourceVerifier，总模型请求为 `1`；证据不全或复取失败的
  候选不用模型填空。
- 独立周期验收同时重验 PostgreSQL 与 Temporal，返回
  `accepted=true / failures=[]`，Supervisor 保持 `WAITING`。qualification、Journey、page、
  channel、DeliveryAttempt、send 及客户侧外部副作用等禁止业务写入合计为
  `0`。这证明“有界、可恢复的自动多轮官方资料发现”，不证明候选已是核验主体、
  Mandate 内买家、已验证地域或可发送对象。
- 真实运行暴露并修正了两个 fail-closed 细节：PDF 分页文本在单页过滤后仍可能跨页
  拼成联系方式样式，现在对拼接投影再做 PII 检查，并将该候选的复取确定性记为
  `FAILED`，不中断整轮、也不持久化该文本；无 SourceVerifier plan 的轮次会按契约缺省
  settlement ledger，验收器现只在 plan 确为 `0` 时把缺省规范化为空账本，消除假阴性；
  有 plan 时缺账本仍失败关闭。
- 专属私有页面已完成受控的 ContentSpecialist 生产代码链：Catalog 固定
  `GROWTH_PERSONALIZED_V1 / sintera-pm-dfm-v1` variant，Showroom 使用专用 renderer 分层展示
  已核验事实、有依据推断与未知项；专用 ContentSpecialist Agent 只从冻结商品快照、标准六门
  资格和批准 Claim 中选择语义角度与 CTA，不输出自由正文、事实、URL 或发布指令。Growth Web
  只读预览、Growth API page-only application、专用 Temporal Workflow/Worker、持久 Artifact/
  Application、Journey 准入触发与失效页面停用对账均已接入。当前结论为
  `DEDICATED_CONTENT_SPECIALIST_PRIVATE_PAGE_CODE_GO /
  LIVE_PRIVATE_LANDING_PAGE_RUNTIME_NO_GO`。
- 该服务只接受标准六门业务 Gate 全部 PASS 的 `LIVE / simulation=false / ELIGIBLE`
  Journey；页面成功后 Journey 仍保持 `ELIGIBLE`、发送准备度仍为 `NOT_READY`，不创建
  channel、message、policy、DeliveryAttempt 或 send command。当前三轮候选仍为
  `UNVERIFIED/UNKNOWN`，所以 qualification、Journey 和真实 page 仍为 `0`；本次没有调用
  真实 Catalog HTTP，不是“已生成真实客户专属页”的运行证据。
- 在上述标准 Journey 页面链之外，已新增完全平行的
  `ControlledPrivatePageCase / EVIDENCE_REVIEW` 内部预览链。它接受确定性投影中的
  `PRODUCT_FAMILY / ACCOUNT_BUSINESS_ROLE / PROCUREMENT_RELATIONSHIP = VERIFIED` 与
  `ACCOUNT_TYPE / APPLICATION_TECHNICAL_FIT / EXCLUSION = UNKNOWN`，但不产生 qualification
  grant、买家标签、Journey、交互或发送权限。Case-bound ContentSpecialist 仍只做一次、零工具的
  enum/ordinal 选择，必须先持久化 accepted `AgentArtifact + ArtifactApplication`，Catalog
  materializer 才可消费；页面固定 `public_access=false`、无 CTA、三项 UNKNOWN 披露和
  `DRAWING_REVIEW_REQUIRED`。这只是代码 GO；尚未在真实 v8 lineage 调用 Catalog。
- 2026-08-11 已把 Journeys `0019/0020` 迁入正式 Growth PostgreSQL，并通过正常控制面将
  epoch 6 / generation 1 的 v7 binding `9be172b9-fda0-4b04-bf12-98074c87f40b`
  完整 STOP：STOP command `62ea99b3-9d4a-4dd7-b321-6b3a20187c84` 为 `APPLIED`，
  outbox 为 `DELIVERED`，binding 的 desired/observed 均为 `STOPPED`。随后先在外层事务中
  完成 v8 cutover 回滚预演，再正式创建 Mandate
  `d9b5e5ce-c259-4d5d-bb79-2dd709b2487c`。其传统预算、发送额度、渠道、Experiment/Program
  额度全部为零；独立页面 authority hash 为
  `sha256:df87d8cd2510365db77286db9a7311cec454060d6432c0bcb7d1cc0478fdaa1e`，仅允许
  `CN-JS`、目标细分词汇 `液压设备 OEM` 和 1 张内部私页。随后正式执行 cycle cutover：v7
  Mandate 已转 `SUPERSEDED`，v8 已转 `ACTIVE`，新 binding
  `00433288-ee7c-4f4c-a75e-38d30d6f7936` 为 epoch 7，START command
  `85608bf8-10e5-46e9-9230-905e769ce921` 已进入运行历史。2026-08-12 在窄权限
  PostgreSQL capability `0040`、`EXACT_PREPARATION_ONLY` lane 与 RiskReviewer semantic-only
  输出边界闭合后，revision 5 的恢复 WAKE
  `000b7fb1-17de-41a7-8a00-6f0851d948dc` 已精确投递并应用；新初始 TeamRun
  `e78a506c-6d32-4c78-a54d-ce8fb20a4dca` 为 `COMPLETED / NOOP`。它执行 5 次获准的
  `qwen-plus` 模型请求，正式持久化完整 QueryPlan/Risk lineage，随后在任何 Search I/O 前完成
  exact preparation；`research_provider_calls=0`、`SourceFetch=0`、`provider_send=0`、
  `customer_side_effects=0`。随后已完成版本化的 preparation-provider / Study-provider 分离，
  不改写冻结的 `official-provider-binding:*` receipt。为刷新已到期窗口，revision 8 的恢复 WAKE
  `a242fa6c-1544-494f-8e74-a90116c86c70` 经正式 API/Celery/Temporal 路径完成；TeamRun
  `a714b5fa-473a-48c7-895f-f1f96f8983e2` 为 `COMPLETED / NOOP`，同样只有 5 次获准
  `qwen-plus` 请求，Search、SourceFetch、发送和客户侧副作用均为 `0`。V3 handoff 已原子创建新的
  `SELECTED` Hypothesis `2f743430-d214-4202-84d4-ffb054bfcac9` 与严格两轮 `BOUND` Study
  `9fcae953-2752-4fca-ae33-3755812ff92b`；两轮计划为 17:32/17:47 UTC，窗口截止 18:32 UTC，
  当前 `SearchRun=0 / SourceFetchAttempt=0`。新 Team build
  `live-research-team-v2-9376130ed4ccc2e9` 已精确登记为 semantic-Risk replay profile，未知 build
  仍失败关闭；全 binding Replay 为 `histories=14 / optional_missing=0 / expired=0`。首轮 canonical
  CNInfo `--check-only` 又捕获并修复 V3 `CN-JS` binding 被 loader 旧默认 `CN` 重建的地区漂移；现在
  preflight 为 `READY / network=0 / writes=0`，当前 Worker health 通过。用户当前 Pilot 指令已明确
  授权真实企业公开信息的有界只读搜索与 LIVE Shadow 验证，因此 18:06 UTC 正式执行首轮 canonical
  CNInfo exact-operation：1 个 Search provider operation 成功提交，外部写入、发送和客户侧副作用均为
  `0`；物理只读请求为 1 次 Search GET + 2 次 issuer-profile GET。该页实际有 2 个 raw hit，但两条
  issuer profile 均因
  `CNINFO_ISSUER_PROFILE_CARDINALITY_INVALID` 安全拒绝，故 accepted Candidate/locator 仍为 `0`；当前正在
  修复官方 profile 响应结构兼容和 QueryPlan→Study 查询窗口丢失，禁止手工补企业、URL 或证据正文。
  同一 receipt 已以 `provider_call_count=0` 回放并把无 cursor 的零候选 SearchRun 确定性结算为
  `COMPLETED`，没有再次联网；fresh outcome 的 provider count 已改为从 durable Search/Profile
  `network_started_at` 合计，失败的 profile GET 不再漏报。后继只允许走显式 no-result Study authority。
- official receipt→canonical readiness sink 与 canonical qualification→标准六门 Journey
  bridge/automatic coordinator 已通过代码发布门。三个正式 TeamRun 已幂等写入
  `TeamRun.usage` readiness receipt，但全部为 `BLOCKED`：official bridge 在外部 I/O 前没有
  canonical exact-operation graph，也没有 V1 staged source snapshot、官方登记主体或活跃采购
  信号。系统明确禁止事后补造 Search/SourceFetch 操作账本。
- 标准六门 bridge 以 expected decision 的 `id + decision_hash` 双绑定，重验
  `BOUND` Study 与 Campaign/runtime fence。精确当前 Mandate 控制面证据只能进入
  `REGION / ACCOUNT_TYPE / EXCLUSION` 三个政策门，其余三个企业事实门仍需独立
  公开或授权企业证据。自动 coordinator 只在精确六门为 `ELIGIBLE` 时物化
  Journey；当前 `REVIEW/UNKNOWN` 保持 Journey/Handoff/page 写入为 `0`。
- 2026-08-11 已将首轮 durable exact preparation 经新增的确定性 application 正式物化为
  1 个 `SELECTED` LIVE ProductMarketHypothesis
  `4a6097cd-1ff1-44f4-8497-e0e9fb54dbc5`。该 application 重验原 TeamRun 的
  PortfolioStrategist/GrowthLead Artifact 与 Application，并新增 2 条指向 Hypothesis 的
  application 和 1 条 hash-bound TeamRun receipt；`product_market_score=0`、
  `confidence=0`，模型建议的触达动作被收窄为“形成公开企业研究候选，不进行触达”。本次
  Provider、SourceFetch、Study、Campaign、qualification、Journey、page、send 均为 `0`，
  只完成正式业务链的 Product→Hypothesis 一步。
- 下一主线是在外部 I/O 之前建立 canonical exact-operation，接入 V1 staged
  snapshot、官方登记/地域和 ACTIVE buyer signal，并补齐标准六门仍缺的企业
  事实。三个生产 feature flag 仍全为 `false`；未达到这些门之前继续
  `RUNTIME_NO_GO`、零真实页面和零发送，不通过放宽 Gate 推进。

## 1. 仓库与本机运行快照

### 1.1 Git 状态

| 项目 | 当前值 |
| --- | --- |
| 分支 | `main` |
| 本地 HEAD | `d65c708 docs(infra): record duplicate tenant cleanup` |
| `origin/main` | 与本地一致（fetch 复核后 ahead `0` / behind `0`，已全部推送） |
| 已跟踪但未提交的路径 | 0 |
| 未跟踪路径 | 0 |
| 本次删除 | 0 |

P0 基线风险已解除：Growth 实现、验收文档、脚本和契约已按可审查边界提交，并已全部推送到
`origin/main`；当前工作树干净，可 review、bisect、回退。此前 36 个本地领先提交（含 2026-08-13/14
的 Catalog 托管库存与批量采集、Showroom 三产品营销体验、Growth canonical live research 管线与 Web
操作入口、阿里云隔离 Pilot 基础设施/镜像/部署栈/验收记录、租户退休加固与重复租户清理）现已同步
远端。后续整理提交仍必须按可审查边界提交，不能使用 reset、checkout 或清理命令覆盖现有工作。

当前已推送的关键提交：

| 提交 | 内容 |
| --- | --- |
| `3af03e7` | Showra monorepo 基线 |
| `a6e2b32` | Phase 0 验收记录 |
| `8dfb137` | Portfolio Autopilot 规格 |
| `313b806` | Catalog 粉末冶金企业、产品与生成鲁棒性 |
| `1f4ab5c` | Catalog 图片批量审核 |
| `d4510e7` | Catalog 托管库存与批量采集 |
| `f61ce8b` | Showroom 三产品营销体验 |
| `9dbbfd9` | Growth canonical live research 管线 |
| `1aa1f93` | Growth Web live research 操作入口 |
| `8c9448b` | 阿里云专用 Pilot 基础设施方案 |
| `c0d2e40` | 阿里云隔离 Pilot 基础与三套 RDS 部署 |
| `1d6d10b` | 生产可部署应用镜像 |
| `5e2d58d` | 隔离 Pilot 运行时 provision |
| `0b07301` | 生产 Pilot 部署栈 |
| `9d11263` | Pilot 生产上线验收记录 |
| `d650e7d` | 租户退休保护加固（nullable reverse join `FOR UPDATE` 修复） |
| `d65c708` | 重复演示租户清理记录与台账更新 |

### 1.2 2026-08-08 本机冒烟结果

本次重新执行 `make growth-smoke`，结果通过：

- PostgreSQL、Redis、Temporal Server 可用；
- 基础设施中的 Catalog/Growth PostgreSQL 数据库隔离检查通过；当前 Catalog 应用开发数据仍实际位于
  `services/api/db.sqlite3`；
- DRY_RUN、SANDBOX、LIVE 与 LIVE Shadow 最小权限、可见性及跨模式拒绝通过；
- Growth API liveness/readiness、Celery Worker、Agent Worker、Company Worker 通过；
- Runtime probe 产生 2 个 run、2 个 artifact、2 次 Continue-As-New，客户侧副作用为 0；
- 当前要求的 5 条 Temporal history Replay 通过；
- Growth Web 冒烟通过。

本次没有重新执行完整 `make growth-check`、全部 pytest、所有 Web 构建或历史 Slice acceptance；这些
结论继续引用各自最近一次已记录验收，不能把 smoke 冒充完整 CI。

本次同时完成两组只读定向回归：

- Account Discovery、SourceFetch、LIVE Shadow runtime 与 market-research ledger：174 项通过。该结果
  接受 `ACCOUNT_DISCOVERY_PROVIDER_FOUNDATION_ACCEPTED` 和
  `SOURCE_FETCH_CONFORMANCE_FOUNDATION_ACCEPTED`，不接受生产 Account Discovery、独立 SourceVerifier
  或 P2 已完成。
- 页面、SANDBOX 渠道/SMTP、Canary、Webhook、跟进、Handoff 和 Growth Web：184 项通过、3 项跳过。
  跳过项是当前 SQLite 无法验证的 PostgreSQL 跨连接/CAS/trigger 契约；所有测试均使用 mock/recording
  transport，没有客户侧网络发送。

## 2. Catalog 当前真实数据

以下数据来自 2026-08-08 对当前 Catalog 本地数据库的只读查询。当前开发配置实际使用
`services/api/db.sqlite3`，不是 PostgreSQL；范围为 `PM-BATCH-*` 与
`PM-GEROTOR-001`：

> 2026-08-14 续接注：当前权威业务数据已迁移到 §0 记录的阿里云生产 Pilot 部署（主演示组织、
> `55` 产品/`163` 媒体文件、`54` 推广档案、`5` 页面、`1` 套 WMS 映射）。本节以下数字是
> 2026-08-08 本地开发库的历史快照，仅用于回看当时边界，不再代表当前真实状态。

| 指标 | 当前值 | 解释 |
| --- | ---: | --- |
| 企业 | 1 | `SINTERA 精密烧结件有限公司` |
| 匹配产品 | 51 | 50 个批量产品 + 1 个黄金产品 |
| `ACTIVE` 产品 | 51 | 图册业务状态可用 |
| 当前 `PUBLISHED` snapshot head | 51 | 可通过 Catalog 版本化契约读取 |
| 已分配分类 | 51 | 50 个 `MODEL` 自动分类，1 个 `USER` 分类 |
| 图片/资产 | 156 | 其中 105 个标记为 generated |
| 资产 QA | 51 `NOT_REQUIRED`、98 `PASSED`、7 `FAILED` | 失败资产不能作为已通过公开素材使用 |
| AssetPack | 0 | 当前生成资产没有以 AssetPack 聚合 |
| 已发布推广档案 | 1 | 只有黄金产品 `PM-GEROTOR-001` |

必须区分两个结论：

1. `51/51 ACTIVE + PUBLISHED` 说明图册产品与快照可用。
2. 只有 `PM-GEROTOR-001` 当前具备已发布推广档案、批准 Claim、应用、商业约束、产能和 CTA；其余
   50 个产品不能因为图册已发布就伪装成已准备好主动营销。

Catalog 已完成或具备：

- 粉末冶金测试企业与真实形态产品录入；
- 上传原图后由系统自身流程生成衍生图，而不是由开发助手绕过上传入口直接生成；
- 批量图片审核接口与管理界面；
- 产品状态、自动分类、快照发布与 Catalog→Growth 版本化读取契约；
- 推广档案的 AI 草案、企业确认、发布及批量相关 API；
- Growth 专属 Showra 页面 create/publish/validate/disable 服务边界。

Catalog 尚未完成或不能宣称：

- 50 个批量产品全部具备经企业确认的推广事实；
- 所有 156 个资产都通过 QA；
- 资产自动聚合成完整 AssetPack；
- 图册产品 ACTIVE 等于 Growth 自动外发许可。

## 3. Growth 当前数据库快照

以下是 2026-08-08 当前开发数据库的只读统计。它反映本机开发运行累计对象，不是单次验收样本，也不
是甲方真实业务 KPI：

> 2026-08-14 续接注：当前权威 LIVE 业务数据已迁移到 §0 记录的阿里云生产 Pilot 部署（Growth `3` 个
> 组织、`55` 个 PortfolioReadModel、`23` 个 ProductSnapshot、`48` 个 TeamRun，LIVE
> DeliveryAttempt/SMTP ledger 均为 `0`）。本节以下数字是 2026-08-08 本机开发库的历史统计，不再
> 代表当前真实状态。

| 聚合 | 当前数量与状态 |
| --- | --- |
| CompanyGrowthTeam | 9：2 `ACTIVE`、7 `READY` |
| GrowthMandate | 36：DRY_RUN 9 `ACTIVE`、26 `SUPERSEDED`；LIVE 1 `DRAFT` |
| MarketExperiment | DRY_RUN 3：1 `PROMOTED`、1 `RUNNING`、1 `STOPPED` |
| GrowthProgram | DRY_RUN 1：`RAMPING` |
| AutopilotCampaign | DRY_RUN 4：3 `COMPLETED`、1 `RUNNING` |
| ProspectJourney | DRY_RUN 32：8 `ENGAGED`、8 `HANDOFF`、4 `SENT`、4 `REVIEW`、4 `EXCLUDED`、4 `DO_NOT_CONTACT` |
| DeliveryAttempt | DRY_RUN 28：全部 `DELIVERED` 模拟账本 |
| EngagementEvent | DRY_RUN 24：8 PAGE_OPENED、4 SPEC_VIEWED、4 SAMPLE_REQUESTED、4 INQUIRY_SUBMITTED、4 UNSUBSCRIBED |
| Handoff | DRY_RUN 12：全部 `OPEN` |

所有发送和互动数量都必须继续标记为模拟数据，不能在甲方页面混入 LIVE 漏斗或宣称真实送达、访问、
询价、退订或商机。

当前 LIVE market-research 本地表中 `SearchAttempt=11`（含失败/重试账本）、`SearchPageReceipt=1`、
`SearchCandidateObservation=2`，但 `SourceFetchAttempt=0`、`SourceEvidenceSnapshot=0`、
`LegalEntityIdentity=0`、`BuyerSignalObservation=0`、`ShadowQualificationDecision=0`，再次确认真实自主
验证尚未落账。

2026-08-10 的正式 Agent-led 运行使用独立 TeamRun official bridge ledger，不改写上述 legacy/canonical
market-research 统计。对应 SINTERA 组织新增 1 个 `COMPLETED / NOOP` TeamRun、9 个 WorkItem、7 个
AgentArtifact 和 7 个 ArtifactApplication；`ShadowQualificationDecision`、ProspectJourney 和
DeliveryAttempt 仍为 0。两组统计粒度不同，不能把 TeamRun evidence ref 误计成 canonical verified
account。

## 4. 已完成能力与证据边界

| 工作流 | 状态 | 已完成 | 不代表/仍缺少 |
| --- | --- | --- | --- |
| Phase 0 工程基线 | 已验收 | 独立 Growth API/Web、PostgreSQL、Redis、Celery、CI | 不代表业务链完成 |
| Catalog 产品组合契约 | 已实现 | 组合索引、按需快照、证据、事件、hash 和版本化 HTTP 边界 | 50 产品的推广事实仍不完整 |
| 公司级多 Agent 运行时 | DRY_RUN 已验收；LIVE 有限真实证据主链已验收 | CompanyGrowthTeam、Mandate、九角色 roster、WorkItem/Artifact/Event/Memory、Temporal 持久编排；Supervisor→ProductTruth→TeamRun V2、九岗位 `RUN/DEFER/BLOCK`、六个 proposal Agent、official bridge、SourceVerifier V3 child 与 Replay；正式 TeamRun 已形成 receipt-bound 买家证据 proposal | 主体/地域/活跃信号、canonical 通用 SourceFetch、qualification、Journey 和发送仍未完成 |
| Portfolio→Hypothesis | DRY_RUN 已验收 | 扫描 50 产品、准备度、选择产品市场假设 | DRY_RUN 使用 fixture/TestModel，不是真实市场判断 |
| Experiment→Graduation→Program | DRY_RUN 已验收 | PROMOTE/ITERATE/STOP/INCONCLUSIVE/REVIEW，RAMPING Program 与第二 Campaign | 不代表可以从 DRY_RUN 原地升级 LIVE |
| Journey 自动化 | DRY_RUN 已验收 | 硬门槛、页面/消息准备、模拟发送、事件、一次跟进、抑制、Handoff | 不证明真实企业、真实渠道或真实互动 |
| 幂等与恢复 | 已验收到 DRY_RUN 边界 | PostgreSQL receipts、Temporal Replay、Continue-As-New、Worker 强杀恢复 | 不等于生产 HA、备份、长期公平或 LIVE Provider 恢复 |
| 多租户/数量 | DRY_RUN 已验收 | 3 租户 × 50 产品、共享 Worker、有界并发、稳定账本和零外发 | 不证明无限扩量、长期运行或真实获客 |
| LIVE Shadow 安全基础 | `FOUNDATION_ACCEPTED` | split roles、RLS、operation fence、配额、transfer DTO、Broker/Provider 契约 | Slice 7 未完成；真实 Network/SourceFetch/Canary/发送不因该结论解锁 |
| 真实产品准备度 | 部分完成 | `PM-GEROTOR-001` 已通过 LIVE `STRICT_V2` 11 门槛并物化 READY | READY 只说明产品事实，不授权研究或发送 |
| 真实 Account Discovery | official 自动三轮 TeamRun cycle 已验收；通用路径未准入 | AccountResearcher 的冻结查询经确定性 Risk gate 调用 CNInfo 官方披露入口；Supervisor 在 3 个不重叠窗口自动执行 `ITERATE→ITERATE→STOP`，有界 PDF 复取与有条件 SourceVerifier proposal 通过周期验收 | 该 bridge 不是通用 exact-operation Network/canonical SourceFetch；issuer、region、active signal 仍为 `UNVERIFIED/UNKNOWN`，不能创建 qualification 或 Journey |
| Showra 页面 | `商品研究 Agent/私有页生产链 CODE_GO / RUNTIME_NO_GO` | Catalog 页面 Provider、固定 Growth variant、Showroom renderer、标准六门 page application、专用 ContentSpecialist Temporal/Worker、自动 dispatch/reconcile 和 disable lifecycle 已接线；canonical qualification→六门 bridge 与 coordinator 已通过代码门 | 本次未调用真实 Catalog HTTP；当前候选仍 `UNVERIFIED/UNKNOWN`、page=0，且缺事前 canonical exact-operation、官方主体/地域、ACTIVE buyer signal 和账户级补充事实；feature 默认关闭且尚无正式 Worker/Catalog LIVE 运行验收 |
| SMTP Channel | SANDBOX 能力已实现、默认关闭 | TLS、企业身份、白名单、持久账本、CAS at-most-once、UNKNOWN 禁止盲重试 | 只能消费已存在的 DELIVERY_READY Journey；没有服务端准备链、真实服务商/域名或 LIVE 发信；SMTP `SENT` 不等于最终送达 |
| Webhook/跟进 | DRY_RUN 规则已实现 | HMAC、幂等、停止/抑制/Handoff 与一次跟进规则 | 入口拒绝 SANDBOX/LIVE；普通事件无 Inbox→Temporal 消费链；没有 LIVE timer/发送接线 |
| Growth Web | 主要控制面已实现 | 登录、组织选择、Mandate 编辑/授权启动、经营看板、Journey 详情/时间线、Handoff 接受/解决；新增私有页版本的只读状态与受控 HTTPS 预览 | 预览只在页面当前、私有、READY 且 Campaign/binding 等可变门仍有效时显示；还未以完整 LIVE Pilot 数据完成甲方端到端验收 |

### 4.1 正式 DRY_RUN 里程碑

| 记录 | 已接受结论 | 关键边界 |
| --- | --- | --- |
| `phase-0-acceptance.md` | Phase 0 通过 | 工程基线 |
| `slice-2-acceptance.md` | Slice 2 本地通过 | 产品组合扫描与假设，不含 Journey |
| `slice-3-acceptance.md` | `DRY_RUN_JOURNEY_ACCEPTED` | 单 Campaign Journey，不是完整 E2E |
| `slice-4-acceptance.md` | `DRY_RUN_E2E_ACCEPTED` | 固定场景转正、第二 Campaign、零外发 |
| `slice-5a-acceptance.md` | `SLICE5A_FRESH_DRY_RUN_ACCEPTED` | fresh、恢复、幂等；不能作为 Slice 7 证据 |
| `slice-5b-acceptance.md` | `SLICE5B_MULTITENANT_DRY_RUN_ACCEPTED` | 3 租户×50 产品、有界并发；不能作为 Slice 7 证据 |
| `slice-7-live-shadow-foundation.md` | `FOUNDATION_ACCEPTED` | 只接受基础契约；Slice 7 仍未准入 |

Slice 5A 的正式 canonical ledger 为 50 个 PortfolioReadModel、2 个 PortfolioSnapshot、24 个按需
ProductSnapshot、12 个 Hypothesis、1 个 Experiment、1 个 GraduationDecision、1 个 GrowthProgram、
2 个 Campaign、16 个 Journey、14 个 DeliveryAttempt、12 个 EngagementEvent 和 6 个 Handoff；客户侧
外部副作用为 0。

Slice 5B 证明 3 个租户、每租户 50 产品、每租户 2 次有界执行，共 3,909 行 canonical ledger，attempt
3/4 的稳定证据 fingerprint 一致；但其历史脚本 ACL 缺口已在验收文档中降级说明，不能拿它证明
LIVE Shadow Broker 或真实网络路径。

### 4.2 2026-08-08 Root R4 垂直运行证据

在全新组织 `20a74cad-c9fa-47e2-b2f3-67e08b62ad0a` 上，`authorize-and-start` 自动进入
`PROGRAM_RUNNING`，形成：

- 1 个 `PROMOTED` MarketExperiment；
- 1 个 `PROMOTE` GraduationDecision；
- 1 个 `RAMPING` GrowthProgram；
- 2 个完成的 Campaign；
- 16 个 Journey、14 个 DeliveryAttempt、12 个 EngagementEvent、6 个 Handoff；
- 幂等重放返回同一 command；标准 STOP 后 binding=`STOPPED`、Team=`READY`；
- 客户侧外部副作用为 0。

该证据仍属于 `DRY_RUN/OFFLINE_REPLAY`，不能证明真实企业、真实页面访问或真实外发。

### 4.3 2026-08-09 获准真实模型（DeepSeek）接入

提交 `56b93fd`：建议层 12 个 Agent（3 portfolio + 4 journey + 5 program）在
`GROWTH_LLM_PROVIDER=deepseek` 时改用获准真实模型 `deepseek-v4-flash`（Claude Code DeepSeek 端点，
key 经 `$ANTHROPIC_AUTH_TOKEN` env 注入，不落盘）。

- 默认 `offline` 保持 FunctionModel/TestModel 确定性回归；deepseek 缺 key 或未知 provider 显式失败，
  绝不静默回退 mock/fixture（与 dashscope 缺 key 显式失败同一约束）。
- deepseek-v4-flash 默认 thinking 与 `tool_choice=required` 冲突，经 `extra_body` 显式关闭 thinking。
- 契约 `Reference`/`ContentHash`/`ReasonCode` 加 description 引导真实模型「逐字原样复制输入、禁止
  发明」；真实端到端 12/12 一次通过（无重试，PydanticAI 2.24 retries 路径存在库 bug）。
- `risk_reviewer`（BLOCK/REVIEW/ALLOW 是发送门槛输入）保持确定性 FunctionModel；AI 推荐不得覆盖
  确定性决策或成为发送许可。
- 真实端到端验证在定向测试中完成（测试本身只用 MockProvider，不产生真实调用）。

### 4.4 2026-08-09 真实搜索装载接线（DashScope Web Search）

新增 `providers/dashscope_loader.py`：把生产搜索执行链的装载缺口补上（此前
`DashScopeWebSearchProvider` 只在测试中构造，`load_frozen_search_execution_request` 生产未接线）。

- 未配置 `GROWTH_LIVE_SEARCH_PROVIDER` 时保持 HARD-BLOCK；设为 `dashscope-web-search-v1` 后从
  env 装载 provider，缺 `DASHSCOPE_API_KEY` / `GROWTH_LIVE_SEARCH_SOURCE_HMAC_KEY` /
  `GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY`（≥32 字节且彼此及与 api_key 分离）/
  `GROWTH_LIVE_SEARCH_TERMS_HASH` 任一显式 `RuntimeError`，绝不静默回退 mock/fixture
  （与 `growth_runtime.llm` 缺 key 显式失败同一约束）。
- `execute_real_search(request)`：构造 provider → `provider.search(request)` 返回签名结果页，供
  Ledger 侧 `commit_search_page_receipt` 消费；config 只读 `os.environ`（Temporal 沙箱约定）。
- `LIVE_SHADOW_PRODUCTION_NETWORK_HARD_BLOCKED_V1` 与 Network port 白名单未触碰（Slice 7B 形态
  HARD-BLOCK 保持；demo 路径搜索执行走 PostgreSQL broker 形态）。
- 13 个定向测试（fail-closed 矩阵 + MockTransport 端到端签名页验证）；Growth 后端 1831 全过，
  测试本身不产生真实网络调用。`.env.example` 增加对应配置项。

### 4.5 2026-08-09 SINTERA 黄金产品真实买家搜索实测

使用 `PM-GEROTOR-001 粉末冶金内外转子组件`、`LIVE / simulation=false`、真实 DashScope Web Search
执行只读搜索；没有调用页面、渠道、Canary 或发送能力，客户侧外部副作用为 `0`。

- 最新持久化 Study `f770c0e1-ac28-444a-83b4-40590dc1ad14` 第 1 轮返回 4 条原始命中，签名 receipt
  `67769eeb-9730-44b6-bcd0-de2dcfe0d0d2` 验证通过；2 条被规范化为 `UNVERIFIED` 候选，2 条分别因
  缺少完整企业主体、URL 不满足安全规则而拒绝。
- 两个候选为“佛山市辰实粉末冶金有限公司”和“杭州海向达粉末冶金有限公司”，均是同行供应商而非
  当前假设要求的液压泵/容积泵直接下游 OEM；`buyer_signal=UNKNOWN`，不得称为买家。候选的
  `jurisdiction_hint=CN-JS` 只是查询范围回填，与企业名称显示的佛山/杭州冲突，不能作为所在地事实。
- 基于真实产品快照中“润滑油泵及小型容积泵候选应用”重新执行两次不落业务账本的 Provider 诊断：
  Account Discovery 返回 `raw=5 / accepted=0`（4 条 URL 安全拒绝、1 条企业主体缺失）；Buyer Evidence
  返回 `raw=1 / accepted=0`（企业主体缺失）。两次 Provider receipt 均验证通过；这些诊断结果未创建
  Candidate/Journey，不能计入 Pilot 漏斗。
- 独立公开网页 sanity check 能找到江苏恒立液压、江苏诺亚液压、江苏国瑞液压、淮安胜源液压等真实
  泵/液压元件制造企业官网，说明市场中存在需要继续验证的潜在直接账户；但当前没有可复取证据证明
  它们采购该内外转子、make-or-buy 成立或存在有效 RFQ/招标，因此也不能升级为
  `VERIFIED_DIRECT_ACCOUNT` 或 `ACTIVE_BUYER_SIGNAL`。
- 当前阻断不是 Provider 连通性，而是研究输入与检索策略：setup 只识别 application key
  `application_scenario`，没有读取黄金产品实际的 `pump_application_candidate`，从而冻结了泛化的
  “粉末冶金内外转子组件 应用场景”；Account Discovery prompt 又要求搜索“生产厂家/制造商”，容易
  返回同业供应商。下一步应先修正应用事实选择、直接下游/竞争企业排除和地域证据语义，再创建新的
  不可变 hypothesis/study 轮次；不得改写现有账本或放宽证据门槛。
- 进一步代码审计确认当前真实 Pilot 搜索仍由 `setup_live_pilot`/`run_production_search_round` 管理命令
  直接建立假设并执行；正式 `AccountResearcher` 仍为 `tools=()` 的固定 proposal Agent，没有生成查询
  或调用只读 Search Tool。`SourceVerifier` 目前只有 v2 名称/DTO/契约测试，尚未接入 Agent、Workflow
  和真实 SourceFetch；轮次 finalizer 也把候选、核验账户与买家信号计数固定为 0。故 P2 已完成结论只
  能解释为账本、契约与确定性服务组件完成，不能解释为“Agent 团队已自主发现并独立核验真实企业”的
  运行态验收；下一切片必须先纠正该 ownership/wiring 偏差。

### 4.6 2026-08-10 独立真实买家证据复取测试

在不发送、不写入业务数据库的边界下，对公开企业披露做独立复取和交叉验证，结果见
`docs/growth/real-buyer-evidence-test-2026-08-10.md`。

- 湖南美湖智造股份有限公司 2025 年半年度报告和 2025 年年度报告同时披露其量产多类油泵，并把
  “内外转子”列为主要采购原材料；结论可标记为
  `BUYER_EXISTENCE=VERIFIED / CURRENT_CATEGORY_PROCUREMENT=VERIFIED`。
- 2024 年收购公告进一步证明苏州莱特曾是其泵类滑块、转子的核心供应商之一，且具备 8AT 变速箱油泵
  内外转子产品；同时该收购构成垂直整合反证，`NEW_SUPPLIER_OPENNESS` 和当前 RFQ 必须保持
  `UNKNOWN`，不能由采购事实推导采购意向。
- 该企业位于湖南，超出当前 `allowed_regions=[CN-JS]`；本轮只证明真实市场中存在买家，不得绕过
  Mandate 创建 qualification、Journey 或发送资格。江苏范围内目前只有高匹配 OEM，仍缺 make-or-buy
  的公开原始证据。
- 当前系统落账仍失败：生产库五类 SourceFetch/主体/买家信号/资格对象均为 `0`，真实 binding 不支持
  fetch，缺通用官方披露与官方登记 adapter，且 SearchRun 生命周期不允许随后 reserve SourceFetch。
  SourceFetch 账本、签名 sink 与资格门隔离定向测试通过 `67/67`，说明可复用门禁存在，但 Agent-led
  接线尚未完成；本轮没有手工插入数据库或把搜索结论冒充 canonical evidence。

### 4.7 2026-08-10 SourceVerifier 与官方证据基础切片

本轮开始把人工复核过的动作收回到 SourceVerifier 的正式职责边界，但验收状态仍为
`FOUNDATION_PARTIAL / AGENT_LED_E2E_NOT_ACCEPTED`：

- 新增 SourceVerifier V3 的独立九角色 WorkItem、PydanticAI Agent、Temporal Workflow/Activity、冻结
  admission、Artifact 和 Replay 测试切片。模型只可提出八项 predicate proposal；Artifact application、
  领域写入和 Journey 准入仍由确定性服务掌握。进入模型前会删除上游 `evidence_status/reason_codes`，
  只保留与 fetch receipt/verification hash 绑定的官方摘录和 lineage，避免 Verify Agent 机械复述前一
  组件的语义结论；该能力当前只通过 OFFLINE Replay 证明。
- 资格服务不再允许调用方凭一条 buyer-signal snapshot 自报官网归属、直接客户、一跳下游或
  make-or-buy 为 PASS。上述 PASS 必须携带 `LIVE / simulation=false`、不同
  `ACCOUNT_RESEARCHER→SOURCE_VERIFIER` WorkItem 的 accepted Artifact；服务重读每个
  SourceFetchAttempt/Snapshot/content hash 后创建 `ArtifactApplication`，Journey admission 再次复核。
- 新增通用公开官方 PDF V2 transport/provenance adapter，以及完整页码/文本 span、content hash、
  Provider config hash 和 HMAC receipt。Adapter 固定
  `publisher_identity_verified=false / semantic_extraction_verified=false / semantic_grants=[]`，不能自证
  发布方、采购事实或买家资格。
- 用该 adapter 重新只读复取美湖 2025 半年报：receipt 验签通过，`1,140,729` bytes、`181` 页、前
  `40` 页投影，content hash 为
  `sha256:ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b`；第 9 页命中
  “月牙形摆线齿轮式变速箱油泵”，第 21 页同时命中“公司采购的主要原材料”和“内外转子”。2024
  收购公告也以同一路径复取并验签，hash 为
  `sha256:500f18328779c944a473a6c8506aa7569009df19858160a75711f6c94849672d`。
- source locator 已有 AES-GCM、一次兑换、过期和防重放基础，并绑定 organization、Study、Search
  attempt/result、candidate、source document hash、Provider/config、source/network policy、binding
  epoch/generation/revocation epoch 与 fetch attempt；当前仍是进程内实现，未接 Search Provider 或
  Network Worker。
- 本次变更聚焦测试为 `160/160`；完整 Growth 后端测试按四个新进程区间执行，合计
  `1698 passed / 232 skipped / 0 failed`（1930 collected）。全量 Ruff、`makemigrations --check --dry-run`
  和 `git diff --check` 通过。单进程全套曾在约 85% 的既有 Temporal 资源段长时间无进展，因此采用
  分区新进程复跑；四段均正常结束，未把中止的单进程结果冒充通过。
- 生产解锁前仍有硬阻断：Provider V2 未注册；Search admission 仍为 `SEARCH_ONLY`；Network Worker
  仍 HARD-BLOCK；DNS 解析/公网地址固定和 peer attestation 未实现；PDF 解析尚未放入有 CPU/内存/墙钟
  限额的隔离进程；官方登记 Provider、locator 持久 CAS/GC、SourceFetch Django port 及 Agent-led
  TeamRun 接线均未完成。本次 real probe 不是 canonical DB lineage，也未产生任何第三方外部副作用。

### 4.8 2026-08-10 九岗位统一协调与结构化交接基础

为避免旧的 Portfolio 四岗、Journey 四岗和独立 SourceVerifier 各自运行后在产品上表现为其他岗位
`OFF RUN`，新增一个独立、Replay-stable 的 LIVE research coordinator 切片：

- 冻结顺序为 `PortfolioStrategist → MarketResearcher → GrowthLead → AccountResearcher →
  RiskReviewer → SourceVerifier → ExperimentManager → ContentSpecialist → EngagementAgent`。Risk 必须在
  首个 Search reservation 前；SourceVerifier 必须在 discovery 后；Content/Engagement 只能条件运行。
- 每个岗位都必须在同一时间轴中出现。可执行岗位为 `RUN`；暂缺资格、授权、事件或时间窗口时为
  `DEFER` 并带明确 wake event；确定性门失败为 `BLOCK`。未调用岗位强制 model request、Artifact、
  Application、Provider call 全部为 0，禁止制造“看起来运行过”的假收据。
- 岗位之间没有自由文本共享聊天。Workflow 按白名单传递必要的 AgentArtifact/ArtifactApplication ref；
  SourceVerifier 的上游 Agent ref 强制为空，只能在未来生产 port 中从独立 Search/SourceFetch receipt
  evidence index 取证。当前回归场景断言交接引用数为 `[0,1,2,1,1,0,3]`。
- 新增 AccountResearcher `AccountDiscoveryQueryPlanV2`、QueryPlan RiskReviewer 和 Round
  ExperimentManager 三个 proposal-only PydanticAI Agent；QueryPlan Schema 拒绝 URL、个人联系方式、
  Provider 凭据、`VERIFIED_*` 授予、越 Mandate 地区、重复 variant 和预算不对账。三个 Agent 均为
  `tools=()`，真实 Search Tool 尚未接入。
- 新增 coordinator 专用 Worker/队列/build identity；其 registry 不包含 Search、SourceFetch、页面、
  渠道或 send Provider。新增 contracts/Agent/Temporal/Replay 测试合计 `27/27` 通过；再与
  SourceVerifier、locator、官方 PDF、SourceFetch ledger、qualification 和 finalizer 联合执行，合计
  `161/161` 通过。Ruff、迁移漂移和 `git diff --check` 通过；客户侧副作用为 0。
- 本节当时的验收状态为 `COORDINATOR_FOUNDATION_ONLY / AGENT_LED_E2E_NOT_ACCEPTED`。生产 Django
  port、六 Agent 与 SourceVerifier child bridge 后续已由 §4.9 接线取代；exact-operation Search、真实
  SourceFetch 和 canonical buyer evidence 阻断继续成立。

### 4.9 2026-08-10 正式 Agent-led 控制面、ProductTruth 与生产接线

本节接线完成时状态（已由 §4.11 的正式运行取代）：
`CONTROL_PLANE_WIRED / PRODUCT_TRUTH_WIRED / TEAM_PORT_WIRED / BUYER_EVIDENCE_E2E_NOT_ACCEPTED`。

新的正常运行路径已从旧管理命令切换为：

```text
Mandate 授权 API
→ LIVE research Supervisor root
→ ProductTruth child（签名 Catalog HTTP，只读物化）
→ 九岗位 TeamRun V2
→ Portfolio / Market / Growth / Account QueryPlan / Risk Artifacts
→ 确定性 Risk-gated Search stage
→ SourceVerifier V3 child（仅在独立 evidence index 就绪后）
→ ExperimentManager round proposal
→ Content / Engagement 按资格或事件显式 DEFER/BLOCK
```

本轮完成：

- 正常授权入口改用 `authorize_and_start_live_research_team`，创建独立
  `AGENT_LED_LIVE_RESEARCH_V2` binding、Supervisor workflow ID 和九岗位 WorkItem refs；START 仍经
  PostgreSQL outbox/Celery 幂等投递，不在 HTTP 请求中运行 Agent。
- 每次 TeamRun 前先运行独立 ProductTruth child。Production Activity 只通过版本化、签名 Catalog HTTP
  gateway 调用现有 operational materialization，并把 portfolio、assessment ref/hash/status、Catalog
  调用计数和零副作用冻结成 receipt。零 `READY` 时九个岗位统一 `BLOCK`；最新 NOT_READY/REVIEW
  不得回退到旧 READY。
- 生产 Django/PostgreSQL port 与确定性 Agent input projection 已接线。Portfolio 输入只包含当前
  ProductTruth receipt 中的 READY 产品；`VERIFIED_FACT` 与 `SUPPORTED_INFERENCE` 分栏，
  `UNKNOWN/HYPOTHESIS` 无法进入事实字段；`blocked_industries` 在 Portfolio、Market、Growth 三层重验。
- 同一 TeamRun 中已有六个一次模型请求的 proposal Agent：PortfolioStrategist、MarketResearcher、
  GrowthLead、AccountResearcher、QueryPlan RiskReviewer、ExperimentManager。它们不持有 Search、
  SourceFetch、页面、渠道或 send tool；QueryPlan/Risk Artifact 应用后只能申请确定性 Search stage。
- SourceVerifier 通过 typed bridge 接入独立 V3 child Workflow，强制零上游 Agent Artifact，只能消费与
  Search/SourceFetch receipt 绑定的 evidence index。没有 candidate/evidence 时为 `DEFER`，不会伪造
  Artifact。ContentSpecialist 和 EngagementAgent 同样以明确 wake event `DEFER`，不再显示成 `OFF RUN`。
- 正式进程包含三个隔离 poller：Supervisor、ProductTruth、TeamRun V2。默认开发启动和 smoke 已切到
  该 runtime；旧 `setup_live_pilot` 与 `run_production_search_round` 只有显式
  `--legacy-search-only-diagnostic` 才能运行，且结果不得冒充 Agent 团队产物。
- ProductTruth、Team、Supervisor、控制面、Replay、worker release、V1/V2/V3 encrypted transfer 的
  本轮定向验证为 `259 passed / 6 skipped / 0 failed`；Ruff、migration drift 和 `git diff --check`
  通过。跳过项是环境门禁型测试；客户侧外部副作用为 `0`。

必须同时保留以下边界：

- 生产 Search stage 目前仍固定返回
  `QUERY_PLAN_TO_EXACT_OPERATION_MAPPING_NOT_IMPLEMENTED`，receipt 为 `admitted=false`、
  Provider call 为 `0`。因此这次接线没有触发 DashScope，也没有产生新候选。
- Encrypted transfer V3 只接受
  `TRANSFER_V3_CONFORMANCE_ACCEPTED`：它显式冻结 `SEARCH | ACCOUNT_DISCOVERY` 的 operation kind，
  但仅允许 pinned no-socket provider，且 `production_network_hard_blocked=true`；没有注册真实 DashScope
  Network runtime。
- SourceFetch、官方登记、locator 持久兑换、受限 PDF 解析服务和 evidence preparation 尚未进入正式
  Worker。SourceVerifier 没有真实 evidence index 时只能 DEFER；新链仍没有
  `SourceEvidenceSnapshot`、qualification、LIVE Journey 或 canonical 真实买家证据。
- 正式 Worker 要求获准 DeepSeek 配置和 Catalog 内部签名配置，缺任一即在连接 Temporal/运行模型前
  失败关闭；当前本机这些正式凭据未配置，所以本轮是代码与定向测试接线，不是新的 LIVE model run。
- 当前展示公司的 active binding 仍是旧 `showra-growth-live-shadow-workflow-v1`，不能被新入口静默
  复用或覆盖。旧账本有 2 个无活跃 attempt 的 RUNNING SearchRun；必须先按明确 cutover 流程结清并
  退休旧 binding，再创建新 history。由于新 Search 尚未具备功能等价，本轮没有执行该数据切换。
- 美湖智造仍只是独立只读复取的市场证据，且超出当前 CN-JS Mandate；它没有被手工插入 Agent-led
  canonical lineage，也没有因此获得 Journey 或联系许可。

### 4.10 2026-08-10 搜索 Provider 最小对比与可复取 Pilot

本节搜索对比完成时状态（已由 §4.11 的正式运行取代）：
`READ_ONLY_SEARCH_BENCHMARK_ACCEPTED / OFFICIAL_FETCH_ACCEPTED /
LIVE_AGENT_MODEL_NOT_RUN / CANONICAL_ADMISSION_NOT_CREATED`。

- 同一买家证据目标下，DashScope V2 最新真实调用为 1 次 Provider call、7 条原始文档、1 条 accepted
  document、0 条官方 PDF；`max` 与限站点 `turbo` 探针也没有改善官方来源召回。它不是不可用，但不应
  再作为监管公告证据的唯一入口。
- 新增无企业 seed 的 CNInfo 官方全文 discovery 和法人名精确 lookup。前者一次公开只读 GET 的真实
  探针约 `0.59–0.82s`，上游 46 条、首屏 30 条、有界输出 10 条官方完整 PDF；后者能精确返回美湖
  2025 年半年报和年报。两类 receipt 均在进程内验签，客户侧副作用为 0。
- 官方 discovery 已从“发布日期排序后截前 10 条”改为巨潮官方全文检索使用的相关性排序
  `sortName=nothing`，并把策略冻结进 query/prompt/receipt hash。默认复合 terms 的已知美湖半年报由
  截断外回到 bounded rank 3；摘要文档继续排除。
- 新增的 Pilot bridge 显式区分原始文档、accepted document、官方文档、唯一法人提示和已核验企业；
  不再把两个 URL 误报为两家公司。所有 discovery issuer/legal-name hint 都保持 `UNVERIFIED`。
- `run_real_buyer_evidence_pilot --fetch-only` 已真实复取美湖半年报，receipt/官方路由验证通过，内容
  哈希为 `sha256:ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b`。
  只给 `DIRECT_ACCOUNT_ROLE` 和 `MAKE_OR_BUY` 提供 receipt-bound 摘录；`ACTIVE_BUYER_SIGNAL` 与
  `SIGNAL_FRESHNESS` 保持空证据，八个最终 predicate 均为 `UNKNOWN`，资格/Journey/外发写入均为 0。
  当前零配置 fetch-only 使用进程临时 HMAC key并输出 `receipt_durable=false`；它证明本次 transport 与
  摘录闭包，不冒充可跨进程复验的正式账本。
- “AI 自主搜索”的目标接口已明确为 Agent 生成并迭代 terms、官方 disclosure Tool 执行只读检索；
  当前本机没有正式 `GROWTH_LLM_*` 配置，因此本轮没有把离线模型冒充 LIVE SourceVerifier。完整
  Agent model proposal 仍须真实获准模型配置后运行。当前 official Pilot 只执行一个 Agent-owned
  variant 的一次 GET，尚未把结果回传给 AccountResearcher 做 2～3 次有界 query rewrite。
- 详细统计、证据边界与可复取链接见
  `docs/growth/real-buyer-evidence-test-2026-08-10.md` §5.2。

### 4.11 2026-08-10 正式 Agent-led 真实买家证据 proposal E2E

状态：`AGENT_LED_REAL_BUYER_EVIDENCE_PROPOSAL_E2E_ACCEPTED / QUALIFICATION_NOT_CREATED / ZERO_SEND`。
本节取代 §4.9 和 §4.10 中“尚未做 LIVE model run / official bridge 尚未接线”的当前态描述；两节仍保留
为历史接线和搜索对比证据。

正式运行对象：

| 对象 | 值 |
| --- | --- |
| Organization | `c9a45e22-2ab0-4e34-9e14-687a225c5132` |
| CompanyGrowthTeam | `739a209b-ea59-45bf-9f26-2d8e211ef0da` |
| GrowthMandate | `a3f6422d-0376-4ec2-9157-1d2f1862b356`，`ACTIVE / v2` |
| RuntimeBinding | `95be6e5e-571c-40ec-a4c5-754b157fc00b` |
| TeamRun | `8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e`，`COMPLETED / NOOP` |

- ProductTruth 从真实 Catalog `PM-GEROTOR-001` 快照开始；Portfolio、Market、Growth、Account、Risk、
  SourceVerifier、Experiment 七个 WorkItem `SUCCEEDED`，Content 与 Engagement 因尚无 qualified Journey /
  verified event 而明确 `DEFER`。共持久化 7 个 `ACCEPTED` Artifact 和 7 个 Application。
- 正式 Worker 使用 DashScope `qwen-max`；时间轴记录 7 个模型请求。Agent 只输出受限 semantic
  decision，服务端从冻结输入确定性水合 refs、hash、codes 和零副作用字段，没有把模型自由文本当
  lineage 或许可。
- AccountResearcher 在无企业 seed 的情况下形成官方 one-shot QueryPlan；Risk 的 proposal 为
  `ALLOW` 后，确定性门只准入 CNInfo 官方 disclosure GET 和最多 6 次 `static.cninfo.com.cn` PDF
  只读复取。实际为 `CNInfo=1`、PDF attempts=`5`、verified documents=`3`、selected rank=`5`。
- 入选文档为美湖 2025 年半年度报告，内容 hash 为
  `sha256:ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b`。SourceVerifier 独立消费
  receipt-bound evidence index；`DIRECT_ACCOUNT_ROLE` 与 `MAKE_OR_BUY` 为 `SUPPORTED`，其余六项
  为 `UNKNOWN`，`qualification_grant_count=0`。
- 候选发行人身份保持 `UNVERIFIED`，地域保持 `UNKNOWN`；当前 Mandate 为 `CN-JS`，因此 finalizer
  正确返回 `BUYER_EVIDENCE_PROPOSAL_RECORDED_SCOPE_UNCONFIRMED` 和 `NOOP`，没有创建 qualification、
  ProspectJourney、DeliveryAttempt、SMTP ledger、EngagementEvent 或任何客户侧写操作。
- 修正口径后的 `audit_live_research_team_run` 以 PostgreSQL `READ ONLY` 和 Temporal 只读查询复核同一
  TeamRun，返回 `accepted=true / failures=[]`。16 个终态 refs 严格为
  `1 result + 7 artifacts + 7 applications + 1 evidence snapshot`；root 为 `RUNNING / WAITING`，成功 child
  为 `COMPLETED`。验收没有 dispatch command、WAKE、Provider、模型或数据库写入。

该验收证明“九岗位正式运行链可以自主形成并保存官方资料约束的买家证据 proposal”。它不证明美湖已
成为 Mandate 内 verified account，也不证明主体、地域、ACTIVE buyer signal、新供应商开放性、采购
渠道或发送资格。TeamRun official bridge 也不是通用 Network Worker 或 canonical 通用 SourceFetch；
这些能力仍须独立准入、持久化和验收。

### 4.12 2026-08-10 单轮真实候选 batch 扩展验收

当时状态：`READ_ONLY_SINGLE_ROUND_BUYER_BATCH_ACCEPTED / FORMAL_BATCH_BRIDGE_WIRED /
MAX3_SCHEDULER_NOT_WIRED / ZERO_SEND`。本节记录当时的单轮候选批量能力，不改写 §4.11
已验收 TeamRun 的历史账本和单候选结论。

本轮只提供 organization ID 与已完成的 source TeamRun ID，命令从 accepted
AccountResearcher Artifact 重读查询，不接受操作员传入企业名、URL 或 query：

| 对象 | 值 |
| --- | --- |
| source TeamRun | `8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e` |
| 执行模式 | `LIVE / simulation=false / COMPLETED_READ_ONLY_BATCH` |
| Agent-owned query | `粉末冶金内外转子 + 油泵` |
| 发现 | CNInfo 原始文档 `10` → `UNVERIFIED` issuer groups `3` |
| Provider 调用 | CNInfo `1` + PDF attempts `3` = `4` |
| PDF 结果 | `2 SUCCEEDED / 1 FAILED` |
| SourceVerifier 模型 | DashScope `qwen-max`，总请求 `1` |
| 业务表 delta | 全部 `0` |
| 下游副作用 | qualification/Journey/page/channel/delivery/send 全部 `0` |

发行人组结果：

| 发行人提示 | PDF 复取 | SourceVerifier | 结论边界 |
| --- | --- | --- | --- |
| 美湖股份 | 成功，核心证据完整 | `qwen-max` 1 次 | `DIRECT_ACCOUNT_ROLE` 与 `MAKE_OR_BUY` 为 `SUPPORTED`，其余 6 项 `UNKNOWN` |
| 海昌新材 | 成功，但核心证据不完整 | 0 次，确定性跳过 | 8 项保持 `UNKNOWN` |
| 江苏雷利 | 失败 | 0 次，确定性跳过 | 8 项保持 `UNKNOWN` |

这里的 issuer group 只是以 CNInfo organization/security-code 组合得到的去重单元，不是
`LegalEntityIdentity`。三组 identity 全部为 `UNVERIFIED`，region 全部为 `UNKNOWN`；没有任何
`VERIFIED_LEGAL_ENTITY`、`VERIFIED_DIRECT_ACCOUNT`、qualification grant 或可发送 Journey。

正式运行路径同时已接入 V2 batch：同一 Search-stage CAS 将签名的 batch receipt 存入
TeamRun usage `live_research_official_batch_results_v2`，重放不再发起第二次网络调用。单轮上限为
10 份文档、5 个发行人验证、5 次 PDF 复取；为保持现有 SearchStage/SourceVerifier V3
契约，V1 兼容投影只选第一个核心证据完整的发行人，其余发行人仅留在 V2 batch 账本。

在 §4.12 记录节点，已有最多 3 轮、轮间全局去重与无净新即 STOP 的纯策略契约，但它当时
只对已持久的不可变 round snapshot 做无 I/O reducer，还没有 Supervisor WAKE/Temporal child
自动创建后续 TeamRun 的运行证据；因此当时只能称“单轮有界 batch 可用”。该限制已由
§4.13 的三轮运行验收取代。

### 4.13 2026-08-11 自动三轮官方资料发现验收

状态：`LIVE_AUTOMATIC_MULTI_ROUND_OFFICIAL_DISCOVERY_ACCEPTED /
QUALIFICATION_NOT_CREATED / ZERO_SEND`。本节取代 §4.12 的“自动调度未接”当前态；
§4.12 仍保留为单轮 report-only 与接线过程的历史证据。

正式运行对象：

| 对象 | 值 |
| --- | --- |
| RuntimeBinding | `9be172b9-fda0-4b04-bf12-98074c87f40b`（epoch 6） |
| research cycle | `official-research-cycle:f04b4dba409a0b1e5bd1238d0dfb34c4` |
| 执行模式 | `LIVE / simulation=false` |
| 决策序列 | `ITERATE → ITERATE → STOP` |
| Temporal | Supervisor `WAITING` |
| 独立验收 | `accepted=true / failures=[]` |

三轮不重叠窗口与确定性决策：

| 轮次 | TeamRun | 公开披露窗口 | observed / net-new / evidence-complete / SourceVerifier | action |
| --- | --- | --- | --- | --- |
| 1 | `330e4be9-aefa-4f75-aff4-a0ae0a1170c4` | `2025-08-10..2026-08-10` | `6 / 6 / 1 / 1` | `ITERATE` |
| 2 | `8ff8b9cf-1226-53dd-aed0-285bdead48b2` | `2024-08-09..2025-08-09` | `6 / 2 / 0 / 0` | `ITERATE` |
| 3 | `fe054888-6b78-5652-aff6-8be77a2d577d` | `2023-08-10..2024-08-08` | `7 / 4 / 0 / 0` | `STOP` |

- 三轮统一受 Mandate 冻结 authority 和周期全局 issuer-key 去重约束；后续 TeamRun
  由前轮持久化 `ITERATE` 决策驱动，不需要操作员提供企业、URL、搜索结果或证据。
- 全周期合计 `3` 次 CNInfo 公开检索、`30` 份官方文档、`11` 个发行人候选验证任务、
  `11` 次 PDF 只读复取与 `1` 次 SourceVerifier 模型请求。零 plan 轮次没有为了
  凑数调用模型，第 3 轮到达冻结最大轮数后确定性 `STOP`。
- 运行中一份 PDF 的分页安全文本在拼接后形成联系方式样式。修正后 adapter
  对拼接投影再检测 PII，返回不可重试的安全错误；调度链将该候选的 fetch claim 记为
  `FAILED` 并继续处理本轮其他候选，不会把被拒绝文本升级成证据。
- 第 2、3 轮的 SourceVerifier plan 为 `0`，runtime 按契约不写空 settlement ledger。验收器
  原先把这种缺省误判为账本丢失；现只在 plan-key 集合为空时归一化为空账本，有 plan
  时的任何 ledger 缺失仍会使验收失败。
- 验收器在同一只读 PostgreSQL 快照与 Temporal 查询上复核全部轮次；qualification、
  Journey、page、channel、DeliveryAttempt、Provider send 和客户侧副作用计数均为 `0`。

这次验收证明的是“自动多轮发现、公开官方来源只读复取、证据不足候选失败关闭”。
CNInfo 发行人提示仍是 `UNVERIFIED` 去重单元；本结论不授予法定主体、地域、直接客户、
活跃采购信号、qualification、Journey、渠道或发送资格。

### 4.14 2026-08-11 专属私有页面代码切片

状态：`DEDICATED_CONTENT_SPECIALIST_PRIVATE_PAGE_CODE_GO /
LIVE_PRIVATE_LANDING_PAGE_RUNTIME_NO_GO / ZERO_SEND`。

本切片在不放宽企业资格与发送门禁的前提下，补齐了“已存在合格 LIVE Journey 时如何
创建和查看专属页”的受控代码路径：

- Catalog 公开页配置显式冻结
  `page_variant=GROWTH_PERSONALIZED_V1` 和 `template_version=sintera-pm-dfm-v1`；Showroom 只对该
  variant 使用专用 Growth renderer，保持单一 CTA，分层显示事实、有依据推断和未知项，
  不把证据 ref 或内部 token 暴露给访客。
- Growth API 新增独立 LIVE page-only application service。它仅接受标准六门业务 Gate
  精确全 PASS 的 `LIVE / simulation=false / ELIGIBLE` Journey，不允许用 SourceVerifier 的八个
  proposal predicate 或单纯行状态代替标准六门。服务以冻结 Catalog ProductSnapshot、批准
  Claim、账户与 evidence ref 生成确定性模块，并在 create→publish→validate 各阶段重验
  authority 与内容 hash。
- 九岗位中的 `ContentSpecialist` 已实现为专门的商品研究与页面策划 Agent。确定性投影只读取
  Growth 经版本化 Catalog HTTP 合约物化的不可变 ProductSnapshot，不导入 Catalog ORM 或读取
  Catalog 数据库；输入区分已核验商品事实、有依据推断、技术/商业约束、产能、认证、应用、批准
  OUTBOUND Claim 与 CTA 能力。模型一次请求、零 tool，只能选择 1～4 个批准 Claim 的 ordinal、
  页面强调角度、CTA intent 和未知项披露位置；服务端再水合完整 ref/hash/evidence，确定性模板负责
  最终正文，模型不能把推断写成事实。
- 页面任务使用独立 PINNED Temporal Workflow、专用 task queue 和只注册商品投影/Agent proposal/
  私页 materialization/finalize/failure-finalize 的 Worker；不注册 Search、SourceFetch、Channel 或 Send。
  新建且精确满足六门的 LIVE ELIGIBLE Journey 在事务提交后触发稳定 Workflow ID；Celery 只负责
  丢失 dispatch、失败孤儿和页面生命周期的可重建短对账，不运行 Agent。
- Agent proposal 先落 `AgentArtifact + ArtifactApplication`，页面 Activity 再在 Provider I/O 前后
  重验 Journey、ProductSnapshot、Claim、qualification、Mandate、Campaign、binding epoch/generation
  和 stop latch。create→publish→validate 成功后仍只得到私有 READY preview；所有 load/model/
  persist/materialize/finalize/timeout 失败均有幂等 TeamRun 终态收口，已记录 upstream create 的未知
  结果不会自动重发。Provider 的 pre-call marker 与 post-call outcome 分开记账，崩溃窗只报告保守
  上限而不伪造精确调用数；Workflow deadline 会覆盖迟到的 finalize，失败 READY 页随后进入 disable
  lifecycle，而不会留下 Temporal 失败、PostgreSQL 却成功的分裂终态。
- 幂等 claim 与上游回执恢复已收紧：已记录 upstream 身份的尝试不会在重试时再发
  create，Provider 回传的 preview origin 必须与冻结请求一致。Growth Web 不自行拼接 URL；
  只在服务端给出受控 HTTPS `preview_url`、页面为当前私有 READY 版本，且 Campaign
  和 runtime binding 等可变门仍有效时显示预览；Campaign `PAUSED` 或 binding
  `STOPPED` 会立即隐藏链接。
- 生命周期对账会先在数据库筛选 Campaign pause、Mandate revoke/expiry、runtime pause/stop、
  Journey stop latch、页面到期或失败 application，只调用 Catalog `disable`，不会调用 create/
  publish/validate；有任何历史页面的 Journey 不会被 pending scanner 自动重建，必须有新的显式动作。
- 页面成功只持久化当前 `PersonalizedPageVersion` 并绑定 Journey。Journey 仍保持
  `ELIGIBLE`，`delivery_readiness` 仍为 `NOT_READY`；路径不创建 channel、message、
  PolicyDecisionRecord、DeliveryAttempt 或 send command，也不改写任何当前三轮发现对象。

定向门禁结果：Catalog CTA/page bridge `14/14`；Growth backend 商品 Agent、Temporal Replay、
Django port、page application、生产调度、Worker、失效停用和 runtime replay 联合 `149/149`，相邻
架构/Journey 回归 `16/16`；
Web 全量 `37/37`（Showroom `5` + Growth `32`）。Catalog 与 Growth
两个 Python 项目的 Ruff 和 `makemigrations --check`、两个 Web 应用的 typecheck/build，以及 CSS
lint/format 均通过。这些是无真实 Catalog HTTP 的代码与回归证据，不是新的 LIVE 业务
运行或真实页面可达性证据。

当前三轮 issuer candidate 的主体和地域仍为 `UNVERIFIED/UNKNOWN`，canonical
qualification、LIVE Journey 和真实 page 继续为 `0`。上线前仍缺少两个运行闭环：

1. 在未来检索/复取 I/O 前建立 canonical exact-operation，取得官方主体/地域、ACTIVE buyer
   signal 和账户级补充事实，使已完成的 bridge 能确定性产出标准六门 `ELIGIBLE` Journey；
2. 用获准真实模型、正式 Catalog 凭据和专用唯一 Worker 开启 feature，以一个真实合格 Journey
   验证 create→publish→validate、受控预览、pause/stop/expiry→disable 和 Replay/恢复。

因此本切片只接受 `CODE_GO`，明确拒绝 `RUNTIME_GO`；不能宣称当前已自动生成真实
客户专属页。

### 4.15 2026-08-11 official→canonical readiness 与标准六门接线

状态：`OFFICIAL_CANONICAL_SINK_READINESS_CODE_GO /
CANONICAL_APPLICATION_BLOCKED / RUNTIME_NO_GO / ZERO_SEND`。

official bridge 的三个正式 TeamRun 已真实、幂等地把只读准备结果写入
`TeamRun.usage.live_research_official_canonical_sink_ledger_v1`；该写入只记录 readiness，
没有创建 canonical 业务对象：

| TeamRun | readiness | `preparation_receipt_hash` |
| --- | --- | --- |
| `330e4be9-aefa-4f75-aff4-a0ae0a1170c4` | `BLOCKED` | `176e2c2be70fed675469ab3df602eb91aaaaaed3a498c62ebe3f0bef4642d526` |
| `8ff8b9cf-1226-53dd-aed0-285bdead48b2` | `BLOCKED` | `f1dac5a7dda9805d7609418ba9c65d7777713a07241b9caa02bffd1ae8617c30` |
| `fe054888-6b78-5652-aff6-8be77a2d577d` | `BLOCKED` | `ed940046664b2e3f92a5be086ee1b1958f332147df4464fce72bd95ebb53dbc6` |

- 三个 receipt 均固定 `canonical_application_admitted=false`。阻断原因是外部检索/复取
  发生前不存在 canonical Search/SearchPage/SourceFetch exact-operation graph，且缺少
  `CANONICAL_V1_SOURCE_SNAPSHOT_UNAVAILABLE`所要求的 staged result，同时没有官方登记/地域
  证据和有时效的 ACTIVE buyer signal。`RETROACTIVE_CANONICAL_OPERATION_MATERIALIZATION_FORBIDDEN`
  保证不会为了推进而追溯补造 SearchRun、Search receipt 或 SourceFetchAttempt。
- 写入后以 PostgreSQL `transaction_read_only=on` 在 Pilot organization/`LIVE`/
  `simulation=false` 范围重查 11 类对象：`SearchRun`、`SearchCandidateObservation`、
  `SourceFetchAttempt`、`SourceEvidenceSnapshot`、`LegalEntityIdentity`、
  `BuyerSignalObservation`、`ShadowQualificationDecision`、`QualificationEvidenceLink`、
  `ProspectJourney`、`GateResult` 和 `PersonalizedPageVersion` 均为 `0`。本次
  Provider/model/send/customer-side effect 均为 `0`，未生成专属页。
- canonical qualification bridge 和 automatic coordinator 已通过代码门。它们必须同时绑定
  expected `ShadowQualificationDecision.id` 与 `decision_hash`，并重验最新 CANARY decision、
  Study `BOUND` lineage、Campaign 与当前 runtime/epoch/generation fence。精确当前
  Mandate 的 control-plane evidence 只能支持 `REGION`、`ACCOUNT_TYPE`、`EXCLUSION`
  三个政策门；`ENTITY_IDENTITY`、`DIRECT_PROCUREMENT_CHAIN`、
  `APPLICATION_TECHNICAL_FIT` 仍必须有独立企业事实证据。任一门为
  `UNKNOWN/REVIEW` 时 automatic coordinator 必须保持 Journey/Handoff/page 写入为 `0`。
- `GROWTH_OFFICIAL_CANONICAL_SINK_READINESS_ENABLED`、
  `GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED` 和 `GROWTH_LIVE_PAGE_CONTENT_ENABLED`
  当前均为 `false`；因此调度层继续 fail closed，没有把代码 GO 误报为运行 GO。
- 独立 release 复核为 `81` 项 focused 通过；最终兼容补丁后又执行 `33` 项
  targeted 回归并全部通过。相关 `20` 个 Python 文件 Ruff、Django system check、
  `makemigrations --check --dry-run` 和迁移漂移检查均为绿色。测试使用 mock Provider，
  真实网络请求与发送均为 `0`。

下一步不是放宽六门，而是把 canonical Search 与 SourceFetch exact-operation 放在
外部 I/O 之前，用可跨进程复验的 V1 staged snapshot 落库，再补官方登记/地域、
ACTIVE buyer signal 及标准六门仍缺的企业事实。只有在确定性证据门真实得到
exact-six `ELIGIBLE` 后，才能显式开启 coordinator 和 ContentSpecialist page runtime。

### 4.16 2026-08-11 exact preparation→正式 Hypothesis application

状态：`LIVE_RESEARCH_HYPOTHESIS_APPLIED / CANONICAL_STUDY_BOUND / ZERO_SEND`。

- 新增 `live_research_hypothesis_application.py`，只消费首轮 TeamRun 内唯一、可重算的
  `LiveResearchExactSearchPreparationLedgerEntryV1`。它逐项重验 request/receipt hash、
  PortfolioStrategist 与 GrowthLead 的 accepted Artifact/Application、Mandate target、
  ProductTruth/STRICT_V2 assessment 及当前 runtime fence，再调用现有
  `select_live_research_hypothesis`；禁止直接写模型或跳过 Product truth application。
- 正式写入的 Hypothesis 为
  `4a6097cd-1ff1-44f4-8497-e0e9fb54dbc5`，content hash 为
  `sha256:10f0d7d8311e27e2eb19612a24ebc52487e882233b1478a6eb01bab0211c2b9b`；
  application receipt hash 为
  `b1a26d5b470e85dbe2df3b7d00c450b1dc3bfd00369fe6445cbe54c3bdfa691b`。
  选择只表示 Mandate 内研究方向，评分与置信度固定为零，不表示需求、采购或成交概率。
- 写后 PostgreSQL READ ONLY 复核：Hypothesis=`1`、指向该 Hypothesis 的
  ArtifactApplication=`2`、TeamRun receipt=`1`；Study、SearchRun、candidate、SourceFetch、
  SourceEvidenceSnapshot、LegalEntityIdentity、BuyerSignal、qualification decision、
  Experiment、Campaign、Journey 与 Page 均仍为 `0`。
- 新增 application 与既有 hypothesis/exact-preparation/architecture 联合门共 `33` 项通过；
  Ruff 与 `makemigrations --check --dry-run` 绿色。真实 Pilot 数据另执行一次外层事务回滚预演，
  与正式写入都没有网络、模型、Provider 或客户侧副作用。
- 2026-08-11 随后用该唯一 `SELECTED` Hypothesis 正式执行零网络 preparation：创建
  SearchProviderBinding `999ae8c2-f99c-40cf-8ba8-38d3505c8817`、零成本
  SearchProviderAdmission `4d075174-15df-4325-9dc1-8fa2055ced71`，并将
  LiveShadowStudy `c10f8456-3df3-4479-a2ab-08e737c59094` 冻结为 `BOUND`。其
  scope hash 为 `sha256:e8d8c6e7cbf7f5f6d1045578b45ff5ddc48a209e8516889f361d88c3eecde26b`，
  schedule hash 为 `sha256:ba62b56f337695652214c28ae8c35c607578f560d50fe273a8eee1d94e33e31d`，
  有效期至 `2026-08-12T06:06:08.107492Z`。该步骤只冻结事前 authority；SearchAttempt、
  Provider 调用、SourceFetch、客户侧副作用与外部写入仍全部为 `0`。

下一步必须先在外部请求前创建并 BEGIN SearchAttempt，并将 CNInfo discovery、issuer profile
和每份 PDF 拆成独立 exact-operation；不得把这次已完成的 official bridge I/O 事后迁移成
canonical receipt。页面仍需新的 controlled-private-page Mandate authority；当前 v7 明确
`page_publish=false`、预算/日限为零，不能用它创建 Campaign 或页面。

### 4.17 2026-08-11 evidence-review 受控私页与专属 ContentSpecialist

状态：`CONTROLLED_PRIVATE_PAGE_CODE_GO / LIVE_RUNTIME_NOT_EXECUTED / ZERO_SEND`。

- 新增独立于 Experiment/Campaign/Journey 的 `ControlledPrivatePageCase`、私页版本和 durable
  disable outbox。它只消费 Study-bound canonical supplement 的 immutable projection 和独立
  Mandate page authority；authority 的内部 page quota 只存在于闭合 scope，Mandate
  `total_budget/daily_delivery_limit/experiment/program` 字段仍为零。
- `RESEARCH_REVIEW` 保持严格五项 VERIFIED、仅 `APPLICATION_TECHNICAL_FIT=UNKNOWN`；新增
  `EVIDENCE_REVIEW` 只接受三项 VERIFIED 与精确三项 UNKNOWN，不把 target scope 的账户类型词汇
  升级为企业事实，也不要求或授予 `ACTIVE_BUYER_SIGNAL`。
- 新的 Case-bound ContentSpecialist 使用独立 PINNED Temporal Workflow，一次模型请求、零 tools；
  模型只能选择 Claim ordinal、强调角度、`DRAWING_REVIEW` 意图和 UNKNOWN 披露。服务端从唯一 pinned
  ProductSnapshot 和 evidence refs 水合计划，持久化 accepted `AgentArtifact/Application`；页面
  materializer 在任何 Catalog I/O 前强制重验该 durable plan。
- Catalog S2S contract `2.0` 使用 `CONTROLLED_PRIVATE_PAGE_CASE` subject，公开配置只暴露
  `CONTROLLED_PRIVATE_PAGE_CASE_V1`、`admission_class`、规范化 `unknown_gate_codes` 与固定 review
  意图；内部 ref/hash 只留在 signed material。Showroom 固定无可交互 CTA、
  `noindex/nofollow`、无 JSON-LD。Catalog signed material 与 SharePage 的
  `tracking_level` 均为 `OFF`；事件 API 在创建 BuyerSession 前识别该签名契约并返回
  `accepted=0`，Showroom 也不创建匿名标识、不记录 `page_view`、不 flush 历史事件队列。
- Case-bound ContentSpecialist 的 TeamRun/WorkItem/Artifact 现在绑定 secret-free exact model
  manifest：精确固结 provider、model、endpoint/transport hash、prompt hash、policy、无工具设置
  与单请求参数。Worker 启动、build ID、input load 与 Artifact apply 都重验该 manifest；
  provider/model 漂移必须失败关闭，不允许不同真实模型写出相同的泛化 `model_snapshot`。
- pause/stop/revoke 先把本地 preview 资格改为 `BLOCKED` 并写 durable disable outbox，再异步调用
  幂等 Catalog disable；不创建 Channel、Message、DeliveryAttempt、CampaignAuthorization 或
  LiveAdmission。定向验证覆盖 FunctionModel Agent、Temporal execution/replay、PostgreSQL
  Artifact/Application、Catalog create→validate、pause/disable、mode/RLS/migration drift，均为绿色。
- 正式运行必须新建 v8 Mandate，并由 v8 initial TeamRun 重新生成/应用 v8 `SELECTED` Hypothesis，
  再建新的 `BOUND` Study；不能沿用 v7 Hypothesis。Mandate 与新 Hypothesis 的 scope 词汇保持精确
  `液压设备 OEM`，EVIDENCE_REVIEW 企业事实仍为 `account_type=UNKNOWN`。当前未执行真实 DB、Temporal、
  Catalog HTTP 或 Provider 操作，因此尚未声称真实专属页已经生成。

新增安全门的独立回归证据：Catalog page/event `28/28`，Showroom 受控页联合
`10/10`，其中真实 share-token 路径也验证 BuyerSession/TrackingEvent/Notification 均为 `0`；
exact model manifest + Agent + Temporal execution/cancellation/Replay + Worker 联合 `22/22`；取消或
materialize 终态会覆盖迟到的 run completion，已建预览会先 `BLOCKED` 再进入 durable
disable outbox。此前 SQLite 未暴露的 nullable outer-join `FOR UPDATE` 已在生产服务中改为只锁主 ledger
row；测试图也改为在 Study 创建前冻结 page authority、零发送/零成本预算与
`NO_OUTBOUND_CHANNEL`，不再事后 UPDATE immutable Mandate/Study。owner/reviewer 独立 PostgreSQL
的 PageCase→Content plan→Catalog controlled publish/validate→disable 均为 `2/2`。Ruff、format、
pycompile 均绿。
这些仍是回归与结构证据，不是真实 Catalog 页面或真实互动证据。

### 4.18 2026-08-11 strict-two-round related-target exact operation

状态：`RELATED_TARGET_DISCOVERY_0033_CODE_GO /
CLOCK_AUTHORITY_0035_CODE_GO / TARGET_IDENTITY_CLOSURE_0036_CODE_GO /
IDENTIFIER_DISCOVERY_0037_CODE_GO /
QUALIFICATION_0034_CODE_GO /
END_TO_END_RUNTIME_NO_GO / ZERO_SEND`。

- `market_research.0033_related_target_discovery_v1` 只为本 Pilot 的 versioned exact-v2 lane 冻结
  严格两轮：source round 1、唯一 observation-bound target round 2。它不改写旧 V1/通用
  合法多轮 Study，也不把目标企业名偷渡到普通 application terms。
- 运行顺序为 committed source snapshot/span/related observation→事前 reserve+BEGIN target
  discovery→独立 CNInfo Search/Profile→signed receipt commit/replay。稳定 loader 必须同时提供
  organization、discovery attempt 和 target candidate；命令必须在 `--check-only` 与
  `--execute-approved-read-only` 中二选一，caller 不能提供公司正文、URL、USCC 或 latest selector。
- Python 与 PostgreSQL 都重建 planned=2/source=1/target=2/schedule=2/followup=1、persisted
  exact study plan provenance、provider authority、receipt/result hash、immutable/delete guard 和 Worker
  零直表权限。响应丢失/失败会落终态，durable provider-call total 同时计入 target
  Search 和 issuer-profile 调用，重放不重发。
- `market_research.0035_page_receipt_monotonic_clock_authority` 以 additive migration 重建
  page-receipt trigger；Provider receipt、locator、Search admission 与应用边界现在都使用同一
  PostgreSQL monotonic clock。它没有修改 0033，也没有关闭 append-only/receipt trigger。独立 reviewer
  专用 PostgreSQL 库从 0032 fresh-forward 后，原 related-target + full market ledger 连续复验为
  `32/32`，clock floor/future-boundary/locator 三项为 `3/3`，真实 mode-health 通过；此前随机
  `SOURCE_LOCATOR_FETCH_ATTEMPT_MISMATCH`、SearchPageReceipt future-boundary 和新 admission
  被误判为未来时间的根因已闭合。
- 0033 迁移 SHA-256 为
  `e04e37a62cdb5f1de93ab787e4529d122556281a433d9deabb7075daf6cbbcdf`。独立 PostgreSQL
  owner/reviewer 库上 related-target + full market ledger 均为 `32/32`，health +
  target-query/official lookup 为 `24/24`；Ruff、py_compile 和 Django check 通过。
- 新增 0032 身份 sink 的 receipt-only 正式编排和 management command。调用方只提供
  `organization_id + registry_attempt_id`；服务端经 committed registry/profile loaders 自行重建全部
  expected refs/hash，再原子创建或重放 registry snapshot、LegalEntity 与 two-source identity bundle。
  命令不接受公司名、USCC、URL 或证据正文，`--check-only` 为零写入，apply 为零网络/零 Provider/
  零客户侧副作用。独立 PostgreSQL 与原 identity 应用联合为 `8/8`，release reviewer 已完成代码与
  运行审查。
- `market_research.0036_related_target_candidate_identity_closure` 只允许 committed
  `RELATED_TARGET_DISCOVERY` 的 round-2 Candidate 在对应 SearchRun 完成后进行一次
  `resolved_identity=NULL→exact registry identity` 更新。触发器会重新构造 discovery/profile/
  registry request、result、snapshot 与 entity hash；同组织内借用另一 Candidate 的合法主体、修改
  source 字段或第二次改写 identity 均拒绝。owner 独立 PostgreSQL 的新正负门为 `2/2`，与 identity
  application/orchestration/related-target 的组合门为 `16/16`；六个 Worker 对表和 identity 字段均无
  直接写权限。迁移 SHA-256 为
  `40722861bfb11b7f67da6915c315e50d257f2f0223894293c090ec7793ae159b`。release reviewer
  在全新、预先硬化的 PostgreSQL 库按 `0033→0034→0035→0036` fresh-forward 后，identity
  application/receipt orchestration/related-target 组合为 `16/16`；同组织借用主体、source mutation、
  二次 rewrite 均拒绝，`showra_growth_live` mode-health 通过。
- `market_research.0037_jiangsu_registry_identifier_discovery_v1` 把 observation-bound target
  的完整法定名称只读查询冻结为独立事前 claim/receipt。生产命令只接收 organization、related-target
  attempt 与 target Candidate 引用；name-only provider 请求不接受 USCC，后续江苏登记 exact-pair 只接收
  committed identifier receipt，调用方不能再提供企业名、USCC、URL 或正文。历史 receipt-null 的
  `SUCCEEDED` 行只可兼容读取/重放，任何非终态行均禁止继续 I/O；PostgreSQL 同时重建 lifecycle、result/
  receipt lineage、immutability/delete、FORCE RLS 和六 Worker 零权限。迁移 SHA-256 为
  `09c41fafe4b4753b36a992f8ab559bdc0731220796424f4bd634512338a44c97`。owner/reviewer
  分别在全新硬化库得到 identifier exact + Provider `12/12`；非 BYPASS 角色的 unset/wrong/right
  组织可见性、legacy 非终态零网络拒绝与真实 LIVE mode-health 均通过。
- `market_research.0034_qualification_related_entity_evidence_link_v1` 已冻结 mandatory
  RelatedTargetDiscovery FK 与 result/authority/lineage hash 重建、FORCE RLS、不可改删及六 Worker 零
  直表权限。迁移 SHA-256 为
  `f0d42ae03c47a6f586101392942f15a435fccaa1bfbe4c72d584caa74118bd92`。在最终 0037
  之后新建并预先硬化的 PostgreSQL 库、controlled-page scope 且所有 trigger 始终开启时，完整图
  `source V2 PDF→RelatedObservation→target discovery→name-only identifier→receipt-only registry→
  identity→1 request/0 tool SourceVerifier→6 PASS/2 UNKNOWN decision→3 related links→V2 supplement→
  EVIDENCE_REVIEW PageCase→Content Artifact/Application→fake Catalog READY→DISABLED` 为 `2/2`；另一个
  committed discovery、错主体、缺 FK、hash tamper、UPDATE/DELETE 与 unset/wrong/right tenant RLS
  都实际拒绝。SourceVerifier `27/27`、supplement/decision/commands `27 passed + 1 PG skip`、page/content
  `14/14`、market ledger `26/26`、health exact contract `5/5`，Ruff 与 migration drift 通过。该结果
  仅使用 MockTransport、FunctionModel 和 fake Catalog，不是运行时页面证据。release reviewer 又以
  frozen hash 独立复跑整文件 `2/2`、mode-role health contract `13/13` 与 Ruff/drift，确认无任何
  trigger disable；0034 可判限定范围 `CODE_GO`。

该里程碑仍不等于可以生成真实页面。identifier→registry→identity 与后续资格/私页图已经闭合；仍缺的
自主生产入口只剩无人工 URL/正文/offset 的 receipt-only SourceFetch 与服务端确定性
related-observation selector/application。
本次未调用真实网络、模型、Catalog 或发送 Provider，客户侧副作用为 `0`。

### 4.19 2026-08-11 v8 exact-preparation-only 与显式 START 投递门

状态：`EXACT_PREPARATION_ONLY_CODE_GO / EXPLICIT_START_DISPATCH_CODE_GO /
REAL_V8_START_NOT_DISPATCHED / ZERO_SEND`。

- v8 Agent-led Supervisor 新增 typed `EXACT_PREPARATION_ONLY` execution lane。只有当前
  `LIVE / simulation=false`、closed controlled-private-page authority，且传统预算、渠道、自动
  Experiment/Program 权限与额度全部为零时才能进入。前五个 approved Agent 各执行一次真实模型请求；
  exact preparation 持久化为 `PREPARED` 后直接将 TeamRun 确定性结束为
  `COMPLETED / NOOP`，其余四个岗位 `SKIPPED`。该 lane 不创建 SearchRun、SourceFetchAttempt，
  不调用 official Search/batch bridge、发送 Provider 或客户侧接口。
- completion receipt 丢失只重放 completion commit，不重跑五个模型或 Search；永久 completion failure
  与取消 cause-chain 都会将九个 WorkItem 终态化，并通过 Temporal history Replay。fresh PostgreSQL
  权限/业务门为 `7/7`，focused execution/replay 为 `5/5`，Django port 为
  `28 passed + 1 skipped`，production Worker 为 `14/14`。冻结 CODESET 为
  `afefb24dfb83391512df16a2da6e7f32da9c063df3f5ea1b51a2910caf6636b1`，TESTSET 为
  `829ba2909bf658ffc85c820f42b97724f55ecca7e4a47146f4a2fffd4973f02d`；release reviewer 已独立
  复跑 PostgreSQL `7/7`、focused `5/5` 与 Ruff 并给出限定范围 `CODE_GO`。
- 新增 START exact-ref 运维入口
  `dispatch_live_research_start --organization-id --command-id
  (--check-only|--execute-approved-start)`。调用方不能提供 outbox、workflow、payload 或 authority。
  check-only 只读重建 V2 request/payload/idempotency、Supervisor/current official authorities、当前
  Mandate/team/active binding/roster、desired state、revision 和 outbox fence；execute 在同一锁事务
  按 `outbox→binding→command` 完整重验并 claim，事务提交后才访问 Temporal。STOP/PAUSE/revoke 先取得
  binding 并提交时必定拒绝；START 先 claim 时才可先线性化，随后控制命令仍按 revision 生效。
- 该入口不再把通用 dispatcher 的多义 `noop` 当成功；只接受非空 Temporal workflow run id，失败落
  `FAILED` ledger，成功后必须重读为 exact `DELIVERED`。已送达重放为零 Temporal 调用。focused
  `5/5`、完整 team control `20/20`、双连接真实 PostgreSQL 锁序 `1/1`、Ruff 与 diff-check 均绿；
  实现 SHA-256 为
  `8e3954b2f270cbbc5ccd06fce209c1866d97f67233dd35206ad9f6a32b5f53a9`，management command 为
  `e76ff32384814106a02edd23e4e85c8c146f962dc74ebcf4db0d4904ccf4680b`。release reviewer 独立复审为
  `CODE_GO`。
- 对真实 organization `c9a45e22-2ab0-4e34-9e14-687a225c5132`、v8 START command
  `85608bf8-10e5-46e9-9230-905e769ce921` 已执行严格 `--check-only`：精确 outbox
  `263f8e9a-c2ce-4ff0-80e7-474027d79b0c` 仍为 `PENDING / attempt=0`，状态为 `READY`，初始
  TeamRun ref 保持 `team-run:63478f6c-6675-4c39-9f98-a1b2a72fbe00`。本次没有投递 Temporal、没有
  模型/Provider/Catalog 调用，也没有业务写入；真实数据库仍只迁到 market-research `0032`。
- 受控私页 Content 也新增 exact-ref 双门入口
  `dispatch_controlled_private_page_content --organization-id <uuid> --case-id <uuid>
  (--check-only|--execute-approved-content)`。调用方不能提供 WorkItem、Artifact、页面 payload 或
  workflow id；服务端重建 Case/authority/lineage、唯一 Content TeamRun/WorkItem、Artifact/Application
  与 Preview。`check-only` 零写，完整终态重放零 Temporal；Workflow 已完成但 first-run receipt 丢失时
  只允许同 workflow id 对账补记，孤儿/不一致 partial 失败关闭；task 与 dispatcher 都在连接 Temporal
  前重新执行完整 exact validator，避免 preflight 后漂移。冻结实现五个 SHA-256 为
  `e3058e3a51ea796bbf3e4fe0085bf3d046e89e7f82d0fa3436353e9f90c2139e`、
  `e5979e3c93136a91fe693f4bd2608b4017b6482bf0e12ac16e9b9f92305ff69e`、
  `c2534b8397a65ffa1170a35c92658fea45e3eeecbee7e6fc9b185c1891ce7d90`、
  `d28ecbf0f5bcd205613fcfa3ff4560cb82527a46a4f4f556432676373fdbb450`、
  `e4f7af43ac17653625a95bce3a7ea878435b1f5b28b3e2b11acd261e574e5818`；owner 邻接门
  `19/19`、独立 reviewer `7/7`、Ruff 与 py_compile 均绿，限定范围结论为 `CODE_GO`。该入口不授予
  send、interaction 或 customer effect，且尚未在真实 PageCase 上执行。

真实 START 必须继续等待短名 `0038` exact-operation、非 BYPASS PostgreSQL/RLS/终态门冻结，再一次性
迁入 `0033..0038`、安全 provision 新 SourceFetch secrets 并重启加载当前 codeset 的 Worker。不能让旧
Worker 在模型已出现而迁移尚未落库时启动 v8 TeamRun。

### 4.20 2026-08-11 canonical SourceFetch 与短企业名官方闭合

状态：`CANONICAL_SOURCE_FETCH_V2_CODE_GO / SHORT_NAME_EXACT_OPERATION_CODE_GO /
BOUNDED_PUBLIC_READ_AUTHORIZED / ZERO_SEND`。

- canonical CNInfo SourceFetch 的正式入口只接收 organization、SearchRun、Candidate 三个 ref；调用方
  不能提供 URL、正文、span、offset、企业名或语义结论。每个外部读取阶段都在自己的事务中先设置租户
  scope，再完成 durable reserve、`BEGIN`、一次 locator redemption、Provider GET 和 signed receipt
  commit；没有用一个外层事务包住网络并回滚事前 claim。fresh commit 的上限为 1 个 GET，普通或已过期
  authority 的 committed replay 为 0 GET。
- `market_research.0038_related_entity_short_name_validation_v1` 把 PDF 中的原样短企业名先冻结为无事实
  proposal，再事前 claim 一个 target Search/Profile 验证。只有官方 profile 的
  `security_short_name` 精确匹配时，才在一个 deferred-terminal 事务中同时提交
  RelatedEntityObservation、RelatedTargetDiscovery 与 validation `SUCCEEDED`；profile mismatch、
  partial triad、response loss、RUNNING target、时间或 I/O 审计漂移均失败关闭。fresh 短名闭合最多
  1 次 Search + 1 次 Profile GET，replay 为 0。
- 迁移 SHA-256 为
  `e6601ce1b7cd625182d911fb7e2b8c2e24f46c4f20685562fbfdba947453ef5d`；short orchestration 为
  `4c898bbbd269bf2045e430a6faece2f1d22a9e7833fcb64cb8e5bae6ae1ff305`，SourceFetch orchestration 为
  `18de5c423116c10cb25198e723e87c01373027b17905e055610b2280f798713e`，FULL-name observation
  orchestration 为 `1f623eff3b2695961a0df304d0f54af981ce944d9488614426530a49e28518b7`。
- owner 在 final fresh 库得到 SourceFetch lower/orchestration `11/11`、short validation `12/12`、
  `0037→0038` legacy 全事务回滚 `1/1`、FULL observation `28/28`、mode contract `13/13` 与 LIVE
  health PASS。release reviewer 又在独立新建并硬化的数据库首次迁移相同 frozen hash，得到主组合
  `24/24`、observation `31/31`、mode `13/13`、FORCE RLS/七个 trigger/五个 function/六 Worker 零权限
  与真实 LIVE health PASS，限定范围结论为 `CODE_GO`。

上述冻结门证据使用 MockTransport/测试数据库；2026-08-12 已在当前用户明确授权下额外执行一次真实
CNInfo 官方公开只读 exact-operation，并保留 durable SearchAttempt/Page receipt。授权只覆盖当前
Mandate/Study 与精确 source policy 下的官方公开 GET；不覆盖任意通用网络、登录/验证码绕过、个人信息、
Canary、第三方写入或发送。canonical SourceFetch 和江苏登记读取只有在各自 check-only 仍为 READY 时才可
逐项执行，外发与客户侧副作用继续为 0。

## 5. 已冻结产品与架构决策

1. “产品”指 Showra Growth 营销产品，不是某一个图册商品。
2. 每家供应商组织拥有一个逻辑上持续、事件驱动的 CompanyGrowthTeam；持续运行由持久状态、Timer 和
   有界 TeamRun 表达，不使用无限模型循环。
3. 用户只确认供应商自身事实、GrowthMandate 边界、范围外扩和每次真实 Campaign 的一次授权；不手选
   产品、企业，不提供 URL 或目标企业正向证据，不逐企业批准普通账户。
4. 目标九角色固定为 GrowthLead、PortfolioStrategist、MarketResearcher、AccountResearcher、
   SourceVerifier、ContentSpecialist、ExperimentManager、EngagementAgent、RiskReviewer。
5. AccountResearcher 只能产生 UNVERIFIED 候选；SourceVerifier 必须独立重新搜索和 SourceFetch，不能
   复述前一个 Agent 的 snippet 自证。
6. SourceVerifier 的输出仍只是结构化 proposal。法定主体、直接客户、渠道资格、预算、频率、抑制和
   最终副作用许可由确定性服务计算。
7. 用户或 CRM 导入的数据只能作为 `USER_ASSERTED_SEED`、去重或抑制输入，不能直接升级 VERIFIED 或
   创建可发送 Journey。
8. DRY_RUN、SANDBOX、LIVE 正交且创建后不可修改；DRY_RUN 转正为 GrowthProgram 不等于升级 LIVE。
9. PostgreSQL 保存业务事实、许可、审计和幂等真相；Temporal 保存执行历史；Celery 只做可重建短任务。
10. 系统不硬编码产品、企业、Provider 或实验数量上限；实际批次和并发由 Mandate、预算、Provider 容量
    和风险门动态约束。

## 6. 当前未完成项与硬阻断

2026-08-10 ownership 审计后，P0/P1 保持完成；P2 的“官方披露多轮发现→PDF 复取→有条件
SourceVerifier proposal”已由 2026-08-11 正式三轮 TeamRun 周期验收，但主体/地域/活跃信号与
确定性 qualification 仍未完成。P3～P6 的
页面、渠道、发送临界事务、事件和 Web 组件虽有历史运行记录，真实 Pilot 仍受 qualification、真实
Provider 数据许可和甲方 Campaign 授权阻断，不能因为下游组件存在就宣称完整 Pilot 已完成。

### P0：可提交、可回退的代码基线

状态：`已完成`。

- Growth 实现、验收文档、脚本和契约已按可审查边界提交；Ruff、迁移漂移、后端测试、Web 门禁与
  关键 Replay 均为绿色。

### P1：真实产品组合与经营授权

状态：`已完成`（P0 基线后）。

- 真实 Catalog 组合经版本化契约同步；黄金产品 LIVE readiness 物化；Mandate 授权与正式 START
  已送达 Temporal 并幂等。

### P2：Agent 自主企业发现与独立验证

状态：`自动三轮官方资料发现已验收 / QUALIFICATION_NOT_READY`。

- 已完成 ProductTruth、六个研究 proposal Agent、Risk-gated official 有界检索、签名 CNInfo receipt、
  有界官方 PDF 复取、receipt-bound EvidenceIndex、独立 SourceVerifier V3 child、Experiment proposal 与
  九岗位终态；正式 TeamRun 和只读验收均通过。
- 已扩展为每轮最多 `10 documents / 5 issuers / 5 fetches`、整周期最多 3 轮的 V2 batch；
  正式周期实际完成 3 个不重叠时间窗，总计 `30 documents / 11 issuer-candidate verification attempts /
  11 PDF fetches / 1 SourceVerifier model request`，决策为 `ITERATE / ITERATE / STOP`。
- 自动调度、全局 issuer-key 去重、轮次上限、零 plan 不调模型和禁止业务写入已通过
  PostgreSQL + Temporal 只读周期验收，`accepted=true`。
- 未完成通用 QueryPlan→Study/SearchRun/Provider exact-operation Network Worker、canonical 通用
  SourceFetch/evidence sink、官方主体/地域登记、ACTIVE buyer signal、确定性 qualification 和多 Provider
  fallback。当前 official bridge 的三轮时间窗扩展不能替代这些通用能力，也不能创建 Journey。
- 完整修复范围、迁移策略、测试矩阵和 DoD 见 `docs/growth/agent-led-live-research-plan.md`。

### P3：真实页面与企业渠道达到 DELIVERY_READY

状态：`Journey + Controlled PageCase 双私页链 CODE_GO / LIVE RUNTIME_NO_GO / 企业渠道未准入`。

- 标准六门全 PASS 的已有 `ELIGIBLE` LIVE Journey 已有自动触发的专用 ContentSpecialist
  Temporal/Worker/page-only 路径；页面仍保持私有、可过期、可停用，页面成功后发送准备度仍为
  `NOT_READY`。
- 独立 `EVIDENCE_REVIEW` PageCase 可以在精确三项 VERIFIED、三项 UNKNOWN 时生成无交互的内部
  研究预览；它不创建或伪装 Journey，也不授予买家标签、渠道或发送资格。正式运行仍需新的 v8
  Mandate→v8 Hypothesis→BOUND Study lineage 和 exact-ref supplement handoff。
- 当前三轮候选仍无 qualification/Journey，本次未调用真实 Catalog HTTP；bridge/coordinator
  已通过代码门，但缺事前 canonical exact-operation、主体/地域、ACTIVE buyer signal 与账户级
  补充事实，因此真实 page 仍为 `0`。自动创建、失败对账与 disable 调度的代码已完成，feature
  默认关闭。
- 历史 `DELIVERY_READY` 服务组件仍可复用，但本切片不创建渠道、消息、policy 或发送账本；
  浏览器不能提交消息正文、policy 或证据替代系统准备链。

### P4：Campaign 一次授权与真实 Canary

状态：`组件已完成 / 真实 Canary HARD-BLOCK`。

- Campaign 活动级授权对象、API 与 UI 已实现；DeliveryAttempt PREPARED→SUBMITTED 临界事务重验全部
  授权与停止条件。首次真实第三方发送仍必须由甲方在产品内完成本次 Campaign 授权；真实服务商、
  发信域名、Webhook 配置前不得发送。

### P5：真实事件、一次跟进与 Handoff

状态：`组件已完成 / LIVE 事件链未验收`。

- 事件验签幂等、一次跟进、AutomationStopLatch 与 Handoff 接管闭环；真实 Pilot Provider 的 Webhook
  与事件 emitter 在接入时按同一 conformance 门禁执行。

### P6：甲方 Web 与试点验收

状态：`Web 专属页只读预览已完成 / 甲方真实 Pilot 未验收`。

- 看板（来源/选择理由/漏斗/预算/Provider 健康度）、双来源链、Campaign 授权 UI、停止开关与五分钟
  试用说明齐备；Journey 详情可查看私有页状态并在所有可变门有效时打开受控预览；
  甲方页面严格排除 DRY_RUN/SANDBOX 对象。当前无 LIVE Journey/page 供端到端验收。

## 7. 开发计划与预估

以下均为有效开发小时，不包含域名 DNS、邮件服务商审核、外部数据许可、甲方事实确认等等待时间。
多工作线可以并行，但同一安全临界路径不能用并行写入规避验收。

| 阶段 | 当前状态 | 剩余主要输出 |
| --- | --- | --- |
| R0 事实基线 | `完成` | 旧入口/旧 evidence 边界与失败样例已冻结 |
| R1 契约与生产 port | `大部分完成` | 只在 exact Search/SourceFetch 需要持久 admission 时补最小迁移与 DB fence |
| R2 Agent-led Hypothesis | `正式 LIVE model run 已验收` | 扩充多产品/多 hypothesis 真实样本，不改变本次已通过链路 |
| R3 AccountResearcher Search | `official 自动三轮已验收；通用执行未接` | 通用 exact-operation Ledger/Network worker、多 Provider fallback |
| R4 SourceVerifier | `receipt-bound proposal 已验收；资格未完成` | 主体/地域登记、canonical SourceFetch/evidence persistence、ACTIVE buyer signal 与确定性 qualification |
| R5 Round Decision | `official max3 自动调度已验收` | 后续与 canonical run/attempt/candidate/verifier/cost 聚合，不扩大 Mandate |
| R6 Cutover/Web/验收 | `商品研究 Agent/私有页 CODE_GO；Pilot RUNTIME_NO_GO` | canonical 主体/地域/采购信号与账户级补充事实验收、专用 Worker cutover 与真实 Catalog HTTP/disable 验收；之后再进入渠道和 Campaign Canary |

此前 `28～44h` 是正式 E2E 跑通前的估算，现已被 §4.11 的运行证据取代。剩余主体/地域验证、canonical
evidence、通用多 Provider 研究和下游 Canary 尚未重新估算；在契约与 Provider 数据许可冻结前不填写虚假精度。
详细测试矩阵和完成定义以 `docs/growth/agent-led-live-research-plan.md` 为准。

### 7.1 可并行工作线

| 工作线 | 内容 | 依赖 |
| --- | --- | --- |
| A：Contract/Schema | Artifact V2、lineage、migration、RLS/trigger、Replay compatibility | R0 后开始 |
| B：Agent Runtime | hypothesis apply、QueryPlan、Search Tool、Provider V2 | A 的契约冻结 |
| C：Verification | SourceVerifier、SourceFetch、evidence sink、entity/gate service | A 的契约；Adapter 可与 B 部分并行 |
| D：Decision/Web | 真实 round finalizer、策略 apply、只读 lineage UI、恢复验收 | B/C 的 read contract 稳定 |

### 7.2 下一批（从 evidence proposal 推进到 verified account）

控制面、ProductTruth、六个研究 proposal Agent、official bridge 与 SourceVerifier proposal 已由真实
只读、`simulation=false`、客户侧副作用为 0 的 lineage 验收。下一步顺序如下：

1. 为 official candidate 增加独立主体与地域验证，补 ACTIVE buyer signal/新供应商开放性来源；无法验证
   时保持 `UNVERIFIED/UNKNOWN`，不得把当前 evidence proposal 直接升级为 qualification。
2. 把 TeamRun official evidence 收敛到 canonical、可跨进程复验的 SourceFetch/evidence persistence；
   同时完成通用 exact-operation Network Worker 与 locator 路径，不能把窄 bridge 冒充通用能力。
3. 保留已验收的 official max3 Supervisor/Temporal 自动调度，把轮次指标收敛到真实
   canonical 账本，再增加受权的多 Provider fallback 与质量验收；没有合格买家时继续允许
   `INCONCLUSIVE/STOP`，不得放宽 Gate。
4. 对仅用于内部研究的候选，可在新 v8 lineage 下以 exact-ref `EVIDENCE_REVIEW` supplement 创建
   零交互 PageCase，再开启专用 ContentSpecialist Worker/feature，以真实 Catalog HTTP 验收自动
   创建、对账、受控预览和 pause/revoke/stop/expiry disable。标准 Journey 路径仍必须等资格事实
   齐备并由 bridge/coordinator 得到精确六门 `ELIGIBLE`，不得用 PageCase 替代。
5. 页面运行闭环通过后，才配置真实企业渠道、发信身份和 Webhook；未就绪继续 fail closed。
6. 甲方在产品内完成具体 Campaign 活动级授权后，才可运行小批次低频真实 Canary。
7. 全程保留来源、版本、时间、hash 和 receipt；甲方页面只显示 LIVE 数据。

## 8. Pilot 完成定义

甲方可试用 Demo 只有同时满足以下条件才算完成：

1. 甲方不手选产品、不提供目标企业、URL 或证据、不逐企业审批普通账户。
2. AI 从真实 Catalog 组合中选择准备度合格的产品并解释产品—市场假设。
3. AccountResearcher 自主发现 5～10 家企业，SourceVerifier 独立复取来源，确定性硬门槛决定准入。
4. 每个发送候选都能追溯到 ProductSnapshot、批准 Claim、企业主体证据、渠道来源、页面版本和策略决策。
5. verifier-PASS Journey 自动生成真实、可访问、可停用的 Showra 页面并达到 DELIVERY_READY。
6. 甲方只对 Campaign 完成一次活动级外发授权；重试不会重复发送。
7. 至少完成一次真实低频发送并取得 Provider receipt。
8. 至少接收一次真实页面或渠道事件，并执行一次自动后续决策。
9. 回复、询价或索样停止自动流程并创建 Handoff；退订/投诉立即永久抑制。
10. Web 仅显示 LIVE 数据，DRY_RUN/SANDBOX 计数为 0；所有已知限制对甲方可见。

北极星指标仍是“每人工小时产生的有效客户互动数”，但在尚未产生真实 LIVE 互动前不得填写模拟值或
以页面访问率替代。

## 9. 风险、外部依赖与不承诺项

| 风险/依赖 | 当前处理 |
| --- | --- |
| 工作树未提交且范围很大 | 已解除（2026-08-14）：此前 54 个 tracked 修改与 88 个 untracked 路径已按可审查边界全部提交并推送到 `origin/main`，当前工作树干净 |
| API health 元数据仍显示 `phase: slice-2` | 视为已知监控缺陷；在 Pilot 验收前改成稳定版本/能力字段 |
| 发现 Agent 自证 | 拆成 AccountResearcher 与 SourceVerifier；最终资格由确定性服务授予 |
| 搜索摘要被当事实 | 只进入 UNVERIFIED；必须有独立复取 receipt |
| 50 产品图册状态被误当推广准备度 | 只允许已确认 Claim/约束/产能/CTA 的产品进入 READY |
| 外部 Provider/DNS/发信域名未配置 | 不计入工程工时；未就绪保持 fail closed |
| 真实发送投诉或重复触达 | Campaign 授权、企业频率、抑制、单首选渠道、幂等 DeliveryAttempt |
| DRY_RUN 指标污染 LIVE | mode/scenario 隔离；甲方页面只读取 LIVE lineage |
| 数量扩展导致资源争抢 | 有界批次、组织并发 cap、公平队列、预算和 Provider 容量背压 |

首个 Pilot 不承诺自动报价、复杂技术适配、自动双向销售对话、大规模群发、多国家自动扩预算、生产
HA/灾备或长期自学习评分。产品架构应允许后续扩展，但这些能力不能抢占自主发现到真实互动的垂直主线。

## 10. 复现与续接入口

常用命令：

```bash
make growth-dev
make growth-smoke
make growth-check
make growth-live-research-worker
make growth-live-research-worker-health
make growth-agent-worker-recovery-check
make growth-slice5a-fresh-acceptance
GROWTH_SLICE5B_RUN_ID=<new-run-id> make growth-slice5b-multitenant-acceptance
```

本次正式 TeamRun 的只读复核（必须使用可读取审计表的 control-plane URL；命令会在 PostgreSQL 事务中
设置 `READ ONLY`，且只查询 Temporal visibility/snapshot）：

```bash
GROWTH_DATABASE_URL=<control-plane-url> \
uv run --project services/growth_api \
python services/growth_api/manage.py audit_live_research_team_run \
  --organization-id c9a45e22-2ab0-4e34-9e14-687a225c5132 \
  --runtime-binding-id 95be6e5e-571c-40ec-a4c5-754b157fc00b \
  --team-run-id 8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e
```

2026-08-10 的已记录输出为 `accepted=true / failures=[]`；复现该查询不得 dispatch、WAKE 或重新运行
Provider/模型。

关键文档：

- 产品与工程规格：`docs/growth/PROJECT_SPEC.md`
- 甲方 Pilot 详细计划：`docs/growth/demo-delivery-plan.md`
- Agent-led LIVE 研究修复计划：`docs/growth/agent-led-live-research-plan.md`
- LIVE 自主候选契约：`docs/growth/live-account-discovery-v1.md`
- LIVE Shadow 基础边界：`docs/growth/slice-7-live-shadow-foundation.md`
- Catalog 推广事实状态：`docs/catalog-promotion-profile.md`
- ADR：`docs/growth/adr/0002`～`0005`
- 历史验收：`docs/growth/phase-0-acceptance.md`、`slice-2`～`slice-5b-acceptance.md`

## 11. 更新规则

后续每次工作结束至少更新：

1. 本文件顶部时间与当前结论；
2. Git HEAD/工作树是否已形成提交；
3. Catalog/Growth 数据快照中与结论相关的变化；
4. 已通过命令、运行环境和证据边界；
5. P0～P6 状态、R0～R6 下一批任务和剩余工时；
6. 是否发生任何 LIVE 外部副作用；若发生，记录 Campaign 授权、Provider receipt 和审计引用。

不允许只在对话中宣称完成而不更新台账，也不允许用 DRY_RUN、SANDBOX、fixture、TestModel 或固定企业
页面实测冒充 LIVE 业务结果。
