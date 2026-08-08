# Product Portfolio Contract v1（实施基线）

Product Portfolio Contract 是 Catalog 与 Growth 之间的产品组合读取与变更事件边界。Catalog 是事实真源，Growth 只维护 `PortfolioReadModel`。

本基线由以下共享 Schema 定义；Catalog 与 Growth 必须分别通过生产者/消费者 conformance test 后才可
标记为冻结：

```text
catalog-portfolio-index.v1.schema.json
catalog-product-snapshot.v1.schema.json
catalog-product-evidence.v1.schema.json
catalog-product-event.v1.schema.json
simulation-portfolio-manifest.v1.schema.json
simulation-product-override.v1.schema.json
```

## 目标

- 使用分页轻量索引扫描全部获准产品；首个 SINTERA DRY_RUN 必须覆盖冻结的 50 个唯一产品且不加载
  全部图片和文档；
- 仅为候选产品按需加载完整 ProductSnapshot 与证据；
- 通过幂等、可排序事件更新 Growth 只读投影；
- 支持事件丢失后的 API 对账；
- 保证运行中的实验和项目引用不可变快照。

## 版本化 API

v1 路径：

```text
GET /api/v1/catalog/product-snapshots
GET /api/v1/catalog/product-snapshots/{snapshot_id}
GET /api/v1/catalog/product-snapshots/{snapshot_id}/evidence
GET /api/v1/catalog/product-events?after={event_cursor}
```

列表支持：

```text
status
cursor
limit
```

组织归属来自服务令牌，不接受查询参数或客户端自报的 `X-Organization-ID`。首个请求不带 cursor；响应
返回当前 `portfolio_cursor` 和 opaque `next_cursor`。`next_cursor` 必须绑定同一组合修订与排序位置；
翻页期间组合变化时返回 `409 CATALOG_PORTFOLIO_CURSOR_STALE`，Growth 丢弃本轮未提交页并从第一页
重新对账，不能拼接两个修订。

## 轻量产品索引

```json
{
  "contract_version": "1.0",
  "catalog_organization_id": "uuid",
  "portfolio_cursor": "sha256:...",
  "indexed_product_count": 50,
  "products": [
    {
      "product_id": "uuid",
      "snapshot_id": "uuid",
      "snapshot_version": 7,
      "sequence": 42,
      "name": "粉末冶金齿轮",
      "category": "powder_metallurgy_component",
      "status": "PUBLISHED",
      "claim_summary": {
        "approved_count": 12,
        "critical_unknown_count": 1
      },
      "commercial_summary": {
        "allowed_regions": ["CN"],
        "moq": 1000,
        "lead_time_days": 30,
        "constraints_known": true
      },
      "capacity_status": "AVAILABLE",
      "certification_summary": [],
      "asset_summary": {
        "public_qa_passed_image_count": 2,
        "original_image_count": 1,
        "page_payload_ready": true
      },
      "content_hash": "sha256:...",
      "updated_at": "2026-08-05T00:00:00Z"
    }
  ],
  "next_cursor": null,
  "generated_at": "2026-08-06T00:00:00Z"
}
```

轻量索引不包含原始图片、完整文档正文或全部 EvidenceObject。

## 完整 ProductSnapshot

沿用 `product-fact-contract.md` 的事实分级和证据规则，并补充：

```text
catalog_product_id
snapshot_version
publication_status
applications
technical_constraints
commercial_constraints
capacity_snapshot
certification_snapshot
approved_claims
evidence_refs
content_hash
```

Catalog 中没有独立批准 Claim 的旧数据不得被自动升级：确认但无 Evidence 的字段在 v1 快照中表达为
`UNKNOWN`，`approved_claims=[]`。只有携带可追溯 Evidence 且明确批准为 `OUTBOUND` 的 Claim 才能进入
`approved_claims`。

## 规范化 JSON 与哈希

所有对外哈希均使用 `sha256:<64 lowercase hex>`。规范化编码规则为：

```text
UTF-8
对象 key 按 Unicode code point 排序
数组顺序保留
ensure_ascii=false
separators=(",", ":")
禁止 NaN/Infinity；时间先序列化为 UTC RFC 3339 字符串
```

`ProductSnapshot.content_hash` 对完整、已持久化的 v1 响应移除顶层 `content_hash` 后计算，因此包含
固定的 `snapshot_id/snapshot_version/sequence/created_at`。Catalog 可以保存不出域的
`material_hash` 判断业务内容是否变化；`material_hash` 不是 Contract 字段，Growth 不读取它。

`portfolio_cursor` 是按 `product_id` 稳定排序后的全量轻索引修订哈希；`next_cursor` 是绑定该修订与
翻页位置的 opaque token，不等同于 `portfolio_cursor`。Growth 在 HTTP ingress 对每个完整快照重新
计算 `content_hash`，并同时比对索引与 Scenario manifest 声明值，不能只信任响应自报字段。若需要把
该校验证据持久化，必须同时冻结去掉顶层 `content_hash` 后的 canonical JSON bytes；不能在 PostgreSQL
`jsonb` reload 后尝试复现原 hash，因为 `jsonb` 会改写 `-0.0` 和指数等合法 JSON 数字词法。

## 事件类型

```text
PRODUCT_PUBLISHED
PRODUCT_UPDATED
PRODUCT_ARCHIVED
PRODUCT_CAPACITY_CHANGED
PRODUCT_CERTIFICATION_CHANGED
```

