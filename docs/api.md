# Showra API 约定

基础路径为 `/api/v1`。JSON 字段使用 `snake_case`，时间使用带时区的 ISO 8601，ID 使用 UUID。

## 通用要求

- 创建类请求必须携带 `Idempotency-Key`；相同租户、路由和 Key 返回首次请求结果。
- 认证后的组织来自服务端成员关系，不信任请求体中的 `organization_id`。
- 错误体统一包含 `code`、`message`、`details` 和 `trace_id`。
- 异步操作返回 `202 Accepted` 与 `job_id`；客户端可查询任务或订阅状态推送。
- 列表使用游标分页。公开接口和上传签名接口单独限流。

## 首期路由

PRD 第 17 节定义完整路由。Milestone 1 首先交付健康检查、当前用户、组织、采集会话、产品、任务查询和 Mock 模型网关的内部契约，随后按纵向闭环逐步开放其余 API。

当前已实现：

- `POST /api/v1/auth/login`、`POST /api/v1/auth/refresh` 和 `GET /api/v1/me`
- `GET|POST /api/v1/organizations`、`GET|PATCH /api/v1/organizations/{id}`
- `GET|POST /api/v1/capture-sessions`、`GET /api/v1/capture-sessions/{id}`
- `POST /api/v1/capture-sessions/{id}/media/presign`
- `POST /api/v1/capture-sessions/{id}/media/complete`
- `POST /api/v1/capture-sessions/{id}/finalize`
- `GET /api/v1/products`、`GET /api/v1/products/{id}`
- `GET|POST /api/v1/categories`、`GET|PATCH /api/v1/categories/{id}`
- `GET|POST /api/v1/categories/{id}/attributes`
- `PATCH /api/v1/categories/{id}/attributes/{attribute_definition_id}`
- `GET|POST /api/v1/attribute-definitions`
- `GET|PATCH /api/v1/products/table-schema`
- `GET /api/v1/products/{id}/schema-state`
- `POST /api/v1/products/{id}/classify`
- `GET|POST /api/v1/products/{id}/variants`
- `GET /api/v1/jobs/{id}`
- `GET|POST /api/v1/integrations`
- `GET|PATCH /api/v1/integrations/{id}`
- `POST /api/v1/integrations/{id}/test`、`POST /api/v1/integrations/{id}/activate`
- `POST /api/v1/integrations/{id}/sync`、`GET|PATCH /api/v1/integrations/{id}/schedule`
- `GET /api/v1/integrations/{id}/warehouses`
- `GET|POST /api/v1/integrations/{id}/sku-mappings`
- `GET /api/v1/integrations/{id}/inventory-snapshots`
- `POST /api/v1/integrations/{id}/inventory/import`
- `POST /api/v1/integrations/{id}/products/import`
- `GET /api/v1/integrations/{id}/sync-runs`
- `GET /api/v1/integrations/{id}/mapping-errors`
- `GET /api/v1/integrations/{id}/webhook-events`
- `POST /api/v1/public/integrations/webhooks/{id}`
- `GET|PATCH /api/v1/inventory-display-policy`
- `GET|POST /api/v1/inventory-alert-rules`、`PATCH /api/v1/inventory-alert-rules/{id}`
- `GET /api/v1/inventory-alerts`、`POST /api/v1/inventory-alerts/{id}/acknowledge`
- `PATCH /api/v1/pages/{page_id}/links/{link_id}`
- `GET /api/v1/dashboard/attribution`
- `GET /api/v1/dashboard/attribution/details`
- `GET /api/v1/dashboard/attribution/export`
- `GET /api/v1/approvals`
- `GET /api/v1/orders`、`GET /api/v1/orders/{order_id}`
- `POST /api/v1/quotes/{quote_id}/withdraw|revise`
- `POST /api/v1/transactions/webhooks/{provider}`
- `GET /api/v1/products/export.csv`

