# Showra Growth API

Growth API 是 Monorepo 内独立运行的 Django 服务。它不导入 Catalog API 的领域模块，也不访问 Catalog 数据库。

## 本地运行

```bash
make growth-dev
```

默认地址：`http://localhost:8001/api/v1/growth/health/live`。

`growth-dev` 会启动 PostgreSQL、Redis、Temporal、Growth API、Celery/Beat、独立 Growth Agent
Worker 和 Growth Web。Agent Worker 使用 `showra_growth_dry_run` 数据库身份；PostgreSQL RLS 会拒绝
它读取或写入 SANDBOX/LIVE 行。

Temporal 后端由 `GROWTH_TEMPORAL_BACKEND` 显式选择，不会再根据本机镜像缓存静默切换。
`local-dev` 固定使用 `docker.m.daocloud.io/temporalio/temporal:1.31.2`
和具名持久化卷，缺少镜像时明确失败且不会自动
拉取 `latest`；`postgresql` 才使用 `GROWTH_TEMPORAL_IMAGE` 指定的企业/国内镜像部署
PostgreSQL-backed Server。启动会核对 Server 版本。

也可以单独运行：

```bash
make growth-temporal-up
make growth-agent-worker
make growth-agent-worker-health
```

## 验证

```bash
make growth-smoke
make growth-check
make growth-mode-isolation-check
make growth-runtime-smoke
make growth-runtime-replay
make growth-runtime-check
make growth-agent-worker-recovery-check
```

`growth-runtime-smoke` 要求 PostgreSQL、Temporal 和 Growth Agent Worker 已启动。它把本次
Supervisor 的 Continue-As-New 阈值临时降为 1，真实执行启动、子 Workflow、暂停、恢复、唤醒、
再次执行和停止，并断言业务 Provider 调用与外部副作用都为 0。`growth-runtime-replay` 随后从
Temporal 读取最新 binding 的全部 Supervisor/child 历史并执行确定性 Replay；每个预期 Workflow ID
缺少历史都会失败，且不会截断 Continue-As-New execution 数量。发布门禁可改用
`replay_growth_runtime_history --all-bindings` 扩大覆盖面。
`growth-runtime-check` 会串行执行模式隔离、Worker 健康、真实 runtime probe 和所有未过保留期的
binding history Replay，用于 Slice 1 运行时门禁。Replay 默认通过 Temporal `DescribeNamespace` 读取
每个 namespace 的实际 workflow retention，并对 Visibility 做有界重试与稳定性确认；仅在排障或复现
历史配置时使用 `--history-retention-hours N` 显式覆盖。
后端测试还会 Replay 已提交的压缩基线 history，固定覆盖 TeamRun 成功、失败、真实 Worker 强杀后的
Activity attempt 2，以及 Supervisor 的 Signal、child 和 Continue-As-New 全部 Run；普通运行时代码
修改不得顺手重生成这些 fixture。它们是当前固定契约为后续版本留下的兼容基线，本身不证明当前
已经完成跨 Build 的 N-1 升级验收。
`growth-agent-worker-recovery-check` 会在心跳 Activity 运行期间只强杀经 PID/父子关系校验的 Worker
子进程，再启动同版本 Worker 验证 Temporal 恢复、幂等落库与安全停止。故障脚本成功后会停止这个
替代 Worker；Make target 随后再执行 `replay_growth_runtime_history --all-bindings`，因此会 Replay
包含此次 `attempt > 1` 的 history。Growth CI 在 runtime gate 之后执行这项故障恢复门禁。

当前 `TeamRun.recovery_count` 只是该专用 `RUNTIME_PROBE` heartbeat recovery gate 的观测字段：它
记录 `runtime_probe.recovery_delay` Activity 已观察到的重试次数，不统计任意 Activity、模型调用或
持久化 Activity 的 Worker 重启。其他 Activity 的重试仍以 Temporal history/可观测性为准。

本地脚本已在普通停止时拒绝仍为 `QUEUED/RUNNING` 的 PINNED TeamRun，并让 Temporal Worker
停止 polling 后执行 SDK 的 graceful shutdown；它仍不替代生产滚动发布。生产部署还需要并行保留
N/N-1 Worker、按 Deployment Version 观察 drainage 后再下线旧版本，并把当前固定版本 tag 的容器
镜像进一步锁定到平台对应 digest。

当前 Slice 2 在 Slice 1 控制面上增加 Catalog Portfolio 契约、50 产品 Scenario、产品准备度、四角色
`OFFLINE_REPLAY` TeamRun、ProductMarketHypothesis、OpportunityBacklogItem 和 AI 经营看板。该
profile 只使用 TestModel/FunctionModel，不注册业务 Provider，也不会创建客户 Journey 或客户侧
副作用。完整本地结果见 [Slice 2 验收记录](../../docs/growth/slice-2-acceptance.md)。

Slice 3 已增加 MarketExperiment、AutopilotCampaign、ProspectJourney、四类 Simulation Provider、
发送线性化、页面与消息、事件、一次跟进、抑制及 Handoff。正式 PostgreSQL + Temporal 验收和
`--network none` deny-egress 验收均通过，结论为 `DRY_RUN_JOURNEY_ACCEPTED`，外部副作用为 0；它不
代表完整 DRY_RUN E2E、真实买家或 LIVE 能力。完整证据见
[Slice 3 验收记录](../../docs/growth/slice-3-acceptance.md)。

Slice 4 已完成同模式 `GraduationDecision(PROMOTE) → GrowthProgram(RAMPING) → 第二个 Campaign`、
Program Memory v2 与 Timer 驱动的 Program Supervisor，并通过正式 PostgreSQL + Temporal、
Continue-As-New、Replay、Worker 强杀恢复和 `--network none` 门禁。结论与严格证据边界见
[Slice 4 验收记录](../../docs/growth/slice-4-acceptance.md)：`DRY_RUN_E2E_ACCEPTED` 只适用于固定模拟
场景；SQLite deny-egress 仍只是零外网补充证据，不能替代 PostgreSQL 事务验收。

待运行栈已就绪后，权威业务门禁和补充网络门禁分别为：

```bash
uv run --project services/growth_api python services/growth_api/manage.py \
  run_sintera_slice4_acceptance \
  --organization-slug sintera-slice4-formal \
  --timeout 300
scripts/growth/verify-slice4-deny-egress.sh
```

第一条命令必须在真实 PostgreSQL 与 Temporal/Worker 上执行；第二条命令使用隔离容器内的临时 SQLite，
只能作为 complementary evidence。两者均不会注册 LIVE Provider，也不得产生客户侧外部副作用。

在 Catalog 与 Growth 数据准备完成后，可显式启动专用 Worker 并执行一次真实组合 TeamRun：

```bash
uv run python manage.py run_growth_portfolio_worker
uv run python manage.py run_sintera_slice2_team_run \
  --organization-slug sintera-slice2 \
  --timeout 120
```

命令要求显式配置 `GROWTH_TEMPORAL_ADDRESS`、`GROWTH_TEMPORAL_NAMESPACE` 和
`GROWTH_TEMPORAL_TASK_QUEUE`。普通重跑复用已完成结果；失败或超时后的 pre-Artifact 恢复只有一次，
且不会放宽 Artifact、WorkItem、暂停状态或模式隔离门禁。
