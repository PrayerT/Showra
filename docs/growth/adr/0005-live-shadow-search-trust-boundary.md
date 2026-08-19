# ADR-0005：LIVE Shadow Search 的零发送信任边界

- 状态：已接受用于 Slice 7B；2026-08-19 起由受控公开读取决策部分取代
- 日期：2026-08-07
- 影响：LIVE Mandate、LIVE_SHADOW runtime、Search Ledger、transfer store 与租户隔离

> **部分取代说明（2026-08-19）：** 本 ADR 冻结的三 Worker、加密 transfer store、一次性 locator、
> OS egress 和密钥隔离继续作为生产加固目标，但不再是通用公开企业网页只读 Search/SourceFetch 的
> 整体前置。公开读取可在 Mandate/Study、Provider/来源政策、预算及只读网络规则内受控运行；甲方
> 不逐 Provider、逐网站审批。本文关于 Canary、发送和第三方写操作保持零授权的决策继续有效。

## 背景

Slice 7A 已证明 Search-only Ledger 可以在 PostgreSQL 中完成
`reserve → begin → fixed terminal result`，但正式路径仍只有 no-socket Provider。当前实现还存在四个不能
由应用约定替代的信任缺口：共享数据库角色可修改 `showra.organization_id`，对称 HMAC 的签发与验证
职责没有隔离，原始 Search 响应没有加密且不可恢复的 transfer store，生产 Network 也没有 OS 级
deny-by-default、DNS/IP pin 与工作负载身份。

本 ADR 原先冻结真实只读搜索前的安全边界；自 2026-08-19 起，这些要求改为生产加固目标，不阻断
满足受控规则的公开只读研究。它始终不改变“未获独立授权前任何客户侧写操作和外发均为零”的约束。

## 决策

### 1. 先建立新的 operational lineage

PRE_MANDATE `LiveReadinessRun` 只能证明产品事实准备度，不能被复制、提升或引用为 Study 授权。进入
LIVE Shadow 前必须在一个明确的研究专用 LIVE Mandate 下重新：

```text
Catalog HTTP reconcile + 双 event drain
→ 当前 ProductSnapshot 重新获取
→ 数据库时钟 STRICT_V2 重算
→ 标准 PortfolioSnapshot / ProductSnapshot / Assessment
→ 新 ProductMarketHypothesis
→ LIVE_SHADOW runtime / TeamRun / Study
```

研究专用 Mandate 的 customer side effect、Page publish、Channel、follow-up、Experiment/Program、
delivery limit 和相关预算全部为零。Search 研究预算若未来非零，必须使用新的 Mandate 版本单独授权，
不得借用发送预算。

### 2. 租户上下文使用一次性事务 capability

RLS 不再读取自定义 GUC，也不相信调用方传入的 organization UUID。控制面签发 256-bit 随机
`TenantAccessLease`，数据库只保存 token hash，并冻结：

```text
organization
allowed database role
worker/workload identity
purpose
study/run/operation ref
issued/expires
revocation epoch
```

Ledger Worker 每个数据库事务开始时调用固定 `search_path` 的 `SECURITY DEFINER begin_scope`。函数
锁定并消费 lease，将 scope 绑定到：

```text
current_user + session_user + pg_backend_pid() + txid_current()
```

RLS 只从受保护的 transaction-scope 行解析 organization。Worker 对 lease/scope 表没有直接
`SELECT/INSERT/UPDATE/DELETE` 权限；任意 `SET`、`RESET` 或 `set_config` 都不影响 RLS。事务回滚同时
回滚消费，允许同一 operation 安全重试；提交后 token 永久不可重放。连接进入新事务时必须没有旧
scope。

Network Worker 不连接 PostgreSQL。它只接收 Ledger 签发的单次 execution capability。

### 3. Admission、execution capability 与 key custody 分离

生产 Admission issuer、Ledger、Network、transfer verifier 使用独立工作负载身份和独立用途 key。
Provider API key 只进入 Network Worker；Admission 私钥、Ledger capability 私钥和 transfer
encryption/verifier key 均不得进入 Network Worker。

跨信任区证明使用可由验证侧验证、但不能由验证侧伪造的签名。若开发环境暂用 HMAC，只能称为
contract/conformance 证明，并必须使用独立 domain、key id/version、撤销 epoch、常量时间比较和日志
脱敏；不得描述成 Provider 原生签名或第三方真实性证明。

单次 execution capability 至少绑定：

```text
organization / study / round / search run / attempt / operation key
provider binding + admission + source/network/query/request hash
Temporal namespace/workflow/run/activity + dispatch nonce
Network workload identity + issued/expires + revocation epoch
```

一个 capability 最多对应一次外部请求。响应不确定时记录 `AMBIGUOUS` 并停止，不能用新 grant 静默
重试。

