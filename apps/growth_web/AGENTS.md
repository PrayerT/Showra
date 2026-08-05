# Showra Growth Web 约束

- 开始工作前阅读根目录 `AGENTS.md`、`docs/growth/PROJECT_SPEC.md` 和 `design-system/showra-growth/MASTER.md`。
- 本前端只访问 Growth API 或明确版本化的公共契约，不直接依赖 Catalog 页面或内部状态。
- 当前实施 Phase 1，首个垂直切片只提供 EvidenceObject、Claim、人工审核和审计记录所需界面，并明确区分事实、推断、假设与未知。
- 完成首个垂直切片验收前不实现 IndustryModel、TargetAccount、DemandSignal、Opportunity 或 EngagementPlay 工作台。
- 保证键盘操作、可见焦点、语义化结构、至少 44px 的交互目标和 375px 起的响应式布局。
- 颜色与间距使用 CSS 变量；组件内不散落业务色值。
- API 状态必须有加载、成功和失败反馈，并尊重 `prefers-reduced-motion`。
- 本地完整启动使用 `make growth-dev`；仅启动 Growth Web 使用 `make web-dev-growth`。
- 前端修改至少运行 `npm run typecheck --workspace @showra/growth-web`、`npm run test --workspace @showra/growth-web` 和 `npm run build --workspace @showra/growth-web`。
- 完整运行态复查使用 `make growth-smoke`，完整质量门禁使用 `make growth-check`。
