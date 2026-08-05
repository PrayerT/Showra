# Showra Growth Monorepo 架构

## 部署与数据边界

```text
Catalog clients
      ↓
Catalog API (services/api) -----------------------------> showra database
      │
      ├─ Product Portfolio API / Product Snapshot API
      ├─ Product lifecycle events
      └─ Showra Page API + signed page events
                              ↓
Growth API (services/growth_api) -----------------------> showra_growth database
      ↑                       │
Growth Web                   ├─ SearchProvider
                             ├─ ChannelProvider
                             └─ ShowraPageProvider
                                      ↑
                              signed Provider webhooks
```

Catalog 和 Growth 位于同一仓库以共享契约、工具链和联调上下文，但属于独立部署单元。数据库、迁移历史、Celery 命名空间、Provider 密钥和发布节奏独立。

| 单元 | 本地端口 | 数据 |
| --- | ---: | --- |
| Catalog API | 8000 | PostgreSQL `showra`、Redis DB 0 |
| Growth API | 8001 | PostgreSQL `showra_growth`、Redis DB 1 |
| Catalog Admin | 5173 | Catalog API |
| Growth Web | 5174 | Growth API |
| Showroom | 3000 | Catalog API |

## Portfolio Autopilot 边界

Catalog 是产品事实真源，负责产品、证据、Claim、发布、产能、认证和 Showra 页面能力。Growth 负责：

```text
PortfolioReadModel
→ GrowthMandate
→ ProductMarketHypothesis
→ MarketExperiment
→ GrowthProgram
→ AutopilotCampaign
→ ProspectJourney
```

Growth 不反向修改 Catalog 事实。Catalog 更新通过版本化 API 与事件进入 Growth；运行中的假设、实验、项目、页面和消息保留原 ProductSnapshot 引用。

## Catalog 同步

Growth 先读取轻量产品组合索引，只为候选产品加载完整快照和证据。

支持事件：

```text
PRODUCT_PUBLISHED
PRODUCT_UPDATED
PRODUCT_ARCHIVED
PRODUCT_CAPACITY_CHANGED
PRODUCT_CERTIFICATION_CHANGED
```

事件必须包含稳定 `event_id`、产品内递增 `sequence`、快照版本和 Contract 版本。Growth 使用幂等消费、乱序保护、缺口检测与定期全量对账维护只读 `PortfolioReadModel`。

## 允许共享

- `packages/contracts` 中的版本化 DTO、JSON Schema 和事件 Envelope；
- `packages/ui` 中不含业务状态的表现组件；
- 根级 Node 工具链、Makefile、CI 和 Docker 网络；
- 身份协议、组织标识和 request ID 格式；
- Product Fact、Portfolio、Showra Page 和签名事件 Contract。

## 禁止共享

- Django ORM 模型、Repository、数据库表和内部状态机；
- 未版本化的 Python 或 TypeScript 领域对象；
- Catalog AI 文案作为 Growth 事实证据；
- 通过共享数据库绕过 Product/Portfolio API；
- Growth 直接操作 Catalog 页面表；
- Catalog 操作 GrowthMandate、Experiment、Program 或 Journey；
- Provider SDK 类型泄漏到核心领域模型。

## Provider 边界

- `SearchProvider` 只返回带来源和数据使用基础的市场与企业研究结果。
- `ChannelProvider` 声明自动发送、送达、回复、退订、地区、频率和费用能力。
- `ShowraPageProvider` 通过版本化 API 创建、发布、验证、停用页面并发送签名行为事件。
- Provider 密钥由 Growth 部署环境管理，不进入共享 Contract、数据库明文或前端。
- 外部事件由 Growth 验签、幂等去重后写入旅程时间线。

## 本地联调与修改纪律

跨域接口变更先修改共享 Schema 和 Contract 测试，再分别修改生产者与消费者。Slice 1 使用 fixture 固化 Portfolio API 和事件语义；真实 Catalog、页面、搜索和发送连接按 `docs/growth/PROJECT_SPEC.md` 的 Slice 顺序接入。
