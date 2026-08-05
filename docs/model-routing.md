# Model Routing

实际路由配置位于 [`packages/model_schemas/model-routing.yaml`](../packages/model_schemas/model-routing.yaml)。

业务代码只提交 `logical_task` 和 `quality_mode`。`ModelGateway` 负责解析实际模型、Provider、地域、Workspace、超时、重试和回退。模型别名不得出现在 View、Serializer、Task 或前端代码中。

开发与 CI 默认使用 `MockProvider`。DashScope Provider 在后续技术验证阶段接入；接入时必须先实现响应持久化、结构化校验、成本账本和凭据脱敏。

可重试错误仅包括 429、5xx 和网络超时。参数错误、内容安全拒绝和 Schema 错误不得盲目重试。资产生成最多自动再生成两次，之后进入人工审核。