### 4. Search payload 通过加密、不可变 transfer store

Temporal history 与普通业务列只保存 ref/hash/size/status。完整 Search 原始 JSON、完整来源 URL 和后续
SourceDocument 放入加密 transfer store：

- envelope encryption；每租户、用途和 key version 隔离；
- object key 使用随机不透明值，不含组织、企业、关键词或 URL；
- immutable put，staging 与 committed 状态分离；
- capability 绑定 organization、attempt、provider/policy/request/result hash、nonce、epoch、size 和 TTL；
- Ledger 验签、验 hash、内容门禁后才提交安全投影；
- commit acknowledgement 幂等，消费后 tombstone，过期 GC 可审计；
- 跨租户、错 attempt、替换对象、过期、撤销、重放和 GC/commit 竞态全部失败关闭。

Slice 7B 使用固定 no-socket 成功 Provider 验证完整 `stage → verify → commit → reconcile`，不建立
DNS/TCP/TLS 连接。

该 no-socket 路径只保证 receipt 提交幂等、并发调用收敛，以及结果成功落入不可变 transfer store 后的
恢复不会再次调用 Provider；它不宣称任意崩溃点下 Provider 调用 exactly-once。若进程在 Provider
返回后、加密结果落盘前崩溃，本地确定性且无副作用的 no-socket Provider 可以被再次调用。后续真实
Network 遇到同一不确定窗口必须记录 `AMBIGUOUS` 并停止，不能据此静默重试外部请求。

专用 Temporal conformance 链中的两次故障注入，分别发生在“结果已经 stage”与“receipt 已经持久化”
之后，使用同一个测试进程、同一个 Worker 对象内的 retryable Activity failure 验证重试收敛；它们不是
Worker 进程强杀、主机故障或跨部署恢复证据。该链中的 Search receipt verifier 使用测试专用对称 HMAC
secret，只能称为 conformance 完整性证明；它不是 Provider 原生签名，也不证明第三方不可伪造性。

后续 PostgreSQL success ingest 只能沿用独立的
`VERIFIED_SINK ownership → verify → fsynced pending sink intent → encrypted commit → durable sink → immutable ack journal → tombstone`
桥接协议。完整解密结果只进入 Ledger
Activity 内注入的 `VerifiedSearchResultSink`，不得成为 Temporal 参数、结果或普通 ref DTO。Ledger 冻结
sink 幂等键，绑定 sink id/version、organization、Study、SearchRun、attempt、operation、result
ref/object hash/plaintext hash 与 execution request hash；sink 的 durable ack 必须原样回传该键，并绑定
provider response/result-set hash、命中计数、sink commit ref 与 commit time。
sink commit time 必须同时落在 result 创建/过期窗口内且不得晚于 Ledger 当前时间；未来 ACK 必须
fail closed，不能据此生成未来 tombstone。ACK 校验使用 sink 返回后的新 Ledger 时钟，不能复用进入
对象锁或调用 sink 之前读取的旧时间。

transfer store 与未来 PostgreSQL sink 之间没有跨文件系统/数据库原子事务，此处采用 outbox/reconciliation
语义：Ledger 在进入跨 TTL 窗口前先 fsync 一个不可变 pending intent，冻结完整 lineage 摘要、结果摘要、
sink id/version 与幂等键，再提交密文并调用 sink。sink 已提交但 ack 未落盘时，重启进程只能使用 pending
intent 按冻结幂等键执行 ref-only `lookup_durable_ack`；若结果已经过期且 lookup 仍为空，必须保持 pending
并 fail closed，不能重新解密过期 payload 或伪称已经落库。ack journal 已落盘但 tombstone 未完成时，以
已经完成完整验密、验签、Provider receipt 和 ack 内容校验的不可变 journal 作为恢复信任点，不再调用
sink；tombstone marker 已落盘但 payload 尚未 unlink 时，重放相同 marker 并继续幂等清理。

bridge 与 GC 使用同一个 object-level `flock` 并在拿锁后重读状态；匹配 exact pending intent 或 exact ack
journal 的 STAGED/COMMITTED 对象即使超过 transfer TTL，也只能由 bridge/reconciler 完成最终 tombstone，
GC 不得抢先写入 TTL marker。没有 intent/ack 的普通过期 COMMITTED 对象仍由 GC 回收，不能用“永不回收
所有 COMMITTED”规避竞态。长期 lookup 为空的 stuck intent 需要后续独立 reconciler、告警与明确 retention/
人工处置策略；本 Slice 不得自动删除。这只是 fake immutable sink 的协议证明，不接 Django/PostgreSQL，
也不开放 `RESULT_INGEST`。

