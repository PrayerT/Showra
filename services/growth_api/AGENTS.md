# Showra Growth API 约束

- 开始工作前阅读根目录 `AGENTS.md` 和 `docs/growth/PROJECT_SPEC.md` 的相关章节。
- 本服务是独立 Django 部署单元，使用自己的设置、数据库连接、迁移和 Celery 应用。
- 禁止导入 `services/api` 下的 Python 模块或直接读取 Catalog 数据库。
- 写操作放在 `services.py`，复杂查询放在 `selectors.py`；View 与 Serializer 不承载领域规则。
- 所有组织数据必须带 `organization_id`，租户上下文来自认证和 Membership，不能相信客户端传入的组织归属字段。
- API 错误统一返回 `code`、`message`、`details` 和 `request_id`。
- 新模型必须同时提供迁移、权限/组织隔离测试和 API 或服务测试。
- PROJECT_SPEC v0.4 与 ADR-0003/0004 已完成规格整合；Slice 4 已通过本地 PostgreSQL、Temporal、
  Continue-As-New、Replay、模式隔离、Worker 强杀恢复与 OS deny-egress 验收，结论为
  `DRY_RUN_E2E_ACCEPTED`。Slice 5A fresh 与 Slice 5B 三租户/50 产品/多轮稳定重放也已通过，Slice 5B
  结论为 `SLICE5B_MULTITENANT_DRY_RUN_ACCEPTED`；它不证明真实买家、长期公平或无限持续运行。
  LIVE Shadow 本地基础门禁当前结论为 `FOUNDATION_ACCEPTED`，但 Slice 7 尚未完成；production
  adapter、加密 transfer store、locator capability 与安全威胁门禁完成前，通用真实 Network/
  canonical SourceFetch 继续 HARD-BLOCK。当前仅有 Mandate-bound TeamRun official bridge 获准执行
  一次 CNInfo 公开披露查询和有界官方 PDF 只读复取，以形成 receipt-bound SourceVerifier proposal；
  2026-08-12 当前甲方 Pilot 指令进一步授权：在 ACTIVE Mandate/BOUND Study、对应 P0 门禁、Provider
  公开数据许可、事前 `check-only=READY` 和 durable exact-operation ledger 全部成立时，可逐项执行
  canonical SourceFetch 与江苏官方登记的有界公开只读 GET。该授权不解锁任意通用网络、登录/验证码
  绕过、个人信息、主体/地域资格自动授予、Journey、Canary、发送或任何第三方写操作；未获独立真实
  外发授权前，后述能力必须保持 fail closed。
  新 LIVE Study 还必须冻结 `STRICT_V2` READY 产品评估、全部 PASS gate、SELECTED 非 stale 市场假设、
  唯一 Provider binding 与精确 research scope；历史 `LEGACY_BLOCKED` Study 不得恢复执行。
  严格边界见 `docs/growth/slice-7-live-shadow-foundation.md`。
- Catalog 事件必须使用事件 ID 幂等、产品序列防乱序、缺口检测和对账；Growth 只维护只读投影，不修改或直接读取 Catalog 数据库。
- Slice 2 允许创建 Catalog 投影、SimulationScenario/manifest/override、`PortfolioSnapshot`、
  `ProductSnapshot`、`ProductPromotionAssessment`、`ProductMarketHypothesis` 和
  `OpportunityBacklogItem`，以及四个指定角色的有界、结构化组合扫描运行路径。
- Slice 2 的交付边界不包含 `MarketExperiment`、`GrowthProgram`、`AutopilotCampaign`、
  `ProspectJourney`、Search/Page/Channel/Event Provider 或客户触达；这些对象中的 DRY_RUN Journey
  部分已在 Slice 3 实现并验收，LIVE 外部副作用仍未授权且必须失败关闭。
- 后续 AI 推荐、Mandate、实验、项目、策略与发送必须分别保存来源和版本；AI 推荐不得直接成为发送许可或预算扩展依据。
- 自动发送许可、硬门槛、优先级、发送准备度、频率、预算、抑制和状态转换必须放在确定性服务层；AI 不得直接决定。
- 外部写操作必须具备幂等键、有限重试、审计和发送前二次策略检查；Webhook 必须验签并幂等去重。
- `DeliveryAttempt(PREPARED)` 是发送 intent。发送 Activity 必须用事务锁/CAS 重验 team/binding
  epoch/generation/domain revision、Journey/stop latch、Mandate/Campaign、页面/消息/Claim、渠道/
  Provider、Admission、抑制、预算、频率和 Policy，并原子预留配额及转为 SUBMITTED；该提交是发送
  线性化点。pause 先提交则 DRAINING→PAUSED，stop 先提交则 STOPPING→STOPPED；若 Attempt 先
  SUBMITTED 则视为在途并对账。Journey stop latch 只阻断该客户，不改变团队 binding，不承诺撤回。
- 不得提前实现多渠道、自动双向对话、自动报价、复杂 CRM、大型行业模型或自学习评分。
- 多 Agent 必须通过结构化 WorkItem、Artifact、Event 和带来源的持久记忆协作；不得使用不可审计的自由文本共享记忆，也不得让 Agent 绕过 Mandate、策略或外部副作用控制。
- Temporal 是长期流程及同一业务 Activity/副作用/Timer 的唯一 owner；Workflow 内禁止 ORM、网络、
  文件和其他非确定性 I/O。Celery 可幂等重试 inbox/outbox→Temporal 投递与对账，但不运行 Agent、
  不直接发送、不重试 Temporal Activity。
- PydanticAI 使用 `TemporalDurability`：在有界 TeamRun Workflow 中 `await agent.run()`，模型/工具/
  MCP I/O 由插件转为 Activity；不得在 Django 请求或 Celery task 中运行需要持久性的 Agent。
- 应用自有 Workflow/Activity DTO 只传小型 ref/hash；PydanticAI 内部有界 messages/response 会进入
  Temporal history，必须限长、脱敏、加密并做 payload Schema/retention 测试，不能写密钥或大文档。
- PostgreSQL 保存业务真相、许可、审计和幂等 intent/receipt；Temporal 保存执行历史。跨边界使用
  inbox/outbox、稳定 ID、domain revision 和 reconciliation，不做伪分布式事务。
- execution mode 在 runtime chain 创建后不可修改。DRY_RUN Worker 使用独立 task queue/provider
  registry，不加载 LIVE 凭据；模拟数据、Artifact 和 Memory 不得进入 LIVE workspace。
- PydanticAI/Temporal 类型必须留在适配层，公共 API 和领域模型不得依赖 SDK；正式代码禁止导入
  `experiments/growth_agent_sandbox`。
- 本地完整启动使用 `make growth-dev`，单独执行迁移使用 `make growth-migrate`。
- 后端修改至少运行 `make growth-lint`、`make growth-migration-check` 和 `make growth-test`；完整门禁使用 `make growth-check`。
- 真实运行态使用 `make growth-smoke` 验证 PostgreSQL、Redis、API、Celery Worker 和 Web。
- Slice 1 落地后，真实运行态还必须验证 Temporal Server、Growth Agent Worker、Replay、Worker
  强杀恢复和 Continue-As-New；在此之前不要把现有 smoke 当作完整运行时验收。
