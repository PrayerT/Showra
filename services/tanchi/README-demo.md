# Showra Growth → tanchi 迁移 Demo

本目录（`services/tanchi`）是开源框架 [tanchi](https://github.com/tanchihq/tanchi)
（AGPL-3.0，Bun/Hono/PostgreSQL，raw-SQL 无 ORM）的一个 fork，作为 Showra Growth 的
「从简」替换（独立部署单元，Bun 技术栈）。已正式并入 Showra monorepo。

## 跑通了什么

- 从 Showra Catalog（本地 `services/api/db.sqlite3`，110 产品 / 335 快照 / 已发布落地页）
  读取一个真实产品图册：**粉末冶金内外转子组件（PM-GEROTOR-001）**，含卖点、应用场景、
  参数、图片与定制落地页。
- 把这些产品字段映射进 tanchi 的 `EngineOffer`（扩展了 `product` 结构）。
- 配置了一个目标市场（`CN` / 润滑油泵·机油泵主机厂）与一个 ICP。
- 跑通 tanchi 引擎：企业发现（Hunter）→ 企业研究（Profiler）→ 外联草稿（Copywriter）。
- 界面看到：Showra 产品信息、8 家真实候选企业、来源链接与企业研究、8 条可编辑草稿。

## 真实候选企业（本 Demo 发现）

BorgWarner、DRiV(Sealed Power)、Melling、Oil-Rite、Parker Hannifin、Roper Pump、
Tuthill Pump、Viking Pump —— 均为真实的泵/润滑设备企业，dossier 事实带官网来源链接。

## 接入 Showra（Catalog MCP + 定制化产品图册）

- **Catalog 作为 MCP**：`apps/api/src/shared/catalog/` 提供 Django 服务签名（`auth.ts`，TS 复刻
  Django signing）与 HTTP 客户端（`client.ts`）；`modules/catalog/catalog-mcp.server.ts` 是一个
  独立 stdio MCP server，暴露 `list_products`（产品快照）与 `create_product_catalog`（创建图册）
  两个工具；Copilot 聊天 agent 已合并这两个工具（`chat.service.ts`），可直接调用 Catalog。
- **定制化产品图册作为产物**：copywriter 在生成草稿前，按候选企业名调用 Catalog
  `growth-product-catalogs`，冻结若干产品快照为 TARGETED 落地页，把返回的 `/s/<token>` 链接写入
  `messages.catalog_ref`，并注入草稿 prompt（草稿自然引用图册链接）；lead 详情页在草稿下方展示
  「Product catalog」链接。
- 迁移 `024_showra_catalog_ref.sql` 给 `messages` 增加 `catalog_ref` 列。
- 环境变量：`SHOWRA_CATALOG_API_BASE_URL` / `SHOWRA_CATALOG_SERVICE_SIGNING_KEY` /
  `SHOWRA_CATALOG_ORGANIZATION_ID` / `SHOWRA_CATALOG_PRODUCT_SNAPSHOT_IDS` / `SHOWRA_PUBLIC_ORIGIN`。

## 明确不做（已遵守）

- 不迁移旧 Growth 数据、不接 Temporal/九角色、不做独立证据验证/评分门/预算门、
  不重构多产品模型、不接回复/跟进/实验转正。
- **禁止 SMTP 自动外发**：`.env` 不配置 SMTP/Resend；`senders` 表为 0；
  Demo 线索不携带邮箱；引擎只产出 `draft`，从不调用发送；「Validate & send」在无
  发件箱/无邮箱时 fail-closed。`sendSystemEmail`（复盘邮件）在无 SMTP 时只打日志。

## 关键改动（相对上游 tanchi）

- `apps/api/src/shared/llm/api.ts`：LLM 走 DeepSeek Anthropic 兼容接口
  （`ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic`）；`research` 改为确定性
  「DashScope 联网搜索 + 抓页 + 结构化」替代 Anthropic 服务端 `web_search` 工具。
- `apps/api/src/shared/web/dashscope-search.ts`：新增 DashScope 联网搜索（只读）。
- `apps/api/src/modules/engine/engine.types.ts` 等：`EngineOffer` 扩展 `product`
  （名称/卖点/应用场景/参数/图片），注入 chasseur/profiler/copywriter 三个 prompt。
- `apps/api/migrations/023_showra_product.sql`：`organization_profile.product_data JSONB`。
- `apps/api/src/modules/settings/*` + `apps/web/.../settings/showra-product/`：
  Settings 页新增只读「Showra 产品（来自 Catalog）」卡片。
- `profiler.service.ts`：跳过独立证据验证（对齐「不做独立证据验证」）；
  `chasseur.service.ts`：不逐企做 AI 联系人富集，落地为「采购/技术负责人」线索。

## 运行方式

```bash
# 1. 迁移
make tanchi-migrate
# 2. 启动 API(3100) 与 Web(5175)
make tanchi-api-dev &
make tanchi-web-dev &
# 3. 桥接：读 Catalog → seed tanchi → 触发引擎
make tanchi-seed
python3 services/tanchi/bridge/trigger-run.py
# 4. 打开 http://localhost:5175 （demo@showra.local / showra-demo-2026）
```

依赖：Bun、PostgreSQL（本地 `showra` 实例的 `tanchi` 库）、Redis、DeepSeek key 与
DashScope key（均在 `services/tanchi/.env`，0600，已 gitignore，见 `.env.example`）。

> 领域边界：Demo 桥接目前只读读取本地 Catalog 的 dev 数据库（`services/api/db.sqlite3`）
> 作为图册来源，这是**开发期快捷路径**。生产桥接必须改为走版本化 HTTP API
> （`/api/v1/catalog/product-snapshots` 契约 + 服务签名），不得直连 Catalog 数据表
> （见 Showra 根 `AGENTS.md` 业务域边界）。
