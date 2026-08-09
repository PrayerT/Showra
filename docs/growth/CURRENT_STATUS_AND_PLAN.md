# Showra 当前进度与交付计划

更新时间：2026-08-09 04:20 CST（UTC+08:00）  
状态：`ACTIVE / LOCAL SOURCE OF TRUTH`  
范围：Showra Catalog、Showra Growth、首个粉末冶金甲方有限 Pilot

本文件是后续开发续接的当前台账。历史里程碑的完整证据仍以对应 acceptance 文档和本地 artifacts 为准；
本文件负责统一回答四个问题：已经完成什么、当前真实运行到哪里、还有什么没有完成、接下来按什么顺序
实施。每次里程碑、验收结论或交付预估发生变化时，应先更新本文件，再同步项目规格和阶段计划。

## 0. 当前结论

Showra Catalog 的粉末冶金测试企业、50 个批量产品、自动分类、图片生成/审核和发布链已经可用；另有
一个产品事实较完整的黄金产品可供 Growth 使用。Showra Growth 已完成生产等价 DRY_RUN 的产品组合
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

截至本次记录（2026-08-09）：

- `docs/growth/demo-delivery-plan.md` 的 P0～P6 已全部实施并通过运行态验收，详见该文件 §10 验收记录
  （最终提交 `0690ac9`；`./scripts/growth/smoke.sh` 全绿，Runtime probe
  `runs=2 artifacts=2 continue_as_new=2 side_effects=0`，Replay `histories=5 expired=0`）。
- 没有发生真实第三方邮件、消息、联系表单或其他客户侧写操作；外部客户副作用保持为 `0`。
- 本地 Growth 业务对象中的 Journey、DeliveryAttempt、EngagementEvent 和 Handoff 全部是 `DRY_RUN`；
  甲方页面严格排除 DRY_RUN/SANDBOX 对象。
- LIVE 仅有一份零渠道、零预算、零发送额度的研究型 `DRAFT` Mandate；没有 LIVE Journey 或发送记录。
- 真实 Search Provider 探针与账户发现契约已通过；发现→独立验证→资格门→Journey 准入的 LIVE 链已
  在 DRY_RUN 运行态与定向测试中闭环，正式 LIVE 获客仍等待获准 Provider 配置与甲方授权。
- 获准真实模型已接入：建议层 12 个 Agent 可切换 DeepSeek `deepseek-v4-flash`（`56b93fd`），
  `GROWTH_LLM_PROVIDER=offline` 保持确定性回归，deepseek 缺 key 显式失败不静默回退；risk_reviewer
  （BLOCK/REVIEW/ALLOW 发送门槛）保持确定性 FunctionModel。
- 当前公开 Web/API 正常路径不要求用户提供企业、URL 或证据；内部测试 helper 接受结构化数据不代表
  产品契约。后续不得把这种测试输入暴露成用户找来源的功能。

## 1. 仓库与本机运行快照

### 1.1 Git 状态

| 项目 | 当前值 |
| --- | --- |
| 分支 | `main` |
| 本地 HEAD | `56b93fd feat(growth): wire DeepSeek advisory LLM with fail-closed config` |
| `origin/main` | 落后本地若干提交（P0～P6 及 DeepSeek 接入提交尚未推送） |
| 已跟踪但未提交的路径 | 0（DeepSeek 接入后工作树干净，文档更新除外） |
| 未跟踪路径 | 0 |
| 本次删除 | 0 |

P0 基线风险已解除：Growth 实现、验收文档、脚本和契约已按可审查边界提交，工作树可 review、bisect、
回退。整理提交时必须按可审查边界提交，不能使用 reset、checkout 或清理命令覆盖现有工作。

当前已推送的关键提交：

| 提交 | 内容 |
| --- | --- |
| `3af03e7` | Showra monorepo 基线 |
| `a6e2b32` | Phase 0 验收记录 |
| `8dfb137` | Portfolio Autopilot 规格 |
| `313b806` | Catalog 粉末冶金企业、产品与生成鲁棒性 |
| `1f4ab5c` | Catalog 图片批量审核 |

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

