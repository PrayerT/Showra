# Showra Growth Slice 2 本地验收记录

> 当前阶段提示（2026-08-08）：本页是历史验收快照，其中“尚未完成/下一步”已被后续 Slice 部分取代；
> 当前事实和剩余任务以 [`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md) 为准。

验收日期：2026-08-06  
执行模式：`DRY_RUN / OFFLINE_REPLAY`  
验收组织：`sintera-slice2`

## 结论

Slice 2 已在本地真实 PostgreSQL 与 Temporal Server 上完成验收：Catalog 产品组合经版本化 HTTP
契约进入 Growth，只读模式 Worker 在固定 Scenario 内完成 50 产品准备度判断，四个专业 Agent 形成
结构化 Artifact，确定性应用服务创建 6 个产品—市场假设并选中一个机会。全过程没有注册业务
Provider，也没有产生客户侧外部副作用。

该结论只允许将项目状态更新为 **Slice 2 本地验收通过**。它不代表 Slice 3 Journey 已实现，不代表
production-equivalent DRY_RUN 已完成，也不构成 LIVE 准入。

## 业务结果

| 验收项 | 结果 |
| --- | ---: |
| Scenario manifest 产品 | 50 |
| 已完成准备度分类 | 50 |
| `READY` | 6 |
| `REVIEW_REQUIRED` | 6 |
| `NOT_READY` | 38 |
| 按需加载完整产品快照 | 12 |
| Promotion Gate 结果 | 158 |
| Agent Artifact | 4 |
| Artifact Application | 24 |
| ProductMarketHypothesis | 6 |
| OpportunityBacklogItem | 1 |
| 唯一选择产品 | `PM-BATCH-G-01` |
| Provider 调用 | 0 |
| 客户侧外部副作用 | 0 |

四个 Agent 按固定顺序运行：

```text
PortfolioStrategist
→ MarketResearcher
→ RiskReviewer
→ GrowthLead
```

正常重跑返回同一个 TeamRun、Temporal run 和选择结果，没有增加 Artifact、假设或机会积压项。

## 运行时证据

- Temporal namespace：`showra-growth-dry-run-v1`
- task queue：`showra-growth-portfolio-offline-replay-v1`
- Workflow：`showra.growth.portfolio_team_run.offline_replay.v1`
- 成功 run：`019fd519-fddc-71eb-b856-cf040338148e`
- 成功 history：61 events，状态 `COMPLETED`
- 成功运行所用 Build ID：`slice2-portfolio-96f486971c982cd5`
- 当前 Worker Build ID：`slice2-portfolio-dba71d9af851e139`
- 失败、超时和成功三段真实 history 均已由当前代码 Replay 通过
- 当前 Worker 使用 `showra_growth_dry_run` 最小权限数据库身份，启动时通过模式隔离检查

首次真实执行暴露并修复了两类基础设施问题：

1. PINNED Workflow 没有注册 Worker Deployment Version，导致 Workflow Task 无可用 Worker；现已使用
   稳定源代码 Build ID 和版本化 deployment。
2. 最小权限 Worker 对只读组织/团队/快照表使用 `SELECT FOR UPDATE`，PostgreSQL 正确拒绝；现只锁定
   RuntimeBinding、TeamRun 与单角色 WorkItem，不扩大数据库授权。

另外增加一次性的 pre-Artifact 基础设施恢复：只有 TeamRun 尚无 Artifact、四个 WorkItem 全部未尝试、
无输出、无错误且无 Temporal run 回执时，才允许同步续期一次；恢复使用专用 marker，不占用
`RUNTIME_PROBE` 的 `recovery_count`。暂停、已有执行证据或第二次过期均失败关闭。

## API 与 Web 验收

真实认证和组织上下文下，以下请求均返回 `200`：

- Scenario cursor 列表
- Portfolio Dashboard
- Opportunity Backlog cursor 列表
- 当前选择的完整 lineage
- Vite 开发服务器到 Growth API 的同源代理

Dashboard 返回 50/50 分类、6/6/38 准备度、6 个假设和 1 个机会积压项。临时验收用户及其 Session
已在验证后删除。

## 质量门禁

- Growth 全量测试：`317 passed`
- Growth 架构边界：`3 passed`
- Growth–Catalog HTTP/同步：`42 passed`
- Catalog 全量测试：`175 passed, 1 skipped`
- Catalog producer：`18 passed`
- Growth 与 Catalog Ruff、相关格式、迁移漂移和 Django system check：通过
- Growth Web 与根级 Web typecheck、测试和 build：通过
- CSS Stylelint 与 Prettier：通过
- PostgreSQL `DRY_RUN / SANDBOX / LIVE` 模式可见性、最小写权限和跨上下文拒绝：通过
- 当前代码对三段真实 Temporal history 的 Replay：通过

Catalog 的 32 条 warning 是 `pytest-socket` 对测试 DNS 查询的预期拦截；DashScope live smoke 未显式
启用，因此有 1 项 skip。Admin Web 仍有既有的 bundle 大于 500 kB 警告，与 Growth Web 无关。

## 尚未完成

- Slice 3 的 MarketExperiment、Campaign、ProspectJourney 与补齐后的八角色团队尚未实现。
- Search、Showra Page、Channel、Event Simulation Provider 及其 Conformance Suite 尚未实现。
- 尚未执行正式代码的 OS 级 deny-egress Journey 验收，因此不能使用 production-equivalent E2E 结论。
- Workflow 已写入全部 Artifact、但控制进程在应用结果前崩溃的 completed-result reconciliation 仍需在
  后续恢复切片实现。
- Catalog 的信号加周期性幂等修复能够收敛漏同步，但源 Product 变更与快照/outbox 尚不是所有入口都在
  同一数据库事务内；在 LIVE 准入前仍需进一步收紧。

下一步必须由用户明确确认后才能进入 Slice 3；在此之前不得添加真实发送、客户 Journey 或 LIVE
Provider。