库存接口只接受外部系统快照，不提供库存数量的人工编辑或回写接口。每条快照包含 `source_updated_at` 和 `synced_at`；页面对陈旧数据的处理由企业库存展示策略决定。CSV 导入采用全量预校验和事务写入，任一行失败时不会保存部分结果。

WMS/ERP 连接把凭据写入独立 SecretStore，连接 API 只返回 `credentials_configured`，不返回凭据、密钥引用或明文。`fixture_wms` 是可重复验证的完整适配器，支持健康检查、仓库/库位发现和 cursor 增量库存拉取；映射推送、库存导出和订阅能力明确标记为不支持。手工与定时同步共用同步运行历史、指数退避重试和 cursor；相同或更旧的 `source_updated_at` 不会覆盖已有快照，数字 cursor 不会回退。

库存 webhook 使用以下请求头：`X-Showra-Timestamp`、`X-Showra-Event-ID` 和 `X-Showra-Signature: sha256=<hex>`。签名正文为 `{timestamp}.{raw_body}`，使用连接凭据中的 `webhook_secret` 做 HMAC-SHA256。时间戳重放窗口为 5 分钟；同 event id 与同 payload 返回 `DUPLICATE`，同 id 不同 payload 返回 `EVENT_ID_CONFLICT`，过期与乱序事件记录为 `EXPIRED` 或 `OUT_OF_ORDER`。事件 inbox 与同步 run 可审计查询。

库存告警支持低库存、连接失败和数据陈旧。告警按规则及库存位置去重，仅在首次打开或恢复后再次打开时通知；可确认处理，并保留确认人、确认时间、恢复状态和恢复时间。

告警可由 OWNER/ADMIN 通过 `POST /api/v1/inventory-alerts/{id}/assign` 指派给当前企业的有效成员。负责人即使不是库存管理角色，也只能读取分配给自己的告警并执行 acknowledge；指派人、时间和审计记录均保留。

专属页公开素材只接受 `X-Page-Access-Token` 签名 grant。素材 URL 不接受 `share_token` 或 query access token，避免凭据进入 URL、日志与 referrer；公开目录素材继续按已发布目录白名单开放。

## 来源归因口径

Inquiry 和 BuyerSession 在创建时分别冻结 `source`、`campaign`、负责人 ID/标签、分享链接 ID、页面 ID/名称及快照时间。归因汇总、明细和导出只读取冻结快照；以后编辑或删除分享链接、修改页面名称、调整链接负责人，都不会改写历史归因。数据迁移会按当时仍可关联的 ShareLink/Page 合理回填历史记录。无分享链接和来源明确为 `DIRECT` 的链接都归入 `DIRECT`。

BuyerSession 的身份不是简单的 `page + anonymous_id`：同一浏览器访问同一页面的两个销售链接会按 `page + anonymous_id + link/direct context` 建立两个独立会话；无链接直访使用稳定的 `DIRECT` context。TrackingEvent 的 `event_id` 在租户内唯一，同一事件重放不会重复计数，不同租户可安全使用相同事件 ID。

三个接口接受相同筛选参数：`from`、`to`、`source`、`campaign`、`page_id`、`owner_id`、`link_id`、`group_by=date|source|page|owner|campaign|link`、`group_key`、`currency`、`metric_mode=period|cohort` 和 `observation_window_days`。默认模式为 `cohort`，默认观察窗口为 90 天；期间经营页面应显式传 `metric_mode=period`。点击分组行下钻时必须原样发送该行 `key` 为 `group_key`；`unassigned` 会精确筛选冻结维度为空的记录，不等于“取消筛选”。点击某币种成交额时必须传 `currency=USD` 这类三位币种码，避免混入其他币种。

