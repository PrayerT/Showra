# Growth Agent Sandbox 约束

- 本目录只用于验证 PydanticAI 与 Temporal，不是正式 Growth 业务实现。
- 禁止导入 `services/api` 或 `services/growth_api` 的 Django 模型。
- 禁止读取根目录 `.env`、真实 Provider 密钥、Catalog 数据库或 Growth 数据库。
- Agent 只能使用 `TestModel`/`FunctionModel`，并保持 `ALLOW_MODEL_REQUESTS=False`。
- Temporal Worker 只注册本地 SQLite journal 和 Simulation Activity，不注册 LIVE Provider。
- 所有 Workflow、Agent、Activity 名称和跨边界 Pydantic Contract 必须带稳定版本。
- Workflow 内禁止 ORM、文件、网络和系统时间 I/O；这些操作只能位于 Activity。
- 公司级 Supervisor 只保留紧凑协调状态；Agent 工作必须放入有界子 Workflow，并只在无活跃子流程和消息处理器结束后 Continue-As-New。
- deny-egress 验收只能通过专用 Docker 镜像和 `--network none` 运行；禁止加入 `showra_default`、挂载 Docker Socket、真实数据目录或根目录 `.env`。
- 沙箱验证通过不等于正式架构已获准接入；正式接入前仍需更新 ADR 与完整规格。