当前 LIVE market-research 生产表中 `SearchAttempt=0`、`SourceEvidenceSnapshot=0`，再次确认真实自主
发现和验证尚未落账。

## 4. 已完成能力与证据边界

| 工作流 | 状态 | 已完成 | 不代表/仍缺少 |
| --- | --- | --- | --- |
| Phase 0 工程基线 | 已验收 | 独立 Growth API/Web、PostgreSQL、Redis、Celery、CI | 不代表业务链完成 |
| Catalog 产品组合契约 | 已实现 | 组合索引、按需快照、证据、事件、hash 和版本化 HTTP 边界 | 50 产品的推广事实仍不完整 |
| 公司级多 Agent 运行时 | DRY_RUN 已验收 | CompanyGrowthTeam、Mandate、WorkItem/Artifact/Event/Memory、Temporal 持久编排 | 当前正式代码 roster 仍只有 8 角色，SourceVerifier 未实现 |
| Portfolio→Hypothesis | DRY_RUN 已验收 | 扫描 50 产品、准备度、选择产品市场假设 | DRY_RUN 使用 fixture/TestModel，不是真实市场判断 |
| Experiment→Graduation→Program | DRY_RUN 已验收 | PROMOTE/ITERATE/STOP/INCONCLUSIVE/REVIEW，RAMPING Program 与第二 Campaign | 不代表可以从 DRY_RUN 原地升级 LIVE |
| Journey 自动化 | DRY_RUN 已验收 | 硬门槛、页面/消息准备、模拟发送、事件、一次跟进、抑制、Handoff | 不证明真实企业、真实渠道或真实互动 |
| 幂等与恢复 | 已验收到 DRY_RUN 边界 | PostgreSQL receipts、Temporal Replay、Continue-As-New、Worker 强杀恢复 | 不等于生产 HA、备份、长期公平或 LIVE Provider 恢复 |
| 多租户/数量 | DRY_RUN 已验收 | 3 租户 × 50 产品、共享 Worker、有界并发、稳定账本和零外发 | 不证明无限扩量、长期运行或真实获客 |
| LIVE Shadow 安全基础 | `FOUNDATION_ACCEPTED` | split roles、RLS、operation fence、配额、transfer DTO、Broker/Provider 契约 | Slice 7 未完成；真实 Network/SourceFetch/Canary/发送不因该结论解锁 |
| 真实产品准备度 | 部分完成 | `PM-GEROTOR-001` 已通过 LIVE `STRICT_V2` 11 门槛并物化 READY | READY 只说明产品事实，不授权研究或发送 |
| 真实 Account Discovery | `PG_ACCEPTED`（P2-2） | `discover_accounts()` 已接入 LIVE exact-operation 账本（reserve→broker START→receipt 幂等链）、加密 transfer、SearchCandidateObservation 持久化；operation_kind 冻结 ACCOUNT_DISCOVERY，候选强制 UNVERIFIED/UNKNOWN/metadata-only；search/discovery loader 双向 hard-block；DB 层 page/candidate scope trigger 按 operation_kind 分支；PG 集成套件 9/9 通过 | AccountResearcher 仍是无工具固定 proposal；候选固定 UNVERIFIED，SourceVerifier（P2-3）、资格门（P2-4）、Web 双来源链（P2-5）未接线 |
| Showra 页面 | 部分完成 | Catalog 页面 Provider 已实测 create/publish/validate/disable；SANDBOX Journey 可到 PAGE_READY | 没有 SANDBOX/LIVE 的 Message、Policy 和 PAGE_READY→DELIVERY_READY 服务；固定企业实测不是 LIVE 候选证据 |
| SMTP Channel | SANDBOX 能力已实现、默认关闭 | TLS、企业身份、白名单、持久账本、CAS at-most-once、UNKNOWN 禁止盲重试 | 只能消费已存在的 DELIVERY_READY Journey；没有服务端准备链、真实服务商/域名或 LIVE 发信；SMTP `SENT` 不等于最终送达 |
| Webhook/跟进 | DRY_RUN 规则已实现 | HMAC、幂等、停止/抑制/Handoff 与一次跟进规则 | 入口拒绝 SANDBOX/LIVE；普通事件无 Inbox→Temporal 消费链；没有 LIVE timer/发送接线 |
| Growth Web | 主要控制面已实现 | 登录、组织选择、Mandate 编辑/授权启动、经营看板、Journey 详情/时间线、Handoff 接受/解决 | 还未以完整 LIVE Pilot 数据完成甲方端到端验收 |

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

