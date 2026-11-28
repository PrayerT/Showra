# Personal Agent migration

Tanchi 的获客运行时与旧 Growth Web 已移入 `archive/tanchi/`。后续业务编排由 Personal Agent 负责，Showra
通过两个独立插件提供领域能力。

- WMS 插件负责库存、仓库和库存快照查询。
- Catalog 插件负责已验证产品事实、证据、买家页面和询价入口。
- Personal Agent 负责理解任务、组合两个插件、生成回答和执行人工接管。

插件边界使用 MCP 工具和配套 skills。外部平台不直接读取 Showra 数据库、InvenTree 或内部 ORM。

本次归档保留 Tanchi 的跟踪代码作为历史资料。Personal Agent 的具体宿主适配、远程 MCP 传输和身份注册替代
属于后续工作项。