同一个 Search result 不得同时进入旧 receipt commit 与 verified sink。transfer store 必须在相同
object-level `flock` 内先 fsync 一个不可变 consumption owner，至少区分 `VERIFIED_SINK` 与
`LEGACY_CONFORMANCE`；owner 绑定组织、Study、SearchRun、attempt、operation、Provider 以及 result
ref/object/plaintext/lineage hash。正式 success ingest 只能认领 `VERIFIED_SINK`。旧
`LedgerEncryptedSearchTransferV1.commit_search_result` 必须由调用方显式传入 `LEGACY_CONFORMANCE`，且
receipt verifier 必须声明 no-socket、无客户侧副作用，只供 Slice 7B conformance。已有 owner 与请求 route
不一致时必须在读取、提交或删除 payload 前 fail closed；只有 owner 对应路径可以写自己的 tombstone。
consumption owner 本身也保护过期 STAGED/COMMITTED 对象，后续需由对应 route 的 reconciler 收敛，GC
不得代替 owner 静默删除。

当前 consumption route 尚未冻结进 `SearchExecutionLineageV1`，所以 owner 仍是 object lock 下的
first-consumer claim，而不是上游已签发的预路由授权。当前门禁是源码级禁止 production runtime/port/worker
引用 legacy consumer 或 `LEGACY_CONFORMANCE`，并且正式 Worker 不注册 legacy conformance Activity；只有
隔离的 Slice 7B no-socket adapter/tests 可以调用旧 commit。进入真实 production ingest 前，必须把 route
预绑定到 signed/frozen execution lineage 或等价 Admission，并继续保持 production 无 legacy 注册；在此
之前不能宣称恶意或误配置的 production 调用方在密码学上无法抢先认领。

### 5. 真实 Network 属于后续 Slice 7C

只有 Slice 7B 全部门禁通过，才允许单独评审一个 DashScope Search metadata Provider。Network 部署
必须：

- OS/容器 egress 默认拒绝，只允许冻结的 `dashscope.aliyuncs.com:443`；
- 清除 proxy 环境，不通过 Clash；
- DNS 结果只允许公网地址并在 connect 时 pin，拒绝 loopback、私网、link-local、metadata、保留地址
  及 IPv4/IPv6 编码绕过；
- TLS SNI、证书、HTTP Host 与冻结 hostname 一致；
- 禁止 redirect、Cookie、隐式重试；若未来允许 redirect，每一跳重新执行完整策略且不转发凭据；
- 请求次数、响应字节、解压大小和总时限分别有硬上限；
- Network 没有数据库凭据，也没有 Admission/transfer verifier 的签发 key。

DashScope Search 结果只属于候选线索。缺少官方企业登记、域名归属、原始来源复取和直接采购角色证据
时，只能输出 `REVIEW | INCONCLUSIVE`，不能称为真实买家或创建 Journey。

### 6. Temporal 与 PostgreSQL 的恢复职责

PostgreSQL 是 reservation、grant、attempt、transfer commit、候选安全投影和策略终态的权威；Temporal
只拥有执行顺序、Timer 与有限重试。对账器必须覆盖：

```text
RESERVED 未开始
RUNNING 无回执
staged 未 commit
commit 后 Workflow 未观察
迟到回执
TTL / GC / tombstone 竞态
```

生产 Worker 使用 namespace/task-queue ACL 与 mTLS/workload identity。Signal 只加速观察；pause、stop、
Mandate/Admission 撤销和数据库 fence 决定许可。

## Slice 7B 验收门

在 fresh PostgreSQL 与真实本地 Temporal 上必须全部通过：

1. `SET/RESET/set_config`、伪造 organization、错 role/identity/op、跨事务连接复用均不能越租户。
2. lease 回滚可重试，提交后重放、并发双消费、过期和撤销全部失败。
3. Search success 的 staging、验证、commit、tombstone 与审计可恢复且不会重复计费或重复候选。
4. Worker 强杀覆盖 reserve 前后、网络结果暂存前后和 commit 前后；Replay/对账收敛到唯一终态。
5. SourceFetch、Page、Channel、Journey、DeliveryAttempt 和客户侧写操作数量保持为零。
6. 不存在测试 key、默认密码、in-memory store 或未冻结 policy 的生产启动路径。

通过后结论只能是 `SLICE_7B_NO_SOCKET_SEARCH_SUCCESS_TRUST_BOUNDARY_ACCEPTED`。真实 Search、三轮
LIVE Shadow、30 条盲标、Canary 和发送仍需各自后续验收与授权。

## 后果

该方案增加一次性 capability、额外数据库事务、加密对象存储、独立密钥和对账复杂度，但消除了共享
角色 + 可写 GUC 的根本越租户路径，并让 Search 的每一次外部读取、结果传递和提交都具有可审计的
线性化点。若平台未来采用每租户独立数据库或云原生 workload identity，本 ADR 的 capability 接口可
保留，底层签发和验证实现可以替换。