- `period`：新增询价按 `created_at`，成交按 `closed_at`，成交额按 accepted QuoteVersion 的 `buyer_decided_at` 分别落入所选期间，不计算跨批次转化率。
- `cohort`：只取所选期间创建的询价；固定 cutoff 是所选结束日次日 00:00 加 `observation_window_days`，成交必须满足 `status=WON` 且 `closed_at < cutoff`，接受报价必须满足 `buyer_decided_at < cutoff`。转化判断不读取“当前是 WON 但没有窗口内 closed_at”的状态，因此窗口外成交不会让历史 cohort 漂移。

汇总保留原有 `totals` 询价口径，并新增顶层 `access_funnel`：`attributed_sessions` 按会话 `first_seen_at`，`page_views`、`product_views`、`cart_adds` 按去重事件 `occurred_at` 入账；每个分组 row 也提供这四个字段。访问漏斗是期间事实，在 `period` 与 `cohort` 页面都按所选日期范围计算，不随 cohort 观察窗口漂移。

明细和 CSV 必须提供 `metric=attributed_sessions|page_views|product_views|cart_adds|created_inquiries|won_closed|accepted_revenue`。访问明细返回 BuyerSession 冻结 attribution；事件指标额外返回 tracking event ID、租户内事件 UUID、类型和产品 ID。询价明细逐行返回关联 Inquiry；成交额行同时返回权威 accepted QuoteVersion 的 ID、报价号、版本、币种、冻结金额、接受时间和快照哈希。CSV 与明细复用完全相同的租户、日期、归因和 metric 查询，不另算一套口径；响应使用 UTF-8 BOM，便于工厂常用表格软件直接打开。

## 报价、收款与履约状态机

已发送报价不能由销售直接新建 V2。OWNER/ADMIN 必须携带 `Idempotency-Key` 先调用 `POST /api/v1/quotes/{quote_id}/withdraw` 撤回并作废旧买家链接，再调用 `POST /api/v1/quotes/{quote_id}/revise` 创建新草稿。历史版本和 PDF 快照保持冻结；已接受报价永久禁止撤回或修订。正式报价 PDF 使用 Unicode CID 字体，支持中文、多页表格重复表头和页码，冻结后复用原文件及 SHA-256，不重新生成。

Webhook 以数据库行锁和状态比较更新合同、支付、订单、物流。响应给出 `classification`、`retryable` 和 `attempt_count`：仅已成功处理的同 event ID/同 payload 返回 `DUPLICATE`；失败事件允许以相同 payload 安全重试；同 event ID/不同 payload 返回 409。旧 `occurred_at`、状态倒退和非法跨级作为 ignored evidence 保留，不覆盖现状；支付只有从 `SUCCEEDED` 才能退款，物流严格按 `CREATED -> PICKED_UP -> IN_TRANSIT -> DELIVERED` 前进。

CRM stage 只接受 `QUOTE_SENT -> ACCEPTED -> PAID -> CREATED -> PICKED_UP -> IN_TRANSIT -> DELIVERED` 的单调前进，手工同步可传带时区的 `occurred_at`，响应返回 `classification`。Webhook 与手工同步都不能把 `DELIVERED` 等阶段倒退。eSign、payment、carrier、CRM 的所有 `IGNORED_OLD_EVENT`、`IGNORED_INVALID_TRANSITION`、`IGNORED_NO_CHANGE` 统一写入 `STATUS_UPDATE_IGNORED` 时间线证据，包含 provider、event ID、当前/请求状态、来源时间、external ID 和 `downstream_triggered=false`。

OWNER/ADMIN 使用 `GET /api/v1/approvals` 查看全局待审批；履约人员通过 `GET /api/v1/orders` 与 `GET /api/v1/orders/{order_id}` 查看订单。QuoteVersion 响应内嵌 contract、payments、order/shipments 和 orchestration steps。人工物流推进同样写入时间线、审计记录并触发幂等 CRM 同步。

## 海外渠道 Sandbox

当前只交付一个可完整运行的 `mock_channel`，不是生产平台直连，也没有注册空壳 provider。接口包括：

