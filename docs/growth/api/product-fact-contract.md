# Product Fact Contract v1

Product Fact 是 Catalog 与 Growth 之间的稳定边界。TypeScript 类型位于 `packages/contracts/src/product-fact.ts`，语言无关的校验规则位于 `packages/contracts/schemas/product-fact-snapshot.v1.schema.json`。

Portfolio Autopilot 使用 `product-portfolio-contract.md` 获取轻量产品组合索引，并只为候选产品按需读取本 Contract 的完整事实快照。

## 约束

- `contract_version` 固定为 `1.0`；破坏性变更必须发布新版本。
- Snapshot 是不可变输入；Growth 保存 `snapshot_id`，不得静默修改 Catalog 事实。
- 每个 Fact 必须声明认知类型和证据 ID。
- `VERIFIED_FACT` 必须至少有一个证据 ID。
- Catalog 提供接口，Growth 是消费者；二者不能通过共享数据库传递数据。

## 本地接口

```text
Catalog: GET  /api/v1/product-fact-snapshots/{snapshot_id}
Growth:  POST /api/v1/growth/suppliers/{supplier_id}/fact-snapshots/import
```

以上业务接口在 Portfolio Autopilot Slice 1 实现消费端。假设、实验和 GrowthProgram 必须固定引用版本；Catalog 后续修改不能静默改变运行中的实验、页面或消息。