统一 Envelope：

```json
{
  "contract_version": "1.0",
  "event_id": "uuid",
  "event_cursor": 1234,
  "event_type": "PRODUCT_UPDATED",
  "organization_id": "uuid",
  "product_id": "uuid",
  "snapshot_id": "uuid",
  "snapshot_version": 7,
  "sequence": 42,
  "occurred_at": "2026-08-05T00:00:00Z",
  "changed_fields": ["commercial_constraints"],
  "payload": {}
}
```

## 消费约束

- Growth 使用 `event_id` 幂等。
- 同一产品只接受大于已处理 `sequence` 的事件。
- 检测到序列缺口时标记待对账并调用 API，不猜测缺失状态。
- 重复事件返回成功，不重复产生副作用。
- 事件消费失败进入有限重试和死信/人工恢复流程。
- 定期全量对账校验产品 ID、快照版本和内容哈希。
- Growth 加载完整 ProductSnapshot 时必须从规范化内容重新计算 hash，并与轻量索引/Scenario manifest
  对应 item 的 `content_hash` 比较；不能信任对象自报 hash。任一不符失败关闭并停止该批评估。
- 分页扫描保存稳定 cursor；TeamRun 暂停、恢复或重试后不得重复或遗漏产品。
- 产品归档后不创建新假设或执行批次。
- 产能或认证变化触发相关 Experiment/Program 复核，不静默修改历史快照。

同一 `event_id` 与相同 payload hash 重放视为幂等；同一 event ID 不同 payload、同一产品相同 sequence
但不同 snapshot/hash 均进入冲突/对账，不任选一个覆盖。收到 `sequence <= current` 的旧事件不回退
投影；收到 `sequence > current + 1` 只登记缺口并触发全量对账，不猜测缺失状态。

## Growth Pre-Mandate readiness API

Growth control-plane 可以显式要求对 1～50 个真实 Catalog 产品做一次只读准备度物化：

```text
POST /api/v1/growth/portfolio/readiness-materializations
GET  /api/v1/growth/portfolio/readiness-materializations/{run_id}
```

POST 要求当前 Supplier 组织的 `ORG_ADMIN | OPERATOR`、`X-Organization-ID` 和
`Idempotency-Key`。请求体为：

```json
{
  "product_ids": ["uuid"],
  "allowed_regions": ["CN-JS"]
}
```

服务执行全量 reconcile、event drain、冻结 reservation、按需获取完整 ProductSnapshot、二次 event
drain，并在最终事务中用数据库时间重新计算 `STRICT_V2`。PostgreSQL 在 run 的 BEFORE trigger 中接管
每次 generation 的 `started_at`；最终事务再次验证 reservation 与当前操作权限，并把 `evaluated_at`
冻结为数据库时钟，同时记录仅供数据库完整性校验的事务 fence。PortfolioSnapshot、全部 gate/assessment
子账本与 `COMPLETED` 只能在这个同一事务中写入；冻结后提交、再拆到后续事务继续的路径必须失败关闭。
事务 ID 不属于领域血缘，也不通过 API 或审计原文暴露。第一次完成返回 `201`；同 key、同 request
精确重放返回同一 run 的 `200`；同 key 不同 request、执行中、reservation stale 分别失败为 `409`；
Catalog 边界或配置不可用返回 `503`。GET 与 POST 都按组织隔离，不返回原始 Catalog payload、canonical
TEXT 或 Evidence 正文，只返回 run、hash、计数、assessment 和有序 gate 摘要。

响应始终显式包含以下安全语义：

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

`READY` 不能直接创建或替代 Mandate、正式 PortfolioSnapshot/ProductPromotionAssessment、Hypothesis、
Study、Experiment、TeamRun 或 Delivery。完成点按
`Catalog link → sync state → product projections → readiness run → organization → membership` 加锁；若
操作者被撤权或组织被停用，完成失败并安全终结 run，不发布部分 assessment。

## Scenario 与 Simulation Override

Scenario manifest 固定 Catalog 组织、组合修订以及每个产品的 ID、Snapshot ID/version/hash。SINTERA
Slice 2 服务规则额外要求恰好 50 个 product/snapshot/ordinal 均唯一的 item；该数量是场景规则，不是
通用 JSON Schema 的全局限制。

Simulation Override 只能在 DRY_RUN/SANDBOX 补充版本化的批准 Claim、应用、技术/商业边界、产能、
认证适用范围和 CTA。其 Schema 故意不提供产品名称、型号、类别或 Catalog ID 的替换字段；因此不能
把粉末冶金零件伪装成工业铁粉，也不能反写 Catalog 或被 LIVE 读取。

## 安全边界

- Growth 不能通过该 Contract 修改 Catalog。
- Contract 不暴露 Catalog 内部 ORM、存储 URI 密钥或未授权原始文档。
- 所有读取按组织鉴权；Growth 不信任客户端传入的组织归属。
- 服务身份使用短期签名 Bearer token（JWT 或具备等价签名、过期和 claim 校验的格式），固定
  audience、`catalog.portfolio.read` scope 和 `catalog_organization_id` claim；令牌不能调用 Catalog
  写接口，日志不得记录令牌。
- 破坏性变更发布新 Contract 版本，旧实验和项目仍能解析其引用版本。