- `GET|POST /api/v1/channel-connections`
- `GET|PATCH /api/v1/channel-connections/{id}`
- `POST /api/v1/channel-connections/{id}/test|activate|pause`
- `POST /api/v1/channel-publications/validate|publish|update|unpublish`
- `GET /api/v1/channel-publications`、`GET /api/v1/channel-publications/{id}`
- `GET /api/v1/channel-publication-runs/{id}`
- `GET /api/v1/channel-connections/{id}/callbacks`
- `POST /api/v1/public/channel-callbacks/{connection_id}`
- `GET /api/v1/channel-publications/feed.csv?page_id=...&language=...`

渠道凭据通过 `credentials` 写入共用 SecretStore；响应只返回 `credentials_configured`，不返回明文或 `secret_ref`。OWNER/ADMIN 可管理连接及发布、更新、撤回；EDITOR 只能读取和 validate。创建连接及发布副作用请求必须提供 `Idempotency-Key`。

发布只允许带 `public_slug` 的已发布 `PUBLIC_CATALOG`。每个商品必须为 ACTIVE、目标语言译文为 PUBLISHED、基础公开名称和描述已确认，并至少有一张 PUBLIC 且非 FAILED 的图片。渠道连接必须配置绝对 `public_origin`，输出的图片 URL 不会引用需要 header grant 的专属页资产。校验失败会逐商品返回 `product_id`、`field`、错误码及 `fix_url`。编辑已发布译文会将译文退回 DRAFT，并把已有 publication/item 标记为 OUTDATED；重新审核、发布译文后才能执行渠道 update。

`mock_channel` 支持确定性 external ID、字段拒绝、429 重试、普通失败和 REVIEW_PENDING。签名 callback 与库存 webhook 使用相同三请求头和 HMAC-SHA256 规则；同 event id 同 payload 为 DUPLICATE，不同 payload 为 EVENT_ID_CONFLICT，payload `occurred_at` 超出五分钟为 EXPIRED，早于最近 callback 为 OUT_OF_ORDER。发布运行、版本、内容哈希、操作者、回调 inbox 和审计日志均可追溯。

Feed CSV 是无需外部账号的明确 fallback，响应头 `X-Showra-Feed-Type: FALLBACK_CSV_NOT_DIRECT_CONNECTION`，不得在界面或文档中标注为“已连接渠道”。

公开买家页面和 SEO 只消费 `ProductLocalization.status=PUBLISHED`；APPROVED 仍是内部审核态，不得提前公开。机器翻译成功后工作流状态保持 DRAFT，同时 `generation_status=NEEDS_REVIEW`；生成失败为 `generation_status=FAILED` 并记录错误码和失败时间，不覆盖仍在公开的旧 PUBLISHED 内容。`GET /api/v1/products/{id}/localizations/coverage?languages=zh-CN,en` 返回统一的 `required/published/missing/items`。默认语言以已确认基础名称和描述为权威内容，非默认语言必须有字段完整的 PUBLISHED localization。

`POST /api/v1/products/localizations/batch` 可传 `provider_key=fixture_translation`，以及按语言指定的 `fixture_behaviors`（`success`、`partial_failure`、`timeout`、`failure`、`low_quality`）和 `glossary`。Fixture 翻译器确定性应用术语表并保护品牌、型号、标准与单位；localization 保存术语来源、保护规则和生成状态。失败任务可用新的 Idempotency-Key 从同一页面重新触发。approve/publish 都会在后端强制校验 name、description、selling_points；页面 publish 对非默认语言要求所有可见产品达到 PUBLISHED n/n，并逐商品返回修复入口。

## Fixture WMS 演示控制

仅 OWNER/ADMIN 且连接的 `provider_key=fixture_wms` 时，可调用 `POST /api/v1/integrations/{id}/fixture/events`。该接口不会对生产 provider 开放，并复用公开 webhook 签名验证之后的同一 inbox/run ingestion 服务。

