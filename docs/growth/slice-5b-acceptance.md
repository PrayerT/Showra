# Showra Growth Slice 5B 多租户/多轮 DRY_RUN 验收记录

> 当前阶段提示（2026-08-08）：本页保留 DRY_RUN 历史证据和降级边界；当前事实和剩余任务以
> [`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md) 为准。

验收日期：2026-08-06  
执行模式：`DRY_RUN / OFFLINE_REPLAY`  
正式 Run ID：`s5b-v2-20260806b`  
当前状态：**`SLICE5B_MULTITENANT_DRY_RUN_ACCEPTED`**

> 证据边界更正（2026-08-07）：本页 attempt 3/4 使用的历史 fresh 脚本在 role-init 后重复重置
> 数据库 ACL，却没有重新授予 LIVE Shadow `network`、`ledger`、`broker` 三个角色 `CONNECT`。
> 因此这些结果只证明当时定义的 Slice 5B DRY_RUN 多租户边界，**不能作为 exact-operation Broker
> （B）或 Slice 7 的验收证据**。修正后的脚本需要在新鲜 PostgreSQL 上独立重跑。

## 结论

Slice 5B 已在同一个 PostgreSQL 数据库、同一个 Temporal namespace 和一个共享 Company Worker 上，
完成 3 个租户、每租户 50 个产品、每租户 2 次有界执行的正式验收。首次两次尝试均按门禁失败关闭；
修复后没有删除原数据库或 namespace，而是以 `RESUME` 方式执行 attempt 3，并在同一环境再次执行
attempt 4。两次均返回 `SLICE5B_MULTITENANT_DRY_RUN_ACCEPTED`。

attempt 3 与 attempt 4 的运行时间、Worker build ID、attempt number 和“首次是否已有租户”等运行态字段
不同，因此两份 `evidence.json` 不是逐字节相同；但两次的稳定证据 fingerprint 完全一致：

```text
sha256:0d3155bea28643c722178a283b7c3ea559be0ef51752bf5cbb7adaf4b3e7c5c3
```

3 个租户各自的 canonical ledger fingerprint 在 attempt 3/4 之间也分别完全一致。每租户 canonical ledger 为 1,303 行，
总计 3,909 行；150 个 Catalog product ID、150 个 Catalog snapshot ID 和 12 个 TeamRun Workflow ID
均跨租户唯一。两个业务阶段均有 PostgreSQL 持久 TeamRun 时间区间证明三租户真实重叠执行，客户侧
外部副作用总数为 0。

该结论只接受“有界多租户并发、租户身份隔离、完整账本稳定重放与失败后恢复”，不接受“已经持续找到
真实买家”或“可以真实外发”。

## 正式证据

权威通过证据位于本地忽略目录：

```text
artifacts/growth/slice5b/s5b-v2-20260806b/attempt-3/evidence.json
artifacts/growth/slice5b/s5b-v2-20260806b/attempt-3/attempt.json
artifacts/growth/slice5b/s5b-v2-20260806b/attempt-4/evidence.json
artifacts/growth/slice5b/s5b-v2-20260806b/attempt-4/attempt.json
```

正式环境：

```text
database:           showra_growth_slice5b_s5b_v2_20260806b
Temporal namespace: showra-growth-slice5b-s5b-v2-20260806b
task queue:          showra-growth-portfolio-offline-replay-v1
shared Worker count: 1
```

正式入口为：

```bash
GROWTH_SLICE5B_RUN_ID=s5b-v2-20260806b make growth-slice5b-multitenant-acceptance
```

attempt 3 从 `2026-08-06T15:28:04Z` 运行至 `15:30:25Z`；attempt 4 从
`2026-08-06T15:30:53Z` 运行至 `15:32:32Z`。两次 `attempt.json` 均记录
`stage=COMPLETE`、`status=PASSED`、`exit_code=0` 和 `evidence_present=true`。

## 四次尝试与失败恢复

| 尝试 | 结果 | 事实与证据边界 |
| --- | --- | --- |
| `attempt-1` | 失败关闭 | deny-egress 镜像漏拷贝已注册的 `market_research` 应用，Django 启动以 `ModuleNotFoundError: No module named 'market_research'` 退出。原始输出保留于 `attempt-1/deny-egress.log`；没有进入正式多租户业务命令。 |
| `attempt-2` | 失败关闭 | PostgreSQL 应用 `market_research` RLS/guard migration 时发生 PL/pgSQL 语法失败。旧版生命周期脚本没有完整落盘该次 `migrations.log` 或 `attempt.json`；现存的 Worker/management log 均为空，因此不能仅靠该目录独立重建完整错误文本，本记录不伪造引用。 |
| `attempt-3` | 通过，`RESUME` | 修复镜像和 migration 后，在保留的数据库与 namespace 上恢复；3 租户完成两次有界执行，生成完整 `attempt.json`、`evidence.json`、迁移、模式隔离、deny-egress、Temporal 与 Worker 日志。 |
| `attempt-4` | 通过，`RESUME` | 在完全相同的数据库与 namespace 上再次运行；复用已有业务 lineage，canonical ledger 与稳定证据 fingerprint 均未变化，客户侧外部副作用仍为 0。 |

失败目录被原样保留：

```text
artifacts/growth/slice5b/s5b-v2-20260806b/attempt-1/
artifacts/growth/slice5b/s5b-v2-20260806b/attempt-2/
```

attempt 1 的可审计日志直接证明 deny-egress 镜像缺失应用。attempt 2 的失败原因来自当次执行观测与
随后修复，但旧脚本没有留下足以独立复核的错误日志；因此它只能作为“保留的失败尝试及证据缺口”记录，
不能被提升为与 attempt 3/4 同等级的完整证据。

## 多租户拓扑与持久并发

| 验收项 | 正式结果 |
| --- | --- |
| 租户数 | 3 |
| 每租户产品数 | 50 |
| 产品 / snapshot 唯一 ID | 150 / 150，均为 150 个 distinct ID |
| 每租户有界执行次数 | 2 |
| acceptance invocation 总数 | 6 |
| 共享 Company Worker | 1 个，已验证 |
| 每租户 TeamRun | 4 |
| TeamRun Workflow ID | 12 个，全部唯一 |
| 客户侧外部副作用 | 0 |

attempt 3 的第一个 cycle 创建业务 lineage，第二个 cycle 对同一 lineage 做幂等重放；attempt 4 的两个
cycle 都是对既有 lineage 的重放。两次验收的两个 cycle 中，三租户顶层 invocation 均存在时间重叠。

验收还查询了 PostgreSQL 中已持久化的 TeamRun，而不只依赖调用线程的墙钟时间。attempt 3 记录：

| 持久业务阶段 | 持久 TeamRun | 三租户共同重叠时间 | 结果 |
| --- | ---: | ---: | --- |
| `SOURCE_EXPERIMENT_JOURNEY` | 3 | 6.353072 秒 | 全部重叠 |
| `GROWTH_PROGRAM_JOURNEY` | 3 | 29.661645 秒 | 全部重叠 |

这能证明两个关键业务阶段在一个共享 Worker/namespace 下发生过实际并发，不能据此声称长时间调度公平
或不存在饥饿。

## canonical ledger 与稳定重放

canonical ledger 覆盖 60 个业务、运行时、审计、模拟 Provider 与 market-research 计数项。DRY_RUN
不得泄漏 LIVE market-research 数据，因此对应 10 个 market-research 计数项均为 0，但仍被纳入
canonical schema 和 fingerprint。

| 租户 | 产品 | TeamRun | ledger 行数 | canonical ledger fingerprint |
| --- | ---: | ---: | ---: | --- |
| `...-t01` | 50 | 4 | 1,303 | `sha256:f714527e…2552796` |
| `...-t02` | 50 | 4 | 1,303 | `sha256:f7a6942b…121a2b9` |
| `...-t03` | 50 | 4 | 1,303 | `sha256:fd134626…92374c` |
| **合计** | **150** | **12** | **3,909** | 三租户分别稳定 |

每个租户的 `unchanged_on_second_cycle=true`。attempt 4 重新得到与 attempt 3 完全相同的三组 ledger
fingerprint、summary fingerprint 和总 stable evidence fingerprint。该比较证明稳定业务证据不随重试
增长；它没有要求运行耗时、日志、Worker build ID 或生命周期字段相同。

## 模式隔离与零外部副作用

attempt 3/4 均保留以下日志：

```text
attempt-{3,4}/mode-isolation.log
attempt-{3,4}/deny-egress.log
attempt-{3,4}/company-worker-health.log
attempt-{3,4}/migrations.log
attempt-{3,4}/temporal.log
```

正式证据确认：

- PostgreSQL 是权威数据库，三种 mode role 的可见性、最小写权限与跨模式拒绝通过；
- 当前执行链为 `DRY_RUN + simulation=true`；
- 共享 Company Worker 只加载 simulation Provider，`external_side_effects=0`；
- `--network none` deny-egress 补充门禁通过；其 SQLite 结果只证明 OS 级无外网，不替代 PostgreSQL
  事务和 RLS 结论；
- 每个租户和聚合层的 `external_side_effect_count` 均为 0。

## attempt 3 的迟到 Activity completion WARN

`attempt-3/company-worker.log` 出现过一次 Temporal Core 警告：Activity 完成回报时，目标 Activity 已被
取消、超时或其 Workflow 已完成，因此服务端返回 `NotFound`。这是一次迟到 Activity completion
观测，不是正常业务成功信号。

本次警告发生后：

- attempt 3 仍完成全部门禁；
- PostgreSQL canonical ledger 没有额外增长；
- attempt 4 的 ledger 和 stable evidence fingerprint 与 attempt 3 完全一致；
- attempt 4 的 Worker 日志未再次出现该 WARN；
- 客户侧外部副作用保持 0。

因此本验收把它记录为一次未复现的运行时警告，而不是隐去或据此扩张结论。若后续负载再次出现，仍需
按 Activity timeout/cancellation race 单独统计、告警和诊断；本次两轮结果不足以证明该类竞态永久消失。

## 严格证据边界

`SLICE5B_MULTITENANT_DRY_RUN_ACCEPTED` 最多证明：

- 3 个租户可以在同一 PostgreSQL、Temporal namespace、task queue 和 Company Worker 上完成固定场景；
- 两个持久业务阶段确实有三租户并发时间重叠；
- 每租户 50 产品的身份、Scenario、Provider fixture 和业务账本互不串租户；
- 同一业务 lineage 的幂等重放不会增加 canonical ledger；
- 早期门禁失败后可以保留数据库与 namespace，并在修复后 `RESUME`；
- 固定模拟路径的客户侧外部副作用为 0。

即使通过，也**不证明**：

- 找到了真实企业、直接采购账户或真实买家；
- 存在真实采购意图、真实需求、询价、索样或商业转化；
- 真实邮件、消息、联系表单、页面托管或任何渠道送达；
- LIVE Search 结果、LIVE 市场需求、LIVE Admission 或真实外发资格；
- 长周期公平调度、无饥饿、生产 HA、备份、retention、告警或容量上限；
- 无限持续运行，或第三批及以后新客户批次；
- 第二个 cycle 创建了新的业务 lineage——它明确是幂等重放。

因此真实外发继续 fail closed，必须等待独立授权。下一阶段仍需使用无发送能力的 LIVE Shadow 只读研究
来验证来源许可、企业主体、直接采购角色和真实买家信号；不能把本验收中的 simulation 企业或行为事件
作为真实市场证据。
