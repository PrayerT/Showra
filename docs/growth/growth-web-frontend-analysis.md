# Growth Web 前端重构分析与下一步

更新时间：2026-08-20 CST（UTC+08:00）
状态：评审记录，非验收结论
范围：`apps/growth_web` 重构后的前端可读性、形象度与当前运行时问题

## 1. 验证方式

- 实际打开 `http://127.0.0.1:5174`，使用测试账号登录。
- 走查五个主页面：经营总览、经营结果、待我处理、运行记录、运行详情、经营授权。
- 检查浏览器控制台与网络请求。
- 阅读 `App.tsx`、`run-group-chat.tsx`、`api.ts`、`apiClient.ts`、`styles.css`。
- 执行 `typecheck`、`test`、`build`。

结论：最新源码已经由 Vite dev server 正常加载，页面可访问、可登录、可切换组织。重构后的信息架构比旧版更接近经营者视角，视觉上开始有产品感，但仍处于过渡态。

## 2. 当前代码状态

`apps/growth_web` 存在未提交改动：

- `src/App.tsx` 已修改
- `src/api.ts` 已修改
- `src/apiClient.ts` 已修改
- `src/styles.css` 已修改
- `src/App.test.tsx` 已修改
- `src/run-group-chat.tsx` 为新增未跟踪文件

新增的 `run-group-chat.tsx` 已经接入路由，`#run` 与 `#run/:id` 都渲染 `RunGroupChatPage`。

## 3. 易理解性

### 做得好的部分

分层清楚：

- `apiClient.ts`：token、组织头、刷新、错误封装、流式请求。
- `api.ts`：领域类型与接口函数。
- `App.tsx`：页面装配与交互状态。
- `run-group-chat.tsx`：AI 团队工作群视图。

状态建模统一。资源状态用 `loading / ready / error` 表示，身份状态显式区分 `checking / anonymous / selecting / ready / error`。页面组件普遍使用 `StatePanel` 处理加载、失败和重试。

枚举与领域词都有中文映射。状态、角色、交接类型、毕业决策等在 UI 层被翻译成中文，不会直接暴露后端枚举。

页面组件按经营者问题组织。五个入口对应「我投入了什么、你干了什么、结果是什么、我该做什么、一屏看懂」，比按后端资源分页更直观。

### 需要改进的部分

`App.tsx` 从 4217 行降到 3724 行，原先的死代码已经清理：

- `RunPage` 已删除。
- `RunDetailPage` 已删除。
- `getTeamRunDetail` 已删除，连带清理了 `materializePilotCheckpoint` 与相关 PilotCheckpoint 类型。

`App.tsx` 已经降到 1107 行。Dashboard 拆到 `dashboard-page.tsx`，Investment 拆到 `investment-page.tsx`，Results/Actions 及旅程检查面板拆到 `journey-pages.tsx`，共享工具与状态文案拆到 `console-utils.tsx`。页面组件已经全部从 `App.tsx` 独立出去。

## 4. 形象度

### 已看到的效果

- 经营总览：深色 hero、大数字 KPI、预算进度条、迷你漏斗、最近动态时间线、运行状态灯。
- 经营结果：获客漏斗步骤、最近运行成果、专属页面状态、发送链路与预算。
- 经营授权：产品范围、市场边界、渠道频率、预算权限、平台护栏拆成独立卡片，边界描述清晰。
- 运行记录：改为「AI 团队工作群」，左侧 agent 花名册，右侧消息流，包含彩色头像、呼吸状态灯、气泡、附件标签、@ 提及、系统分隔消息和打字动画。

CSS 使用设计变量，颜色、间距、圆角、阴影统一。`gchat-*` 一类视觉类组织较系统，没有到处散落业务色值。

### 尚未被验证的部分

