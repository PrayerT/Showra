# Product Portfolio Contract v1（草案）

Product Portfolio Contract 是 Catalog 与 Growth 之间的产品组合读取与变更事件边界。Catalog 是事实真源，Growth 只维护 `PortfolioReadModel`。

## 目标

- 使用轻量索引扫描 3～5 个或更多产品，不加载全部图片和文档；
- 仅为候选产品按需加载完整 ProductSnapshot 与证据；
- 通过幂等、可排序事件更新 Growth 只读投影；
- 支持事件丢失后的 API 对账；
- 保证运行中的实验和项目引用不可变快照。

## 版本化 API

最终路径在 Catalog 实现前冻结，能力草案：

```text
GET /api/v1/catalog/product-snapshots
GET /api/v1/catalog/product-snapshots/{snapshot_id}
GET /api/v1/catalog/product-snapshots/{snapshot_id}/evidence
```

列表建议支持：

```text
organization_id
status
updated_after
cursor
limit
```

## 轻量产品索引

```json
{
  "contract_version": "1.0",
  "portfolio_cursor": "opaque-cursor",
  "products": [
    {
      "product_id": "uuid",
      "snapshot_id": "uuid",
      "snapshot_version": 7,
      "name": "粉末冶金齿轮",
      "category": "powder_metallurgy_component",
      "status": "PUBLISHED",
      "claim_summary": {
        "approved_count": 12,
        "critical_unknown_count": 1
      },
      "commercial_summary": {
        "allowed_regions": ["CN"],
        "moq": 1000
      },
      "capacity_status": "AVAILABLE",
      "certification_summary": [],
      "content_hash": "sha256:...",
      "updated_at": "2026-08-05T00:00:00Z"
    }
  ],
  "next_cursor": null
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
- 产品归档后不创建新假设或执行批次。
- 产能或认证变化触发相关 Experiment/Program 复核，不静默修改历史快照。

## 安全边界

- Growth 不能通过该 Contract 修改 Catalog。
- Contract 不暴露 Catalog 内部 ORM、存储 URI 密钥或未授权原始文档。
- 所有读取按组织鉴权；Growth 不信任客户端传入的组织归属。
- 破坏性变更发布新 Contract 版本，旧实验和项目仍能解析其引用版本。
