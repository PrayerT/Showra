# Showra Growth Web 约束

- 开始工作前阅读根目录 `AGENTS.md`、`docs/growth/PROJECT_SPEC.md` 和 `design-system/showra-growth/MASTER.md`。
- 本前端只访问 Growth API 或明确版本化的公共契约，不直接依赖 Catalog 页面或内部状态。
- Portfolio Autopilot Slice 0 文档已正式更新；本次不得实现业务页面。
- 后续 Demo 只建设 Autopilot 设置、AI 经营看板、热机会与异常三个主页面；候选企业仅作为实验或项目运行详情。
- 主入口是创建和管理 `GrowthMandate`，不是选择单个产品或创建 Campaign；AI 经营看板必须展示扫描产品、假设、选择理由、实验、转正和 GrowthProgram。
- 不得要求工厂选择底层 Provider、评分权重或算法参数；页面必须明确展示授权范围、事实分级、证据、未知、策略阻断和接管原因。
- 不得提前实现完整 CRM、行业模型画布、多实验并行、多渠道编排、自动报价或复杂权限页面。
- 保证键盘操作、可见焦点、语义化结构、至少 44px 的交互目标和 375px 起的响应式布局。
- 颜色与间距使用 CSS 变量；组件内不散落业务色值。
- API 状态必须有加载、成功和失败反馈，并尊重 `prefers-reduced-motion`。
- 本地完整启动使用 `make growth-dev`；仅启动 Growth Web 使用 `make web-dev-growth`。
- 前端修改至少运行 `npm run typecheck --workspace @showra/growth-web`、`npm run test --workspace @showra/growth-web` 和 `npm run build --workspace @showra/growth-web`。
- 完整运行态复查使用 `make growth-smoke`，完整质量门禁使用 `make growth-check`。
