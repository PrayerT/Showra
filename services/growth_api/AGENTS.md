# Showra Growth API 约束

- 开始工作前阅读根目录 `AGENTS.md` 和 `docs/growth/PROJECT_SPEC.md` 的相关章节。
- 本服务是独立 Django 部署单元，使用自己的设置、数据库连接、迁移和 Celery 应用。
- 禁止导入 `services/api` 下的 Python 模块或直接读取 Catalog 数据库。
- 写操作放在 `services.py`，复杂查询放在 `selectors.py`；View 与 Serializer 不承载领域规则。
- 所有组织数据必须带 `organization_id`，租户上下文来自认证和 Membership，不能相信客户端传入的组织归属字段。
- API 错误统一返回 `code`、`message`、`details` 和 `request_id`。
- 新模型必须同时提供迁移、权限/组织隔离测试和 API 或服务测试。
- 当前实施 Phase 1，首个垂直切片只创建 `EvidenceObject`、`Claim`、必要关联和对应 `AuditEvent`；完成验收前不扩展后续业务实体。
- 不得提前实现 Phase 2 及之后的 IndustryModel、TargetAccount、DemandSignal、Opportunity 或 EngagementPlay。
- 本地完整启动使用 `make growth-dev`，单独执行迁移使用 `make growth-migrate`。
- 后端修改至少运行 `make growth-lint`、`make growth-migration-check` 和 `make growth-test`；完整门禁使用 `make growth-check`。
- 真实运行态使用 `make growth-smoke` 验证 PostgreSQL、Redis、API、Celery Worker 和 Web。
