# Showra Growth Slice 7 LIVE Shadow 基础加固记录

> 当前续接入口（2026-08-19）：本页保留 LIVE Shadow 基础建设的历史记录。公开企业信息读取的现行
> 决策已经改为按 Provider/来源准入和只读网络规则开放；跨项目当前状态、真实数据快照和
> Pilot 计划以 [`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md) 为准。

验收日期：2026-08-07  
执行层级：本地 Contract / Temporal 测试运行时 / In-memory transfer port / fresh PostgreSQL  
当前结论：**`FOUNDATION_ACCEPTED`**  
Slice 7 状态：**基础设施加固未完成，但不再作为公开企业信息读取的整体前置条件**
外部能力状态：**真实 Network/SourceFetch 按准入范围只读开放；LIVE Canary 与发送仍需独立授权**

## 结论

本轮已经建立无发送 LIVE Shadow 所需的代码基础：Workflow、Ledger 与 Network 三个信任区使用独立
Temporal task queue；每一次外部读取都显式经过 Ledger 预留、开始与终结；Search/SourceFetch 的请求、
回执和 transfer ref 具有冻结绑定与篡改拒绝；LIVE Provider registry 只接受已冻结的只读能力；
PostgreSQL fresh schema 下的 Ledger/Network 分离角色、最小权限、RLS、全局配额与可信写入路径通过了
目标测试。

因此本记录接受 `FOUNDATION_ACCEPTED`。这个状态只表示“后续生产实现有一套通过本地测试的契约、
状态机和数据库权限基础”，**不是** `SLICE7_LIVE_SHADOW_ACCEPTED`，也不构成 `LiveAdmissionDecision`。
在本记录形成时，生产 Network Worker 只允许无 socket 的精确 in-memory 测试端口，尚未运行任何真实
Search 或 SourceFetch 请求。该历史结论不再代表当前产品规则，也不证明真实企业、真实买家、真实需求
或客户侧行为。

### 2026-08-07 Product Truth 与 Study 冻结门禁增量

本轮当时在不开放 Network/SourceFetch/Canary/发送的前提下，补上了 LIVE Study 进入只读研究前的
产品事实与执行血缘门禁：

- LIVE 产品评估固定使用 `STRICT_V2`；空应用、空技术边界、缺 MOQ/交期/地区、缺产能数量/单位/周期/
  证据/有效期、认证外发范围不明或 CTA 越权时，产品不能成为自动研究输入；
- `HYPOTHESIS` 与 `UNKNOWN` 都不能被语义提升为已验证应用或技术事实；批准 Claim 和认证外发表述必须
  绑定快照内证据；产能有效期会在每次 LIVE 预检时重新计算，不再只看产品快照创建时刻；
- 新 `LiveShadowStudy` 必须冻结同组织、同 LIVE runtime 的 `PortfolioSnapshot`、产品快照、READY 且
  `STRICT_V2` 的评估、全部 PASS gate、SELECTED 且非 stale 的产品市场假设、唯一 Provider binding、
  Mandate 版本和结构化 research scope；
- research scope 精确冻结产品词、应用词、账户类型、单一地区、来源与用途；后续 SearchRun 不能换
  Provider、扩大地区或改写产品/应用语义；
- Study 创建、SearchRun 开始、attempt 预留和 Network attempt 开始都会重新执行同一应用层 preflight，
  精确幂等重放也不例外；检查时间目前仍由调用方提供，不能替代下文要求的数据库时钟与跨行线性化；
- 历史 Study 迁移为 `LEGACY_BLOCKED`，只保留审计读取，不能启动新 SearchRun；新建记录只能使用
  `BOUND` 血缘；
- PostgreSQL trigger 与服务层执行相同的严格 bundle、gate、Provider 和 research-scope 约束。Ledger
  通过一个窄化 `SECURITY DEFINER` 布尔校验函数读取 gate 结论；PUBLIC 与 Network 均无该函数权限，
  Network 的表/列权限没有扩大。

这一增量把“有一份产品快照”提升成“绑定严格产品评估、市场假设与 Provider 准入血缘的不可变
Study”。它仍不是生产 Search Admission：关联行锁/数据库时钟线性化、不可自签发的 Provider Admission、
production adapter、egress 和 transfer store 当时仍列为生产准入前置；2026-08-19 起改为持续加固项。

### 2026-08-07 Catalog 当前性与 Delivery 授权栅栏 v2 增量

本轮还补上了未来外部动作所需的 Catalog 当前性租约和发送 intent 证据，但没有注册 LIVE Channel
Provider，也没有开放发送：

- Catalog 事件轮询以 generation 标识一次完整 drain；开始轮询即撤销旧租约，只有 durable cursor 等于
  本次观察到的 high-water、投影健康且没有待对账产品时，才以 PostgreSQL server clock 签发五分钟
  当前性租约。失败、崩溃、旧 generation 完成或游标竞态均保持 fail closed；
- LIVE 当前性检查只接受持久化的非模拟 `ProductSnapshot` 和 PostgreSQL 锁事务，并按
  `Catalog link → sync state → current product projection → runtime graph` 的全局顺序加锁；Catalog
  事件应用和发送准备不会再形成反向锁序；
- Guard v2 在锁定当前性行后使用数据库时间，精确复验 snapshot identity、发布状态、事件 high-water、
  租约新鲜度和 `capacity_snapshot.valid_until`，并把函数版本、检查时间、锁定行 ID 与游标写入授权证据；
- `DeliveryAttempt PREPARED → SUBMITTED` 原子保存 v2 canonical authorization document 及 hash；模型层
  和 PostgreSQL trigger 冻结该证据。恢复路径不能仅凭旧 hash 重发，缺少完整 v2 文档的历史记录只能
  对账，不能再次调用 Provider；
- PostgreSQL 聚焦验收覆盖当前快照、完整 Catalog event/team wake 并发、锁超时稳定错误码、产能到期、
  raw SQL 文档错绑定和提交后篡改，共 **14 passed**；SQLite 服务回归 **78 passed**，Ruff 与迁移漂移
  门禁通过。

这个增量只建立“如果未来允许外部动作，其发送线性化点必须留下什么证据”。0011 已在代码和 fresh
PostgreSQL scratch 库中移除 organization GUC 的授权作用，但没有迁移既有实际数据库，也没有解除下文
记录的同租户 operation fence 缺口；canonical hash 仍由可信应用重算。真实 Network、Provider、Canary
和发送在当时均未开放；现行规则只继续限制 Canary 与发送。

### 2026-08-07 Pre-Mandate LIVE readiness 物化增量

新增受控的真实 Catalog 产品准备度物化入口：

```text
POST /api/v1/growth/portfolio/readiness-materializations
GET  /api/v1/growth/portfolio/readiness-materializations/{run_id}
```

POST 只接受 Growth 组织的 `ORG_ADMIN | OPERATOR`、`Idempotency-Key`、1～50 个明确的
Catalog product UUID 和候选地区。服务先通过现有版本化 Catalog HTTP 契约完成全量 reconcile 与 event
drain，再按固定锁序冻结 projection reservation、按需拉取并验哈完整 ProductSnapshot、二次 drain 关闭
HTTP fetch 的 TOCTOU 窗口，最后用数据库时钟和 `STRICT_V2` 重算逐项 gate。任何 cursor、high-water、
poll generation 或目标 snapshot identity 漂移都会失败关闭，不留下可用 assessment。

这一入口使用完全隔离的 pre-Mandate ledger：

```text
LiveReadinessRun
→ LivePortfolioSnapshot / LivePortfolioSnapshotItem
→ LiveProductSnapshot（仅 full-snapshot 分支）
→ LiveProductPromotionGateResult
→ LiveProductPromotionAssessment
```

API 和数据库都显式固定：

```text
assessment_kind = PRE_MANDATE
authorization_effect = NONE
eligible_for_live_study = false
provider_access_allowed = false
source_fetch_allowed = false
customer_side_effects_allowed = false
delivery_limit = 0
budget_limit = 0
```

因此这里的 `READY` 只说明“该真实 Catalog 快照在候选地区下通过确定性产品事实 pre-assessment”；它
不是 Mandate 授权、正式 `ProductPromotionAssessment`、市场假设合格、LIVE Shadow Study 准入、
Experiment/TeamRun 启动或发送许可。新表不进入 `market_research.0009` 的 lineage，不授予 LIVE
Shadow Ledger/Network 角色权限，也不会调用 Search、SourceFetch、Page、Channel、Event Provider 或
任何客户侧接口。将来进入正式运营血缘时，必须在 ACTIVE LIVE Mandate/TeamRun 下重新使用数据库时钟
评估并生成现有 Mandate-bound `PortfolioSnapshot/ProductPromotionAssessment`，不能桥接或复用本次
pre-assessment 作为授权。

实现还冻结了 Catalog ProductSnapshot 去掉顶层 `content_hash` 后的 Python canonical JSON TEXT。原因是
PostgreSQL `jsonb` 会规范化 `-0.0`、指数等合法 JSON 数字词法，不能从数据库 reload 后的 `jsonb`
可靠重建 Catalog 原始 canonical hash。应用层要求该 TEXT 非空且不超过 4 MiB，parse 后经共享 canonical
编码必须逐字节相同，原始 UTF-8 bytes 的 digest 必须匹配 Catalog/index/ledger 三处 hash；TEXT 与
`jsonb` payload 使用 JSON 类型敏感的递归语义比较，不能把 Python 的 `true == 1` 当作相等。数据库侧
保存 TEXT 原始 digest 与 `TEXT::jsonb` 语义绑定，但不会声称能用 `jsonb` 复现 Python 数字词法。

PostgreSQL BEFORE trigger 接管新建和 generation 重试的 `started_at`，不接受应用采样时钟作为尝试开始
事实。最终事务在当前 reservation 与授权行重新验证通过后，使用 `clock_timestamp()` 一次冻结
`evaluated_at`，并把内部 `evaluation_transaction_id` 绑定到 `txid_current()`。PortfolioSnapshot、所有
item/full snapshot/gate/assessment 与 `RUNNING → COMPLETED` 都要求该 fence 等于当前事务；因此
freeze 后先提交、再在另一个事务写子账本或完成 run 必须失败。原始 PostgreSQL xid 是内部完整性细节，
不进入 API；审计只记录 fence 已建立，不记录 xid 数值。

授权在创建 run、失败后的 generation 递增重试、评估冻结点以及 `RUNNING → COMPLETED` 发布点重新检查。
若执行中操作者被撤权或供应商组织被停用，完成事务会回滚全部子 ledger；同一 generation 仍允许
`RUNNING → FAILED | STALE` 并记录失败审计，从而不会因为撤权而留下不可收尾的授权状态。失败事务会
同时回滚 `evaluated_at` 与 transaction fence；重试必须先清空二者，再由新 generation 的最终事务重冻。
完成事务的固定锁序扩展为 `Catalog link → sync state → product projections → readiness run →
organization → membership`；授权行在锁后读取并持有到 `COMPLETED` 提交，使撤权/停用与完成按先获得锁
的一方线性化，而不是依赖一次不加锁的 `exists()`。

#### Pre-Mandate readiness 残余威胁

- PostgreSQL database owner 与具备 DDL/trigger bypass 能力的 control-plane 仍属于可信计算基；RLS 未
  `FORCE` owner，canonical TEXT 也不能防止该主体改函数、停 trigger 或直接改表。当前最小权限结论只
  覆盖已列出的 DRY_RUN/SANDBOX/LIVE Shadow Ledger/Network Worker 角色，不应表述为“任何 raw SQL
  主体都无法伪造”。
- Catalog HTTP 的签名、版本与 hash 校验只证明响应来自当前受信 Catalog 边界且传输未被篡改，不证明
  产品事实、产能、认证或图片在现实世界中一定真实；这些事实仍受 Catalog 审核与证据质量约束。
- 当前入口是同步 control-plane 调用，不是 Temporal durable workflow。若进程在异常捕获和失败审计前
  被强杀，同 key 的 `RUNNING` run 不会被另一请求自动夺取 generation；后续仍需显式对账/恢复机制。
  在该机制完成前，不能宣称本入口具备强杀自动恢复。
- PostgreSQL transaction fence 只约束数据库成功物化线性化点；SQLite 中的非零 sentinel 仅用于服务层
  coexist/rollback 回归，不证明 SQLite 具备 PostgreSQL 的跨事务 xid 隔离语义。生产结论只来自 fresh
  PostgreSQL trigger 测试。
- 本轮没有运行真实 Search、SourceFetch 或客户侧动作；`READY` 不能被任何下游服务当作
  `LiveAdmissionDecision`。这是历史验收边界，不再覆盖 2026-08-19 后的公开企业只读研究决策。

## 本轮证据

### 门禁汇总

| 门禁 | 测试范围 | 结果 | 本轮最多能证明 |
| --- | --- | ---: | --- |
| LIVE Shadow runtime | `tests/test_live_shadow_runtime.py` | **9/9 passed** | 三信任区队列、显式 attempt、有限重试与结算、三轮 Continue-As-New、Replay、暂停/恢复/停止，以及 in-memory SourceFetch staging→commit 的确定性语义 |
| Transfer boundary | `tests/test_live_shadow_transfer_contracts.py` | **57/57 passed** | search/source staged ref 的租户、study、round、attempt、provider/policy/request hash、TTL、epoch、key version 和 HMAC 绑定；篡改、过期、错 attempt 与非精确幂等重放失败关闭 |
| Provider/Contract | 8 个只读 Provider、registry 与 contract 测试文件 | **202/202 passed** | Search/SourceFetch 契约、签名回执、PII 门禁、HTTP fail-closed、能力冻结、Admission 复验及 registry 不暴露发送能力 |
| fresh PostgreSQL | 6 个 Ledger、migration、split-role 与 permission contract 测试文件 | **70/70 passed** | fresh migration、LIVE-only 数据约束、全局 Provider 配额、Ledger/Network 最小权限、RLS 与禁止伪造派生/终态记录的当前数据库契约 |
| Product Truth / frozen Study 增量 | 4 个 readiness、Study、ledger 与 migration 测试文件 | **SQLite 59 passed / 1 PostgreSQL-only skipped；fresh PostgreSQL 31/31 passed** | `STRICT_V2`、动态产能有效期、READY/SELECTED/gate 血缘、固定 Provider、精确 research scope、legacy blocking，以及拆分角色下的服务写入路径 |
| Catalog currentness / Delivery fence v2 | 当前快照、同步、发送、恢复与 PostgreSQL trigger/并发测试 | **SQLite 78 passed；fresh PostgreSQL 14 passed** | poll generation、高水位租约、全局锁序、数据库时钟产能复验，以及完整授权文档的绑定与不可变性；不证明 LIVE Provider 或真实发送 |
| Pre-Mandate LIVE readiness 物化 | `test_live_readiness_materialization.py`、`test_product_promotion_readiness.py`、`test_live_readiness_pre_mandate_postgres.py` 及受影响 Portfolio 回归 | **readiness SQLite 46/46 passed；SQLite 选择回归 190 passed / 110 skipped；两个独立 fresh PostgreSQL 随机库均 99/99 passed** | 1～50 个真实 Catalog 产品、双 event drain、数据库接管 attempt/evaluation 时钟、同事务 xid fence、canonical TEXT/JSONB 数字往返、STRICT_V2 parity、幂等/租户/权限/锁序/撤权竞态、append-only ledger 和零外部客户副作用；不构成 Mandate/Study/Provider/发送准入 |
| 0011 tenant capability | capability migration/static、PostgreSQL attack matrix、split-role/market/production 与 mode-isolation 回归 | **focused attack 11/11 passed；static 11/11 passed；受影响 fresh PostgreSQL 宽回归 268/268 passed；Ledger/Network isolation command 均 passed** | GUC 不再授权、跨租户失败关闭、token 仅存 SHA-256、事务内一次消费、rollback 可重试、commit 不可重放、连接复用无残留和 Network 零数据库表权限；不证明同租户 exact-operation 行级隔离 |
| LIVE operational materialization/hardening | `test_live_operational_materialization.py`、`test_live_operational_hardening.py` | **fresh PostgreSQL 32/32 passed** | 授权漂移回滚、幂等 replay 和同 key 并发只执行一次 Catalog materialization；并发项未 skip；不解除真实 Network 或发送 |
| Python 静态门禁 | Ruff check | **passed** | 本轮 Python 代码通过静态检查 |
| Python 格式门禁 | Ruff format check | **passed** | 本轮 Python 代码符合 formatter |
| 迁移漂移 | `makemigrations --check --dry-run` | **passed / no changes** | 当前模型和迁移没有检测到漂移 |

Provider 的 202 项范围为：

```text
tests/test_provider_conformance.py
tests/test_provider_contracts.py
tests/test_provider_registry.py
tests/test_dashscope_web_search_provider.py
tests/test_live_search_contracts.py
tests/test_live_search_signed_receipts.py
tests/test_live_shadow_provider_registry.py
tests/test_spic_public_pdf_provider.py
```

fresh PostgreSQL 的 70 项范围为：

```text
tests/test_market_research_ledger.py
tests/test_market_research_migration.py
tests/test_market_research_postgres.py
tests/test_live_shadow_split_role_migration.py
tests/test_live_shadow_split_roles_postgres.py
tests/test_mode_role_permission_contract.py
```

其中 Product Truth / frozen Study 的 31 项 fresh PostgreSQL 子集来自：

```text
tests/test_live_shadow_study_lineage_migration.py
tests/test_live_shadow_split_roles_postgres.py
tests/test_market_research_postgres.py
```

PostgreSQL 测试使用一次 fresh 数据库迁移后的真实 PostgreSQL 语义执行，不用 SQLite 替代锁、约束、
trigger、grant 或 RLS 结论。上述通过数是本轮本地测试输出；本记录没有把它包装成签名的生产证据包，
也没有据此声称通过完整 Growth CI、Web 门禁、生产部署或长期运行验收。

### Runtime 与 attempt 语义

本轮接受以下基础语义：

- Workflow、Ledger Activity 与 Network Activity 使用三个不同 task queue 和 deployment name；
- Ledger 在每次网络读取前创建并冻结 attempt，绑定 organization、study、round、provider、capability、
  registry、source/network policy、query/document、nonce 和 execution request hash；
- Temporal 不再用 Activity 内部自动重试隐藏真实外部读取次数；每次网络调用对应一个已预留 attempt，
  并由 Ledger 记录 `SUCCEEDED | FAILED_RETRYABLE | FAILED_TERMINAL | AMBIGUOUS`；
- 只有成功 attempt 的精确 staged ref 可以提交；失败和模糊结果也必须结算，不能形成未计费的隐形读取；
- Workflow history 只携带有界 ref/hash，不携带完整 Search 结果、原始 PDF 或完整来源 URL；
- LIVE Shadow DTO 将 customer write、channel send 和 page publish 固定为零，Activity allowlist 不含发送、
  消息、页面发布或 Webhook 能力。

这些语义当前由 in-memory port 和 Temporal 测试环境验证；生产 Ledger/Network adapter 尚未接入，不能
把该结果解释为生产恢复、生产网络隔离或真实 Provider 调用已经通过。

### Provider 与数据边界

本轮接受以下只读 Provider 基础：

- Search execution request 与 result receipt 精确绑定 attempt、provider binding、capability、query、nonce
  和 response payload hash；篡改任一关键字段均失败关闭；
- Provider adapter 自身只发起一次请求，不在 SDK/HTTP 层叠加隐藏重试；重试所有权留给显式 Workflow
  attempt；
- 查询、URL、标识、结果 projection 和 semantic hash 共用个人数据门禁；不得把个人邮箱、电话、裸人名
  或受限制个人路径写入结果；
- HTTP 响应对重定向、Cookie、压缩编码、Content-Type、请求/响应大小、超时、403/429 和 schema 异常
  采用失败关闭；
- SourceFetch 当前只允许 receipt/origin 证据，不把原始 PDF、隐藏流或未经支持的业务语义提升为事实；
- registry 在注册、seal 和每次 resolve 时重验冻结能力及 Admission；未注入可信 verifier、Admission
  过期/撤销、policy/network 未冻结或 capability drift 时均拒绝。

这些测试证明 adapter/contract 在固定输入下的行为，不证明外部服务自身可信、来源许可已经完成法律
审核、真实网络路径安全，或 Search 返回的企业确实是直接采购账户。

### PostgreSQL 权限基础

本轮 fresh PostgreSQL 测试接受以下当前数据库契约：

- `showra_growth_live_shadow_network` 和 `showra_growth_live_shadow_ledger` 是独立、无继承、无
  superuser/create role/create DB/replication/bypass RLS 的角色；0011 后 Network role 的数据库表权限为
  零，production Network 不允许装载数据库凭据；
- Ledger role 通过受限表、受限 UPDATE 列和 trigger/约束维护 intent、attempt、receipt、证据、策略与
  全局 Provider quota；旧 LIVE role 不能伪造派生或终态记录；
- organization context 不再读取 `showra.organization_id`。控制面签发只保存 256-bit 随机 token SHA-256
  的 append-only `LiveShadowTenantAccessLease`；Ledger 必须在一个事务中通过受限
  `SECURITY DEFINER growth_live_shadow_begin_scope` 精确匹配 worker、purpose、operation、TTL 与撤销
  epoch，消费成功后 RLS 才从绑定 current/session user、backend PID 与 transaction ID 的 append-only
  scope audit 读取组织；
- `operation_ref` 在 begin-scope 时与 lease 精确比较并写入 audit，但当前 organization lookup 和既有 RLS
  只返回/过滤 organization；因此消费成功后的同一事务仍能访问该 Ledger role 在同租户内获准访问的
  其他行。它是审计与错误 token 防护，不是 DB 级 exact SearchRun/SearchAttempt fence；
- 重试返回精确既有 reservation/commit，网络开始前可以释放预留，开始后的模糊结果按已消耗结算。

0011 是 no-socket 租户边界实现，不会自动解除真实 Search。它尚未应用到既有实际数据库；只有在 fresh
PostgreSQL 攻击矩阵通过后，才能把 P0-1 记为代码级关闭，其他生产门禁仍见下文。

## 生产加固 backlog（不再整体关闭公开企业读取）

### 1. 真实 Network 与 production adapter

旧版全局 Network 关闭开关已按 2026-08-19 决策删除。Network Worker builder 现在按能力声明准入：
`public_web_read_only=true` 且 `customer_side_effects=false`，并要求同时实现 Search 与 SourceFetch。
独立部署、健康检查、对账和更强 transfer 隔离继续建设，但不再让它们阻塞所有公开企业读取。

后续生产加固继续验证：

- 三个 Worker 以独立 OS/数据库身份和独立 deployment 启动，不能使用测试 bundle；
- Provider binding 必须引用独立 Admission issuer 签发、可撤销的准入证明；Ledger 不能通过直接插入一行
  自行授予新 Provider、source policy 或 network policy 权限；
- Network 只拿到 Ledger 签发的单次、短期、不可扩权 execution capability；
- 每次真实请求都能在 PostgreSQL 找到先行 reservation、开始记录和唯一终态；
- Worker crash、timeout、取消、重放和迟到 completion 不会产生未结算读取或重复请求；
- 生产配置拒绝默认密码、测试 key、in-memory store 和未冻结 policy。

单项未满足时拒绝对应 Provider 或请求；其他已准入公开来源仍可运行。

### 2. 加密、租户绑定的 transfer store

当前 staged transfer 只完成 DTO 和 in-memory 篡改测试。还缺少生产级、租户隔离的不可变 transfer
store，用于在 Network 与 Ledger 之间传递完整签名结果而不把大 payload 放进 Temporal history 或
PostgreSQL 普通业务列。

后续应实现并负向验证：

- envelope encryption、每租户/用途 key scope、key version/rotation/revocation 和密钥不落日志；
- object key 不包含租户、企业或 URL 等敏感明文，IAM 只允许对应 Worker 的最小操作；
- capability 绑定 organization/study/round/attempt/provider/policy/request/result hash、nonce、epoch、
  byte size、created/expires；
- immutable put、精确一次 commit acknowledgement、幂等 reread、消费后 tombstone、TTL GC 和审计；
- 跨租户、错 attempt、错 hash、过期、撤销、重放、替换对象和 GC/commit 竞态全部失败关闭。

### 3. Search → SourceFetch 的 opaque locator capability

Search 当前只允许持久化安全 origin 与 hash，不能从中重建 SourceFetch 所需的完整来源 URL；完整 URL
也不能进入 Temporal history 或普通 PostgreSQL 行。尚未实现由 Search 创建、由 SourceFetch 单次消费的
加密 opaque locator capability。

该 capability 完成后应绑定租户、Search attempt、source/result/document hash、允许的 Provider、
hostname/端口/协议、source policy、network policy、TTL、nonce 和 revocation epoch；只能由指定
SourceFetch attempt 使用一次。redirect 后目标必须重新经过同一网络策略。在它完成前，通用读取可走
当前受控直连 Provider 路径；`max_source_fetches` 由 Mandate/Study 预算和来源准入决定，不再固定为 0。

### 4. Ledger server clock 与稳定 operation key

生产 Ledger 不能相信 Workflow、Network Worker、Provider payload 或客户端传入的 `reserved_at`、
`started_at`、`expires_at` 和 `completed_at`。reservation、开始、过期判断、结算和配额窗口必须以
PostgreSQL server clock 为准，并在同一事务中计算。

同一事务还必须锁定或以 revision/CAS 验证 Mandate、Runtime、Assessment、Hypothesis、Provider
Admission 与 Study。当前服务会在 create/start/reserve/begin 统一重检这些对象，但该重检仍使用调用方
时间，且尚未形成跨关联行的数据库线性化点；并发 pause、stale、撤销或到期的先后关系不能仅靠应用层
读取证明。

每个副作用意图还必须有稳定、唯一的 operation key；数据库约束需要保证重试只能返回同一个 attempt
或同一个终态，而不能再次预留额度或生成第二个网络请求。需要覆盖并发 reserve、post-commit crash、
超时/取消竞态、迟到 receipt、模糊结果、quota window rollover 和对账修复。该两项未落地前，现有
in-memory 时间与 ref 不能作为生产防重或预算证据。

### 5. Egress allowlist、DNS/IP pin 与重定向策略

HTTP adapter 的输入校验不等于生产网络隔离。Network Worker 仍缺少默认拒绝的 OS/容器 egress、批准
Provider 的精确 host/port allowlist、代理环境清除和 DNS rebinding 防护。

解除前必须验证：

- 解析后固定目标 IP，并拒绝 loopback、RFC1918、link-local、multicast、保留地址、云 metadata 与其
  IPv6/混合编码等价形式；
- TLS SNI、证书、HTTP Host 与冻结 hostname 一致，DNS 变化或 connect IP 漂移时失败；
- 每一跳 redirect 都重新校验协议、hostname、端口和 IP，不继承 Cookie/Authorization 到新 origin；
- Provider 以外的 DNS 和 TCP/TLS egress 在 OS 层不可达；请求数、响应字节、解压后大小与总时限有
  独立上限；
- proxy、DNS rebinding、TOCTOU、redirect-to-private-IP 和 IPv4/IPv6 绕过有真实网络负向测试。

### 6. HMAC 威胁模型与密钥职责

当前 HMAC contract 和测试证明“持有测试 key 的签发者与 verifier 对同一 canonical payload 达成一致”，
不证明外部 Provider 真实性，也不能抵御同时持有签发 key 的 Worker 被攻破。共享对称 key 的持有者都能
伪造 HMAC，因此不能把当前 in-memory HMAC 当成跨信任区的不可伪造证明。

解除前必须冻结书面 threat model：分别列出 Search adapter、SourceFetch adapter、transfer store、
Ledger verifier 和 Admission issuer 的信任边界与 key custody；确定哪些 receipt 是第三方原生签名、
哪些只是 Showra adapter attestation。生产实现必须使用独立用途/domain、KMS 或等价密钥保护、版本化
key、轮换/撤销 epoch、常量时间校验、canonicalization 测试和日志脱敏，并证明 Network Worker 不能
取得 Ledger/Admission/transfer verifier 不应暴露的签发能力。若无法隔离对称签名者，应改用可验证但
不可由验证侧伪造的机制。

#### Broker RPC HMAC 证明链增量

0012 的代码增量为 post-intent Broker 的三个固定 RPC 增加了同步响应证明，但不改变上述完整威胁模型
结论，也不解除任何真实网络能力：

- migration owner 专属表保存 installation identity、单调 key epoch/version、随机 32-byte HMAC secret、
  有界 signing/verification window；key 行只能由 owner 直接追加，update/delete、epoch 跳跃和 signing
  window 重叠失败关闭；
- authority manifest 不再只是静态 RPC 名称。它绑定 Broker schema 与 key table 的 owner/ACL、key table
  列/约束/trigger、精确三个 RPC 及全部私有 helper 的 owner、ACL、`prokind`、`prosecdef`、`proconfig`
  和 `pg_get_functiondef` SHA-256；运行时每个响应都会重算该 manifest，结构或定义漂移即拒绝；
- owner-backed default 连接先读取当前签名 key 与数据库物理上下文；每次调用生成随机 challenge 和由
  实际业务参数计算的 canonical request hash。三个 RPC 在任何业务读写前用 PostgreSQL canonical JSON
  重算该 hash，响应将 raw `jsonb::text`、response hash 与长度前缀 transcript 一起 HMAC；Broker schema
  没有第四个 callable RPC；
- adapter 同时比较 default/Broker 配置的 `NAME/HOST/PORT` 与两条会话实际观察到的
  `current_database()/inet_server_addr()/inet_server_port()`，并要求 Broker `SESSION_USER = CURRENT_USER`
  精确等于专用角色。外层字段和 payload 有字节上限，hash/HMAC 先做 ASCII 格式校验，再做常量时间比较；
- key 读取、RPC 驱动异常与验证都收敛在不会进入最终异常 traceback 的 containment frame。递归
  `TracebackException(capture_locals=True)` canary 测试覆盖读 key 后解析失败、错误/非 ASCII HMAC 和超限
  payload。START 在事务成功退出后的任何结构或证明失败都归类为 `AMBIGUOUS`，不得继续 Provider I/O
  或安全重试。

> 2026-08-08 增量：`market_research.0012_live_shadow_exact_operation_fence` 已应用到当前实际
> `showra_growth` PostgreSQL；模式隔离、Broker 三 RPC 门禁、迁移/生命周期定向测试和
> `make growth-smoke` 已通过。该结果关闭“当前实际库未应用 0012”的旧表述，但不构成完整 Slice 7、
> production Network/SourceFetch 的现行只读准入，也不构成 Canary 或发送许可。

数据库 owner、migration/function owner、
owner-backed default 进程以及能同时控制 default/Broker DSN 的运维面仍属于可信计算基；复制一份物理数据库
并联合改写两条 DSN、TLS server identity/KMS custody、正式轮换/吊销操作和灾备恢复都不在本切片证明内。
对称 HMAC 也不是第三方 Provider 原生签名。必须在独立 scratch fresh PostgreSQL 完成正向、篡改、轮换、
ACL/definition drift、commit-response loss 与 clone/endpoint 负向矩阵，并将证据形成独立验收包，才能
把这项提升为完整 Slice 7 基础设施验收。2026-08-19 起，真实 Network/SourceFetch 可走受控只读路径；
Canary 与发送仍需独立授权。这里的
“精确三个 RPC”只指非系统
application schema 的 callable surface；PostgreSQL 隐式可见的 `pg_catalog` 并未被改造成完整函数白名单。
0012 已单独撤销六个 runtime role 对 16 个原生 advisory-lock acquisition primitive 的执行权，但生产
部署仍需冻结 extension、内建函数和数据库参数基线，不能把 schema ACL 等同于整个 PostgreSQL sandbox。

### 7. RLS organization GUC 威胁与 0011 关闭条件

0011 将原 GUC 读取函数替换为事务绑定 capability lookup，并完全忽略 `showra.organization_id`。Lease、
revocation 与 scope audit 对 Worker 均为零直接 SELECT/DML；只有 Ledger role 可以调用 begin-scope 与
organization lookup，Network role 的既有 SearchAttempt 列权限和 RLS policy 被撤销。lease 行锁加唯一
scope audit 是消费线性化点：回滚自动允许同一幂等操作重试，提交后不能重放。

该项只有在 fresh PostgreSQL 覆盖恶意 `SET/RESET/set_config`、跨租户、错 role/identity/purpose/op、
过期、撤销、并发消费、commit 后重放、rollback 重试和连接复用无残留后才算代码级关闭。既有实际库未
执行 0011，不能据此宣称线上边界已升级；SQL injection、数据库 owner 与 capability issuer 仍属于可信
计算基，后续还需将 capability 交付从 Temporal payload 外置到受控 broker。

这里“绑定 operation”只表示错误的 `operation_ref` 不能消费 lease，且成功消费会留下不可变 audit；
它**不表示** RLS 已按该 operation 限制具体 SearchRun/Attempt。完整三 Worker 路径启用前仍应新增数据库可验证的
operation→Run/Attempt 血缘映射，并让相应 RLS/`SECURITY DEFINER` 服务在每次读写时重验 exact operation，
覆盖同租户错 Run、错 Attempt、同事务横向访问和并发重放攻击。该缺口只限制三 Worker exact-operation
路径，不再关闭已准入的受控公开企业读取。

### 8. LIVE Canary 与任何发送

LIVE Shadow 的唯一允许输出仍应是 `CANARY_CANDIDATE | BLOCK | REVIEW`。`CANARY_CANDIDATE` 只是供
后续人工和准入流程审查的候选标签，不是发送许可，不能创建、准备或提交 DeliveryAttempt。当前 Worker
allowlist 不得加入 Channel、Page publish、message、Webhook 或 send Activity。

即使以上只读门禁全部关闭，也只能开始无发送 LIVE Shadow。LIVE Canary 仍需新的
`LiveAdmissionDecision`、独立真实外发授权、新的 LIVE lineage、1～3 家人工批准目标和发送前全部策略
重验；未获授权前，邮件、消息、联系表单、页面发布及任何客户侧写操作必须拒绝执行。

## Slice 7A：PostgreSQL Production Ledger Search-only（no-socket）

本节冻结的是当时生产形态账本的第一条安全垂直切片，不是当前公开读取政策：

- 新增持久化 `SearchProviderAdmission`。sealed registry/binding 只描述能力，不能再被生产端口当作
  自我授权；独立平台 issuer 的 search-only Admission 明确冻结 binding fingerprint、分钟请求/成本
  上限、单次最坏成本、reservation TTL、到期时间；该历史 Search-only Admission 强制
  `max_source_fetches = 0`、客户写操作为 0；
- `SearchAttempt` 的生产形态新增服务端派生的 canonical `operation_key`、
  `reservation_expires_at`、`ledger_completed_at` 和 Admission 引用。reserve/begin/fail/ambiguous/finalize
  不接受 Workflow/Activity 提供的账本时间，配额分钟窗和终态时间均来自 PostgreSQL
  `clock_timestamp()`；
- 新增一对一 `SearchExecutionGrant`。Ledger 在 reserve 事务内签发短期 capability，在 begin 事务内
  原子消费一次；同一 Activity 的不确定响应可以幂等读取原结果，不同 Worker 身份不能再次消费；
- 新增固定关联锁序和仅授予 Ledger 登录角色的 `SECURITY DEFINER` 锁函数。它依次锁定
  Portfolio、Product、Assessment、Hypothesis、Mandate、Runtime、Provider binding、Admission、
  Study、Run；之后再锁 quota、Attempt、Grant，避免由各服务自由选择锁序；
- 新增独立 `DjangoPostgresLiveShadowLedgerPortV1`。生产 Worker 启动时要求 PostgreSQL，且
  `current_user = session_user = showra_growth_live_shadow_ledger`，并要求显式 Worker identity；生产
  Search-only Activity surface 不注册 Search result commit 或任何 SourceFetch attempt/commit Activity；
- 新增 `NoSocketConformanceLiveShadowNetworkPortV1`。它只验证已经携带一次性 grant 的请求并返回固定
  `NO_SOCKET_CONFORMANCE_PROVIDER` 终态，代码不建立 DNS/TCP/TLS/HTTP 连接；SourceFetch 永久抛出
  non-retryable 固定拒绝。

这一切只证明 Workflow → 独立 Ledger Worker port → Django/PostgreSQL 的
reserve → begin → fixed failure/ambiguous → finalize 账本形态可以在零外网条件下测试。以下门禁没有解除：

以下列表记录该 Slice 验收当时未完成的事项，不是 2026-08-19 后通用公开读取的当前开关：

- 该历史 Search-only Admission 的 `max_source_fetches` 必须为 0；
- Search success/transfer-store commit 未在生产端口注册；
- production Network adapter、SourceFetch、locator capability、真实 DNS/HTTP 在当时均未开放；
  2026-08-19 起改由受控只读路径承接，LIVE Canary 和发送仍需独立授权；
- 0011 已用事务绑定 tenant capability 替换 organization GUC，但尚未应用到实际库，且该项单独通过也
  不能形成真实 Search `LiveAdmissionDecision`；
- Admission 撤销、迟到 success receipt、transfer store、强杀/对账和完整 fresh PostgreSQL 并发证据仍
  属于后续门禁。

因此该 Slice 的历史结论只能写成 `SLICE_7A_SEARCH_ONLY_LEDGER_NO_SOCKET_IMPLEMENTED`，不能替换
既有 `FOUNDATION_ACCEPTED`，也不能单凭该证据表述为 Slice 7 完成。当前受控公开读取依据的是
2026-08-19 产品决策和逐次运行规则，不是把这项历史验收改写为已完成。

## 下一次可接受的里程碑

下一里程碑不是直接运行真实搜索，更不是发送。建议按以下顺序关闭门禁：

1. 在 scratch fresh PostgreSQL 完成 0011 tenant capability 的攻击矩阵，不迁移既有实际库；
2. 冻结 HMAC、capability delivery 与 egress/DNS threat model；
3. 对本轮 Search-only production Ledger adapter 做 fresh PostgreSQL、跨租户、并发 reserve、
   post-commit crash、Worker 身份和锁序验收；
4. 实现加密 transfer store 与单次 opaque locator capability；
5. 实现受 OS egress、DNS/IP pin 和最小数据库权限约束的 production Network adapter；
6. 做 fresh PostgreSQL、真实 Temporal、Worker 强杀/Replay/对账及跨信任区攻击测试；
7. 在继续保持发送能力为零的前提下，单独授权并运行真实只读 Search/SourceFetch；
8. 完成规格要求的 3 个独立定时轮次、30 条盲标、Top-K 直接账户精度、证据覆盖与 PII 门禁后，再形成
   `LiveAdmissionDecision`。

只有上述生产路径及 Slice 7 的完整业务验收都通过，才可以讨论 Slice 7 完成。真实 Canary 与发送属于
之后的独立阶段和独立授权，不由 `FOUNDATION_ACCEPTED` 自动解锁。

## 严格证据边界

`FOUNDATION_ACCEPTED` 最多证明：

- 本地 LIVE Shadow runtime 的显式 attempt 与无发送状态机通过 9 项测试；
- ref-only transfer contract 及 in-memory 篡改/重放边界通过 57 项测试；
- 只读 Provider、签名回执、PII/HTTP 门禁和 registry 通过 202 项测试；
- fresh PostgreSQL 下当前 Ledger、quota、split-role、RLS 和权限契约通过 70 项测试；
- Product Truth / frozen Study 增量通过 SQLite 59 项、跳过 1 项 PostgreSQL-only 测试，并在 fresh
  PostgreSQL 下通过 31 项血缘、scope 与拆分角色测试；
- Pre-Mandate LIVE readiness 通过 readiness SQLite 46 项、受影响选择回归 190 项（另 110 项按环境
  跳过），并在两个独立 scratch fresh PostgreSQL 随机库中分别通过 99 项 RLS、raw SQL、parity、
  数据库时钟、同事务 xid fence、租约、撤权和完成竞态测试；
- 本轮 Python Ruff、format 和 migration drift 门禁通过。

它明确**不证明**：

- Slice 7 已完成或 LIVE 已准入；
- production Ledger/Network adapter、加密 transfer store 或 locator capability 已存在；
- 生产 egress、DNS/IP pin、HMAC key isolation 或不可伪造 tenant context 已成立；
- 运行过任何真实 Search、SourceFetch、三轮 LIVE Shadow 或 30 条盲标；
- 找到真实企业、直接采购账户、真实买家、采购意图或 QualifiedBusinessOutcome；
- 允许 LIVE Canary、页面发布、邮件、消息、表单、跟进或任何第三方写操作；
- 长期运行、公平调度、生产 HA、容量、备份、告警、retention 或事件恢复已经验收。

在后续验收记录明确替换本边界之前，上述所有未证明事项必须继续失败关闭。
