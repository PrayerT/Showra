# LIVE Account Discovery V1

状态：`PROVIDER_CAPABILITY_ACCEPTED / PUBLIC_WEB_INGEST_ALLOWED`
日期：2026-08-08

当前 P2 总状态仍为 `P2_NOT_ACCEPTED`；生产接线、SourceVerifier、确定性准入和 UI 计划见
[`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md)。

## 1. 目的与边界

`live-search-contract-v1` 面向有发布时间的公开采购证据，缺少可信 `published_at` 时必须拒绝。企业官网、
公司介绍和公开企业档案等常青页面通常没有发布时间，但仍可用于发现待验证的企业主体。为避免静默放宽
买家证据契约，本切片新增独立边界：

```text
live-account-discovery-execution-v1
→ live-account-discovery-contract-v1
→ Search metadata candidate only
```

现有 `DashScopeWebSearchProvider.search()` 与 `live-search-contract-v1` 未修改；旧 ResultPage、receipt 和
Replay 语义保持不变。新路径只能通过显式 `discover_accounts()` 调用，并使用独立 HMAC receipt domain。

## 2. 已冻结语义

常青页面只有同时满足以下条件才进入候选层：

- URL 通过公开 HTTPS origin 安全检查，只持久化 origin，不保存路径、查询参数或原始摘要；
- 存在带公司/有限公司/股份有限公司等法定主体标识的完整企业名；
- 不包含个人姓名、邮箱、电话、微信、QQ 或其他直接联系方式；
- `published_at = null`、`expires_at = null`；无日期不是当前日期，也不从 `captured_at` 反推发布日期；
- `captured_at` 来自 ResultPage，并在 SourceRef 上冻结；
- `evidence_level = SEARCH_METADATA_HINT`；
- `buyer_signal_type_hint = UNKNOWN`；
- `official_domain_hint = null`，搜索结果域名不等于已验证企业官网归属；
- `simulation = false`，但仍不代表企业主体、产业链关系或采购需求已经验证。

若页面含有合法发布时间，应继续走旧 Buyer Evidence V1；若日期字段是冲突或无法解析的文本，则拒绝，
不能降级成“无日期常青页”。账户候选 DTO 也没有发送许可、渠道、Journey 或资格结论字段，额外字段会被
关闭式校验拒绝。

## 3. 真实只读探针

2026-08-08 使用正式 DashScope 接口对粉末冶金齿轮/内外转子与电动工具/工业泵应用执行一次只读探针：

```text
raw_hit_count       = 6
accepted_candidates = 4
rejected            = 2（缺少完整企业主体）
receipt_verified    = true
```

4 条候选均为 `published_at=null + SEARCH_METADATA_HINT + UNKNOWN`。来源为公开目录/百科类域名，不是已验证
官网；候选公司也偏粉末冶金供应商，尚未证明是目标产品的直接采购方。因此 Pilot 最多展示为：

> 真实候选发现，待主体与产业链验证。

不得展示为真实买家、采购意向、直接客户、可触达企业或发送对象。

## 4. 正式接入清单

本轮不采用绕过加密 transfer/verified sink 的 direct-service shortcut。要把候选正式写入 PostgreSQL，
后续必须作为一个完整生产接入切片完成：

1. `market_research/models.py`、`market_research/services.py`：为 `SearchAttempt` 冻结显式 operation/
   execution contract discriminator；V1 与 Account Discovery V1 分支都必须精确回放。
2. `providers/registry.py`：sealed/pinned registry 显式暴露 `discover_accounts()`，调用前后校验 capability hash
   与独立 receipt。
3. `growth_runtime/live_shadow_encrypted_transfer.py`：execution/result payload 使用关闭式版本判别联合，冻结
   consumption route，不能让同一 attempt 在 Buyer Evidence 与 Account Discovery 间切换。
4. verified result sink、intent、ack 与 reconciler：识别新 contract/version/receipt domain，继续保证唯一
   consumption owner、计费幂等和 tombstone 恢复。
5. `SearchPageReceipt` 与 `SearchCandidateObservation`：按顶层 contract version 解析；复用现有 nullable
   `published_at/expires_at` 列，但 Account Discovery 分支必须强制 `UNKNOWN`、完整企业名和 metadata-only。
6. 新增 PostgreSQL migration：数据库触发器保留旧 V1 exact branch，并为新版本增加 exact schema/title/
   nullable time/signal/source checks，不能用宽松的 `OR published_at IS NULL` 修改旧分支。
7. Temporal Network Activity/Worker：operation kind 必须来自冻结 lineage，不由 Worker 或 Provider 临时选择。
8. 验收：历史 V1 Replay、跨版本 receipt 负向、双消费、post-commit crash、租户隔离、PostgreSQL trigger、
   Worker 强杀恢复与零 Journey/零 DeliveryAttempt。

预计完整三 Worker 代码接线 `8～12` 个有效开发小时，PostgreSQL、Replay 和恢复验证另需 `2～3` 小时。
从 2026-08-19 起，公开企业信息可先走已准入的只读 Provider 路径；这些工作转为生产加固，不再关闭
production ingest。

## 5. 当前验证

```text
Ruff: passed
Contract + Provider + legacy V1 targeted tests: 151 passed
Real DashScope read-only probe: HTTP 200, receipt verified
```