Fixture WMS 的有效凭据 token 固定为 `showra-sandbox-token`，仅用于本地/Sandbox，填写后由 SecretStore 保存且 API 永不回显。没有显式 fixture_inventory 时首次 pull 确定生成 `FIX-001` 至 `FIX-100` 共 100 个 SKU，分布在 4 个仓库；`selected_warehouse_ids` 会真实过滤 pull，变更选仓会重置 cursor。SKU 数据可用于同时演示成功映射和缺映射错误。

支持场景：`update`（库存更新）、`duplicate`、`out_of_order`、`bad_signature`、`rate_limited`、`timeout`、`provider_down`、`stale` 和 `recover`。库存场景可传 `inventory` 或 `update` 对象/列表，以及可选 `event_id`、`occurred_at`；页面可用它演示 100→8、恢复→20、重复/乱序、401、429、超时和连接故障恢复。`bad_signature` 保存无原文的 REJECTED inbox；429/timeout 保存失败 run 与审计 evidence。`stale` 是唯一允许的受审计 Fixture 时间快进：只把该连接已有快照时间移动到展示策略阈值之前并触发告警，响应返回 source/evaluated 时间；recover 仍通过 webhook inbox/run 写入新鲜源时间。生产 provider 和公开 webhook 不允许这种 Fixture 操作。

Integration 与 Channel config 都递归拦截 token、client_secret、auth_token、webhook_secret、private_key、各种 `*_secret/*_password/*_token` 等常见敏感键；凭据必须写入 `credentials`。对于历史遗留错误配置，GET 会递归移除敏感键，避免继续泄露。

## 3D 与渠道套图 Fixture 验收

3D 生成先调用 `GET /api/v1/products/{product_id}/generate/3d/preflight` 或 `.../3d-high-quality/preflight`，可选 `provider_key=default|fixture_3d`。响应包含角度证据、未标注素材、缺失角度、补拍入口、实际 provider/配置状态、费用估算区间、预计耗时及付费边界。default/付费 provider 会从 `Asset.source_asset_ids` 追溯 `CaptureMedia.metadata.capture_angle` 并按不同视角去重；同一角度的多张图片不能冒充多视角。`fixture_3d` 为兼容本地演示，明确使用上传顺序模拟缺失标签，并在响应及任务输入中标记 `fixture_sequence_simulation`、`angle_evidence` 和 `unlabeled`。

`POST /api/v1/products/{product_id}/generate/3d|3d-high-quality` 必须提供 `Idempotency-Key` 和 `cost_confirmed=true`，否则不会创建任务。Fixture 场景为 `success`、`timeout`、`failure`、`corrupt`、`oversize`、`wrong_product`。任务返回 `progress`、`progress_message`、`provider_task_id`、`failure_type` 和 `retryable`。成功 GLB 仍为 PRIVATE；通过 `POST /api/v1/products/{product_id}/assets/{asset_id}/3d-review` 提交 geometry、texture、scale、orientation、product_match 五项人工检查，全部通过后仍须单独调用 visibility 接口才会公开。自动判定错品不能被人工覆盖。当前端到端验收只保证本地 `fixture_3d`，Tripo 属于需另行配置和计费的边界。

渠道套图使用 `POST /api/v1/products/{product_id}/asset-packs`，固定模板 `OVERSEAS_BASIC_V1` 从同租户、同产品、非 FAILED 且可读取的真实图片确定性裁切出 1:1（1200×1200）、4:5（1200×1500）、16:9（1600×900）。模板不会添加认证、性能、价格或配件文案，并标记为“规则模板生成（非 AI）”。所有衍生 Asset 都保持 PRIVATE。单项可调用 `/asset-packs/{pack_id}/items/{item_id}/retry` 重试一次；重试会创建新版本资产并保留旧文件，不覆盖原件。逐项通过 `/approve` 审批，文件名、安全区和真实尺寸均校验；三项全部 APPROVED 后才能从 `/asset-packs/{pack_id}/download` 下载 ZIP。