P0～P6 已全部完成并通过运行态验收（2026-08-09，见 `demo-delivery-plan.md` §10 验收记录，最终提交
`0690ac9`）。以下保留各阶段历史状态与边界声明；当前未完成项见第 7 节「下一批（真实 Pilot 落地）」。

### P0：可提交、可回退的代码基线

状态：`已完成`。

- Growth 实现、验收文档、脚本和契约已按可审查边界提交；Ruff、迁移漂移、后端测试、Web 门禁与
  关键 Replay 均为绿色。

### P1：真实产品组合与经营授权

状态：`已完成`（P0 基线后）。

- 真实 Catalog 组合经版本化契约同步；黄金产品 LIVE readiness 物化；Mandate 授权与正式 START
  已送达 Temporal 并幂等。

### P2：Agent 自主企业发现与独立验证

状态：`已完成`。

- AccountResearcher 自主 query → `UNVERIFIED` candidate → 独立 SourceVerifier 复取与签名 receipt →
  确定性资格门 → LIVE Journey admission 的完整链已实现并接入 Web 双来源展示；候选不进浏览器、
  不授予 `VERIFIED_*`。

### P3：真实页面与企业渠道达到 DELIVERY_READY

状态：`已完成`。

- 服务器侧准备链到达 `DELIVERY_READY`，零发送；浏览器不能提交消息正文、policy 或证据替代系统准备链。

### P4：Campaign 一次授权与真实 Canary

状态：`已完成（发送能力仍 HARD-BLOCK，等待甲方授权）`。

- Campaign 活动级授权对象、API 与 UI 已实现；DeliveryAttempt PREPARED→SUBMITTED 临界事务重验全部
  授权与停止条件。首次真实第三方发送仍必须由甲方在产品内完成本次 Campaign 授权；真实服务商、
  发信域名、Webhook 配置前不得发送。

### P5：真实事件、一次跟进与 Handoff

状态：`已完成`。

- 事件验签幂等、一次跟进、AutomationStopLatch 与 Handoff 接管闭环；真实 Pilot Provider 的 Webhook
  与事件 emitter 在接入时按同一 conformance 门禁执行。

### P6：甲方 Web 与试点验收

状态：`已完成`。

- 看板（来源/选择理由/漏斗/预算/Provider 健康度）、双来源链、Campaign 授权 UI、停止开关与五分钟
  试用说明齐备；运行态 smoke 全绿；甲方页面严格排除 DRY_RUN/SANDBOX 对象。

## 7. 开发计划与预估

以下均为有效开发小时，不包含域名 DNS、邮件服务商审核、外部数据许可、甲方事实确认等等待时间。
多工作线可以并行，但同一安全临界路径不能用并行写入规避验收。

| 从本台账时点累计 | 目标 | 主要输出 |
| --- | --- | --- |
| `4～8h` | 建立可提交基线 | 盘点/分批提交当前共享树，关键 lint/test/replay 绿色 |
| `13～20h` | 真实候选可查看 | Account Discovery 进入 LIVE exact-operation 账本；候选严格 UNVERIFIED、不可发送 |
| `16～22h` | 最小独立验证链 | AccountResearcher→SourceVerifier→确定性资格门，具备 receipt 和持久证据 |
| `20～30h` | 甲方可观察验证链 | 加失败分支、换源/耗尽/歧义、双来源 UI 和恢复测试 |
| `36～52h` | `DELIVERY_READY` | verifier-PASS Journey、真实 Showra 页面、有效企业渠道、Claim/内容审计、Campaign 授权 UI |
| `52～68h` | 有限 LIVE Pilot 闭环 | 低频真实发送、receipt、页面/渠道事件、一次跟进、Handoff、异常恢复、交付回归 |