当前 timeline 数据只有「本轮开始」和「本轮结束：有进展」两条系统消息，没有 `WORK_ITEM` 或 `ARTIFACT` 明细。因此工作群的 agent 头像、气泡和状态灯没有真正展示出来，这个页面最有价值的部分还缺少数据验证。

获客漏斗目前是数字标签排布，不是真正的漏斗图形，转化流失不够直观。

## 5. 运行时问题

1. `/team-runs/:id/timeline?stream=1` 返回 406，前端回退为每 2.5 秒轮询。轮询期间出现过一次 401，随后自动刷新 token 恢复。
2. `favicon.ico` 返回 404。
3. 登录前请求 `/organizations` 返回 401 属于预期流程，但会出现在控制台，容易被误判为故障。
4. 空 timeline 只显示「这一轮已经结束」，没有说明为什么没有 agent 明细。
5. 当前 demo 数据量偏少，多数 KPI 为 0，难以评估视觉密度较高时的表现。

## 6. 建议的下一步

优先级按顺序：

1. 修通 timeline 流式接口，或者在前端增加能力探测，避免 406 后的高频轮询。
2. 清理 `App.tsx` 中的死代码，删除 `RunPage`、`RunDetailPage` 及对应的 `getTeamRunDetail`。
3. 准备一条包含 `WORK_ITEM` 和 `ARTIFACT` 的真实 timeline，重新走查 AI 团队工作群页面。
4. 补充空状态文案，说明没有 agent 明细的原因。
5. 拆分 `App.tsx` 的页面组件，至少把 Dashboard、Results、Actions、Investment 独立出去。
6. 补充 favicon，并考虑屏蔽或降级展示预期内的登录前 401。
7. 在 375px 和键盘操作下完整走查五个页面，确认响应式与焦点状态。
8. 评估获客漏斗是否需要真正的图形化表达。

## 7. 实施状态

已完成的代码改动：

1. 清理了 `RunPage`、`RunDetailPage` 和 `getTeamRunDetail`，并连带删除 `materializePilotCheckpoint` 及相关 PilotCheckpoint 类型。
2. timeline 流式失败后的轮询间隔从 2.5 秒调整为 15 秒，并且只在运行中的轮次启动轮询；已结束轮次只读取一次快照，不再尝试流式连接。
3. 空 timeline 的底部文案改为区分有无 Agent 明细。
4. 增加 `public/favicon.svg` 并在 `index.html` 中引用。

尚未完成，需要继续推进：

- 真实 timeline 数据的前端渲染逻辑已经就绪，但当前后端没有 `WORK_ITEM` 或 `ARTIFACT` 明细，完整视觉仍需数据侧提供样本后验收。
- Dashboard、Investment、Results、Actions 均已拆分，页面组件不再集中在 `App.tsx`。
- 登录前 `/organizations` 的预期 401 已通过跳过未认证请求处理；测试环境仍保留原路径以维持测试兼容性。
- 375px 下五个主页面已做横向溢出检查，`scrollWidth` 与 `innerWidth` 一致，未发现横向滚动；键盘 Tab 遍历已做基础冒烟，五个页面的跳过链接、导航、筛选和按钮均可聚焦，未发现焦点被 body 吞掉的情况。
- 获客漏斗评估结论：当前阶段保留步骤投影，暂不引入真正漏斗图形；等转化定义稳定、数据量足够后再做图形化。

## 8. 质量门禁

- `npm run typecheck --workspace @showra/growth-web` 通过。
- `npm run test --workspace @showra/growth-web` 通过，31 个测试。
- `npm run build --workspace @showra/growth-web` 通过。

## 9. 结论

这版重构在「让人看懂」和「看起来像经营工具」两个方向上有实质进展，不是简单换皮。第一轮实施已经清掉旧运行页死代码、降低 timeline 轮询频率、补齐 favicon 和空状态文案。剩余工作集中在真实 timeline 数据验证、页面组件拆分、登录前 401 噪音、响应式走查和漏斗图形化。
