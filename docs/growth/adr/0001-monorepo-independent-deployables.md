# ADR-0001：Monorepo 内的独立部署单元

- 状态：已接受
- 日期：2026-08-05

## 背景

Showra Catalog 已包含移动采集、供应商后台、买家展厅与 Catalog API。Showra Growth 需要频繁调试 Product Fact 接口，并共享工程上下文、基础 UI 和本地基础设施；同时，Growth 的领域模型、部署节奏和合规边界必须独立。

## 决策

Catalog 与 Growth 保持在同一 Git 仓库中，但作为独立部署单元运行：

- Catalog API：`services/api`
- Growth API：`services/growth_api`
- Growth Web：`apps/growth_web`
- 共享契约：`packages/contracts`

本地可以共享 PostgreSQL 与 Redis 实例，但使用不同数据库和 Redis DB。Growth 通过版本化 Product Fact HTTP API 消费 Catalog 数据，不导入 Catalog ORM 模型，也不直接查询 Catalog 数据库。

## 结果

- 优点：统一上下文、原子化契约修改、联调路径短、依赖与 CI 可复用。
- 代价：需要路径级 CI、明确代码所有权，并持续检查跨域依赖。
- 约束：任何为联调方便而新增的跨库读取都必须被拒绝；需要复用的数据先形成稳定契约。