库存 CSV 模板位于 [`docs/templates/inventory-import-template.csv`](templates/inventory-import-template.csv)。`external_sku_id` 与 `sku` 至少填写一个；数量不得为负数，`available_quantity` 和 `reserved_quantity` 不得大于 `on_hand_quantity`；`source_updated_at` 必须是带时区的 ISO 8601 时间。

商品 CSV 模板位于 [`docs/templates/product-import-template.csv`](templates/product-import-template.csv)。同一 SPU 的多行使用相同 `external_product_id`、`product_id` 或 `model_number` 分组，每行对应一个 SKU。`product_attributes_json` 与 `variant_attributes_json` 使用 JSON 对象保存动态属性。

商品导入支持 `dry_run=true` 预检和三种冲突策略：

- `FILL_MISSING`：默认策略，只补充缺失值；
- `OVERWRITE_IMPORTED`：仅覆盖此前由外部文件导入且未被用户修改的值；
- `CREATE_ONLY`：只允许创建新 SPU、SKU 和映射。

三种策略均不会覆盖来源为 `confirmed`、`observed` 或 `declared` 的商品事实。正式商品导入和库存导入都会写入同步运行记录，可通过 `sync-runs` 查询成功、失败、行数与结果摘要。

除组织创建外，租户接口必须携带 `X-Organization-ID`。服务端使用当前认证用户的有效成员关系解析组织，查询不会直接采用请求体中的组织 ID。

本地开发存储会返回 15 分钟有效的 `/api/v1/local-uploads/{token}` PUT 地址；该地址只用于开发。OSS Provider 接入后保持相同 presign 响应契约。

图片预签名请求可通过 `capture_angle` 传递 `FRONT`、`LEFT`、`RIGHT`、`BACK`、`NAMEPLATE`、`DETAIL` 或 `PACKAGING`。服务端将角度、上传完成状态和真实质量检测结果保存在素材元数据中，客户端刷新后可恢复采集进度。本地上传采用流式写盘，并在流式读取过程中执行 `SHOWRA_MAX_UPLOAD_BYTES` 限制。

## 事实字段

所有事实字段使用相同封装：

```json
{
  "value": "FL-200",
  "source_type": "observed",
  "evidence_ids": ["evidence-uuid"],
  "confidence": 0.96,
  "confirmation_status": "unconfirmed"
}
```

用户确认不会删除原来源；确认操作新增审计记录，并将 `confirmation_status` 更新为 `confirmed`。

## 动态属性与分类模板

动态属性不对应数据库物理列。`AttributeDefinition` 定义稳定的属性身份、作用域、数据类型、标准单位和别名；`CategoryAttribute` 将属性绑定到分类模板；商品和 SKU 分别保存稀疏属性值。

`GET /products/table-schema?category_id=...` 返回当前分类的有效动态列和模板版本。跨分类查询不自动返回所有动态列。客户端可通过 `PATCH /products/table-schema` 保存当前用户的列显示、顺序、宽度和冻结设置。

分类模板增加或停用属性后会升级 `schema_version`，并返回 `backfill_job_id` 与 `affected_product_count`。旧商品通过 Celery 异步适配，单元格状态为 `PROCESSING`、`PRESENT`、`MISSING`、`NOT_APPLICABLE` 或 `FAILED`。模板升级不阻塞新商品采集。

新增 SKU 时，`attributes` 使用以下结构：

```json
{
  "sku": "TS-1-BLUE-L",
  "attributes": [
    {"key": "color", "display_name": "颜色", "value": "蓝色"},
    {"key": "size", "display_name": "尺码", "value": "L"}
  ]
}
```

首次出现的 SKU 属性会成为分类的 VARIANT 属性并触发旧 SKU 适配。同义属性会优先匹配已有定义。