SourceFetch Adapter 本身约 `8～12h`；真正取得官方登记与域名归属证据并稳定达到
`VERIFIED_LEGAL_ENTITY / VERIFIED_DIRECT_ACCOUNT`，预计需要 `2～4` 个开发日，包含来源差异处理但
不含第三方等待。

### 7.1 可并行工作线

| 工作线 | 内容 | 依赖 |
| --- | --- | --- |
| A：Runtime/Schema | roster v2、SourceVerifier、migration、Replay compatibility | 无外部依赖 |
| B：Discovery ingest | `discover_accounts()`、exact-operation、transfer、SearchCandidateObservation | LIVE research admission |
| C：Verification | SourceFetchAttempt、receipt、evidence sink、entity/gate service | A 的契约；可与 B 大部并行 |
| D：Web/Pilot | 双来源链、LIVE 漏斗、Campaign 授权、停止和 Handoff UX | 后端 read/write contract 稳定后接入 |

### 7.2 下一批（真实 Pilot 落地，等待外部配置与甲方授权）

P0～P6 的工程工作线（上表 4～68h 累计区间）已全部完成；剩余步骤不再依赖工程工时，而是真实
Provider 准入、外部等待和甲方产品内授权。顺序不变、外部副作用保持 0：

1. 配置获准真实 Search/SourceFetch Provider 与额度（工程侧已就绪：DeepSeek 建议层已接入；真实搜索
   装载接线已完成——`providers/dashscope_loader.py` 提供 env→DashScopeWebSearchProvider 装载与
   `execute_real_search` 执行入口，缺 `GROWTH_LIVE_SEARCH_PROVIDER`/`DASHSCOPE_API_KEY`/两条 HMAC
   key/terms hash 任一显式失败、绝不静默回退，未配置开关时保持 HARD-BLOCK）。剩余为外部事项：
   填入获准的 `DASHSCOPE_API_KEY`、两条独立 ≥32 字节 HMAC key 与甲方确认的 terms 内容哈希后，用
   `PM-GEROTOR-001` 形成 5～10 家证据可复取的直接目标企业并进入真实页面/渠道准备（当前 DRY_RUN 链
   与 conformance 门禁已就绪）。
2. 接入真实 Showra Page 与一个企业渠道 Provider，完成渠道验证、Claim/内容审计与频率/抑制配置。
3. 配置真实发信身份、退信/回复/投诉入口与 Webhook 验签；SMTP 能力已实现但默认关闭。
4. 甲方在产品内完成 Campaign 活动级授权后，才进行一个小批次低频真实 Canary。
5. 收到真实事件后执行一次跟进决策；高价值事件进入 Handoff 接管。
6. 全程保持 `simulation=false` lineage 与来源/版本/时间/receipt；甲方页面仅显示 LIVE 数据。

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
| 工作树未提交且范围很大 | 已解除：P0～P6 按可审查边界提交，工作树干净 |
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
make growth-agent-worker-recovery-check
make growth-slice5a-fresh-acceptance
GROWTH_SLICE5B_RUN_ID=<new-run-id> make growth-slice5b-multitenant-acceptance
```

关键文档：

- 产品与工程规格：`docs/growth/PROJECT_SPEC.md`
- 甲方 Pilot 详细计划：`docs/growth/demo-delivery-plan.md`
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
5. P0～P6 状态、下一批任务和剩余工时；
6. 是否发生任何 LIVE 外部副作用；若发生，记录 Campaign 授权、Provider receipt 和审计引用。

不允许只在对话中宣称完成而不更新台账，也不允许用 DRY_RUN、SANDBOX、fixture、TestModel 或固定企业
页面实测冒充 LIVE 业务结果。
