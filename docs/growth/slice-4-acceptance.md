# Showra Growth Slice 4 本地验收记录

> 当前阶段提示（2026-08-08）：本页是历史验收快照，其中“尚未完成/下一步”已被后续 Slice 部分取代；
> 当前事实和剩余任务以 [`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md) 为准。

验收日期：2026-08-06  
执行模式：`DRY_RUN / OFFLINE_REPLAY`  
固定来源 Scenario：`sintera-slice3-journey-v1`  
固定 Program Scenario：`sintera-slice4-e2e-v1`  
当前状态：**`DRY_RUN_E2E_ACCEPTED`**

## 当前结论

Slice 4 已在 fresh PostgreSQL 数据库与独立 Temporal namespace 中完成权威验收，并在同一数据库、
同一 namespace 上连续两次重跑完整命令，结果均为 `DRY_RUN_E2E_ACCEPTED`。两次重跑均复用同一个
GraduationDecision、GrowthProgram、Program Campaign、TeamRun 与 Temporal Workflow，Campaign 总数
保持 2，持久账本不变，客户侧外部副作用保持 0。

独立 `--network none` 容器、三模式数据库隔离、Worker 强杀恢复、全量 Replay 与质量门禁也已通过。
OS deny-egress 容器使用 file-backed SQLite，仅作为零外网和零客户侧副作用的补充证据；权威业务与
事务结论仍来自 PostgreSQL + Temporal。

## 已执行的正式门禁

| 门禁 | 命令 | 当前状态 | 通过条件 |
| --- | --- | --- | --- |
| PostgreSQL + Temporal 权威验收 | `run_sintera_slice4_acceptance --organization-slug sintera-slice2 --timeout 600 --no-color` | 通过 | `accepted=true`、`DRY_RUN_E2E_ACCEPTED`、PostgreSQL authoritative、5 条 history Replay、外部副作用 0；同环境连续重跑两次仍通过 |
| OS deny-egress 补充验收 | `scripts/growth/verify-slice4-deny-egress.sh` | 通过 | `SLICE4_DENY_EGRESS_COMPLEMENTARY_ACCEPTED`；容器为 `--network none`，外部副作用 0 |
| 模式隔离 | `make growth-mode-isolation-check`，以及正式 Worker health | 通过 | DRY_RUN/SANDBOX/LIVE 可见性、最小权限与跨模式拒绝通过；正式 Worker 使用 `showra_growth_dry_run` |
| 质量门禁 | Growth 后端 pytest/Ruff/迁移检查、infra check、Growth Web typecheck/test/build | 通过 | 最新共享树全部绿色；Web 为 2 个测试文件、11 项测试 |
| 运行时回归 | `make growth-agent-worker-recovery-check` | 通过 | 精确强杀专用 Worker 后恢复；22 个 binding、77 条保留期内 history 全量 Replay 通过 |

权威验收数据库为 `showra_growth_slice4_acceptance_v6_20260806`，Temporal namespace 为
`showra-growth-slice4-formal-20260806-v6`，task queue 为
`showra-growth-portfolio-offline-replay-v1`。失败的 v4/v5 环境作为部分提交和权限缺口诊断证据保留，
没有被计作通过结果。

## 正式结果

以下结果来自正式命令原始 JSON、PostgreSQL 投影与 Temporal receipt。

### 转正与第二批次

| 验收项 | 预期 | 正式结果 |
| --- | ---: | --- |
| 来源 MarketExperiment | `PROMOTED` | `PROMOTED` |
| 不可变 GraduationDecision | `PROMOTE` | `PROMOTE / GRADUATION_GATES_PASSED` |
| GrowthProgram | `DRY_RUN / RAMPING` | `DRY_RUN / RAMPING` |
| Program activation decision | `KEEP_RAMPING` | `KEEP_RAMPING` |
| Campaign 总数 | 2 | 2 |
| GrowthProgram Campaign 数 | 1 | 1 |
| 第二个 Campaign | `COMPLETED` | `COMPLETED` |
| 来源 / Program 企业数 | 8 / 8 | 8 / 8 |
| 跨批次不同企业数 | 16 | 16 |
| Program 初次模拟送达 / 跟进 | 6 / 1 | 6 / 1 |
| Program DeliveryAttempt / Provider 回执 | 7 / 7 | 7 / 7 |
| 客户侧外部副作用 | 0 | 0 |

第二批次必须与来源批次企业集合不相交，不能向第一批已触达或已退订企业产生重复发送意图；来源与
Program 产生的 DRY_RUN 抑制记录必须继续生效。

### 五类 Graduation 分支

| 分支 | 固定输入的确定性结果 | 正式结果 |
| --- | --- | --- |
| 正向业务结果 | `PROMOTE` | `PROMOTE` |
| 有深度行为但无合格业务结果 | `ITERATE` | `ITERATE` |
| 投诉等不可覆盖风险 | `STOP` | `STOP` |
| 样本不足 | `INCONCLUSIVE` | `INCONCLUSIVE` |
| 关键门槛未知 | `REVIEW` | `REVIEW` |

正式命令中的五分支 matrix 是版本化规则的确定性输入/输出证据；正向 `PROMOTE` 还必须实际落库并原子
创建同模式 GrowthProgram。不得把 Agent 推荐、页面访问率或纯函数分支结果冒充已落库转正。

### Program Memory

| 验收项 | 预期 | 正式结果 |
| --- | --- | --- |
| Program Memory v1 | `SUPERSEDED` | `SUPERSEDED`，hash `sha256:d5332e…38e7b` |
| Program Memory v2 | `ACTIVE` | `ACTIVE`，`memory-record:ce7f8af3-ebb9-5bb1-a0c6-b786fea3aac8:v2` |
| v2 lineage | 引用 v1、第二个 Campaign、Program TeamRun 与结果 hash | 已核对；v2 hash `sha256:63b0d9…34f90` |
| 事实等级 | `CONTEXT_ONLY`，`real_market_evidence=false` | 已核对，且不能授权发送、扩区或扩预算 |

MemoryRecord 只提供带来源、版本和有效期的模拟上下文，不能授权发送、修改批准 Claim 或进入 LIVE
workspace。

### Temporal、幂等与恢复

| 验收项 | 通过条件 | 正式结果 |
| --- | --- | --- |
| Program Supervisor | Timer 唤醒并完成 1 个 Program Campaign 后安全停止 | 通过；`completed_campaign_runs=1`、`stopped=true` |
| Continue-As-New | 同一稳定 Workflow ID 下至少 1 次 continuation | 通过；`continuation_count=1` |
| PostgreSQL receipts | start/completion receipt hash 均存在且 reconciliation 已清空 | 通过；两个 receipt hash 均已核对 |
| Program Journey v2 | child Workflow/Run receipt 与 TeamRun、Supervisor 完全一致 | 通过；TeamRun `COMPLETED / PROGRESSED` |
| Graduation 重放 | 复用同一不可变 decision/Program | 通过；`graduation_reused=true` |
| Campaign 重放 | 复用同一 Program Campaign 和 fingerprint | 通过；连续两次为 `program_campaign_reused=true` |
| TeamRun 重放 | 复用同一 Workflow，账本与 Memory 不变 | 通过；`program_team_run_workflow_reused=true`、`ledger_unchanged=true` |
| Temporal Replay | 当前 binding 的要求 history 全部通过，无 nondeterminism | 通过；权威验收 5 条 history，全局恢复回归 77 条 history |

正式标识：

```text
Organization:               cb3a3273-f9ba-4c16-984a-2ae42bd2089f
RuntimeBinding:             696a61b3-d012-4219-964a-81d75f589a62
Source Experiment:          d0a6a9f2-7017-47c5-8b7d-78428d40636d
GraduationDecision:         748aee49-eac6-4c57-991b-0144ce59bd4a
GrowthProgram:              3a045b2b-c8d6-423b-8cdc-71be89a3627c
Source Campaign:            12533fc6-34e9-4d42-a1fb-4436180a8a76
Program Campaign:           ab7e1660-1a1f-46cd-bb01-2161dec8a9c1
Program TeamRun:            a91a8497-99b7-48c4-a487-bfdf93e848b7
Program Supervisor Workflow:showra-growth-program-supervisor:f2a2a6a2-b358-4b8b-babb-07f30439f8e5:epoch-2:program-3a045b2b-c8d6-423b-8cdc-71be89a3627c:v2
Supervisor first/result Run:019fd702-f5d6-7a6d-9bd1-4cc8eadef7f5 / 7a9c2828-8f84-4174-9330-bd0eaa5a4edf
Program Journey Workflow:   showra-growth-program-journey:f2a2a6a2-b358-4b8b-babb-07f30439f8e5:epoch-2:campaign-ab7e1660-1a1f-46cd-bb01-2161dec8a9c1:v2
Program Journey Run:        019fd702-fad5-75f7-ba29-29610b210fe6
Replay history count:       5
```

## deny-egress 补充证据

`scripts/growth/verify-slice4-deny-egress.sh` 返回
`SLICE4_DENY_EGRESS_COMPLEMENTARY_ACCEPTED`。已核对：

- 容器使用 `--network none`、只读根文件系统、`--cap-drop ALL` 与
  `no-new-privileges`；
- 只有 loopback，无默认 IPv4/IPv6 路由，DNS、公网 IP 和宿主代理绕过均失败；
- 容器不挂载仓库、Docker socket、dotenv 或外部凭据；
- 同一固定业务路径完成 `PROMOTE → RAMPING GrowthProgram → 第二个 Campaign → Memory v2`；
- `external_side_effect_count=0`；
- 输出明确声明 SQLite 为 ephemeral/complementary，并包含
  `does_not_replace_postgresql_acceptance=true`。

容器观测值为 `interface_names=["lo"]`、无默认 IPv4/IPv6 路由、代理环境为空，DNS 与公网 IPv4
连接均被阻断；仓库、Docker socket 与 dotenv 均未挂载。隔离路径仍完成同模式转正、第二个 Campaign、
Memory v2 与 7 个模拟 Provider receipt，外部副作用为 0。

该门禁不证明 PostgreSQL locking、RLS 或事务语义，也不独立授予 `DRY_RUN_E2E_ACCEPTED`。

## 严格证据边界

PostgreSQL + Temporal 权威验收、deny-egress 补充验收和质量门禁均已通过。因此本记录的
`DRY_RUN_E2E_ACCEPTED` 最多证明：

- 固定模拟场景的同模式实验转正；
- 第二个有限 Campaign 继续复用硬门槛、Claim、策略、预算、频率、抑制和幂等路径；
- Program Memory v1→v2 的可追溯演进；
- Timer 驱动 Program Supervisor、Continue-As-New、PostgreSQL receipt 与 Temporal Replay；
- 客户侧外部副作用为 0。

即使通过，也**不证明**：

- 找到了真实企业或真实买家；
- 真实邮件、消息、表单、页面托管或渠道送达；
- 真实市场需求、询价、索样或商业转化；
- LIVE Provider、LIVE 合规、LiveAdmissionDecision 或真实外发资格；
- 多轮长期持续运营、生产 HA、备份、retention、加密或多组织负载。

Slice 4 只完成固定场景的第二批次垂直闭环。持续运行基础仍属于 Slice 5；真实只读市场证据和 LIVE
Shadow 属于后续独立切片，任何真实外发继续保持 fail closed 并等待单独授权。

## 尚未完成

- Slice 5 的生产加固、多组织长周期负载、故障注入、备份/恢复、retention 与告警尚未验收；
- 没有真实 Search/Page/Channel Provider、真实企业研究或 LIVE 客户侧副作用；
- 没有真实市场结果，不能据此自动增加预算、扩展国家或创建 LIVE 执行链；
- 任何真实发送仍须独立人工授权与 LiveAdmissionDecision，并继续保持 fail closed。
