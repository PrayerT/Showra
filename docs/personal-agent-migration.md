# Personal Agent migration

Tanchi 的获客运行时与旧 Growth Web 已移入 `archive/tanchi/`。后续业务编排由 Personal Agent 负责，Showra
通过两个独立插件提供领域能力。

- WMS 插件负责库存、仓库和库存快照查询。
- Catalog 插件负责已验证产品事实、证据、买家页面和询价入口。
- Personal Agent 负责理解任务、组合两个插件、生成回答和执行人工接管。

插件边界使用 MCP 工具和配套 skills。外部平台不直接读取 Showra 数据库、InvenTree 或内部 ORM。

本次归档保留 Tanchi 的跟踪代码作为历史资料。Personal Agent 的身份注册替代接口已落在 Catalog API 的
版本化 HTTP 边界中，使用 `/api/v1/auth/register` 创建账号和企业工作空间，使用带 HMAC 的
`/api/v1/internal/identity/verify` 为 Catalog 登录提供身份投影。前端只允许 `admin`、`capture` 和 `mobile`
三个固定回跳目的地。

远程 MCP 传输、独立身份服务部署和营业执照/手机号增强核验仍属于后续工作项。当前接口不产生外发授权，注册
返回的发件人状态固定为 `RESERVED`，授权状态固定为 `PENDING`。
