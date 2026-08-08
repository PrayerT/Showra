# Showra Growth Slice 3 本地验收记录

> 当前阶段提示（2026-08-08）：本页是历史验收快照，其中“尚未完成/下一步”已被后续 Slice 部分取代；
> 当前事实和剩余任务以 [`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md) 为准。

验收日期：2026-08-06  
执行模式：`DRY_RUN / OFFLINE_REPLAY`  
验收组织：`sintera-slice2`  
固定 Scenario：`sintera-slice3-journey-v1`

## 结论

Slice 3 已在本地真实 PostgreSQL 与 Temporal Server 上完成
production-equivalent DRY_RUN Journey 验收。系统从 Slice 2 选中的粉末冶金齿轮产品—市场假设出发，
自动创建 MarketExperiment 与 Campaign，处理 8 家固定模拟企业，完成硬门槛、页面与消息、策略审核、
幂等模拟送达、行为事件、一次跟进、退订抑制和人工接管。正常账户没有逐家人工审批，客户侧外部
副作用始终为 0。

当前结论为 **`DRY_RUN_JOURNEY_ACCEPTED`**。它允许项目进入 Slice 4 的实验转正与持续
GrowthProgram，但不代表 `DRY_RUN_E2E_ACCEPTED`，不证明找到了真实买家、产生了真实互动或具备
LIVE 外发资格。

## 固定业务结果

| 验收项                          |  结果 |
| ------------------------------- | ----: |
| Campaign `target_count`         |    10 |
| 实际 ProspectJourney            |     8 |
| 通过账户硬门槛                  |     6 |
| `EXCLUDED`                      |     1 |
| `REVIEW`                        |     1 |
| 企业渠道 / 定制页               | 6 / 6 |
| 初次模拟送达                    |     6 |
| 条件化自动跟进                  |     1 |
| DeliveryAttempt / Provider 回执 | 7 / 7 |
| 页面与行为事件                  |     6 |
| 销售 Handoff                    |     2 |
| 账户审核 Handoff                |     1 |
| 永久抑制记录                    |     1 |
| 客户侧外部副作用                |     0 |

四个有界 TeamWorkItem 按固定顺序运行并各自产生一个已接受 Artifact：

```text
AccountResearcher       DISCOVER_AND_SCREEN
→ ContentSpecialist     PREPARE_AND_DELIVER
→ ExperimentManager     SCHEDULE_FOLLOWUP
→ EngagementAgent       APPLY_EVENTS_AND_FOLLOWUP
```

PostgreSQL 最终投影为：

| 对象                                         |         数量 |
| -------------------------------------------- | -----------: |
| AgentArtifact / ArtifactApplication          |        4 / 4 |
| EvidenceObject / GateResult / ScoreComponent | 24 / 48 / 40 |
| ChannelEndpoint / PersonalizedPageVersion    |        6 / 6 |
| MessageVersion / PolicyDecisionRecord        |        7 / 7 |
| DeliveryAttempt                              |            7 |
| BudgetReservation / FrequencyReservation     |        7 / 7 |
| FollowupSchedule / EngagementEvent           |        6 / 6 |
| AutomationStopLatch / Handoff                |        3 / 3 |
| SuppressionEntry                             |            1 |

最终 Journey 状态分布：`SENT=1`、`ENGAGED=2`、`HANDOFF=2`、`DO_NOT_CONTACT=1`、
`EXCLUDED=1`、`REVIEW=1`。6 个事件覆盖两次页面打开、一次规格查看、一次询价、一次索样和一次退订；
退订即时停止自动化并写入跨活动抑制名单。

## 幂等、恢复与运行时证据

- Campaign：`3902952c-2ce6-4e38-ab88-6d4aa63ac714`
- Journey TeamRun：`a912ab60-8de9-417f-abb3-8ef4b3e72624`
- 成功 Temporal run：`019fd60c-bfe4-729c-bf72-f65000c65e94`
- 最终 TeamRun：`COMPLETED / PROGRESSED`
- 四阶段 Receipt 形成严格的前序链，每个结果文档均与 PostgreSQL 投影和计数相符。
- 两次顶层 `run_sintera_slice3_acceptance` 均返回 `accepted=true`；每次命令内部又重复执行一次
  Experiment/Campaign 与 Journey 复用验证。所有重跑均返回同一 Campaign、TeamRun、Temporal 结果和
  7 条 DeliveryAttempt，没有重复发送意图或 Provider 回执。
- 当前 binding 的 8 份 Portfolio/Journey 历史 Replay 通过；发布前全局 19 个 binding、71 份未过
  retention 的历史 Replay 通过，缺失项仅为协议允许的 optional Supervisor history。
- 最终 Worker state dir：`/tmp/showra-growth-company-worker-rolling11-501`；源码、运行 build 与 Temporal
  current 均为 `slice3-company-067fe164c635f85d`，Workflow/Activity 精确 poller 指向同一 Worker。

真实故障恢复暴露并修复了以下问题：

1. 最小权限 Worker 对不可变 StopLatch 与 EngagementEvent 使用 `SELECT FOR UPDATE`，PostgreSQL 正确
   拒绝；父 Journey 已承担串行化，因此移除不必要的 UPDATE 锁而不扩大角色权限。
2. 页面 Provider 的创建回执与可变页面状态原先共用内存对象；重启后现将不可变创建 Receipt 与页面
   状态分离，重复创建只返回同一版本。
3. TeamRun 过期恢复从“只允许空运行”升级为严格验证“已提交阶段前缀 + 下一阶段连续子前缀”；校验
   Artifact、Application、Receipt 前序链、请求 hash、结果引用、企业顺序、发送意图、预算/频率和
   后续对象均一致后才续期。篡改或不连续状态失败关闭。
4. 新 Worker 提交已有 `PREPARED` 意图时，会重新执行零网络 Provider discovery，按固定 endpoint ref
   选择同一端点，逐字段核对不可变栅栏，再重做验证与 preparation；不会依赖旧进程内存，也不会换
   idempotency key。
5. Portfolio 与 Journey TeamRun 可合法共享同一 runtime binding。Slice 2 汇总器已改为接收
   `prepare` 返回的精确 TeamRun ID，并复核完整 control scope，避免把已完成 Journey 误认为重复
   Portfolio run。

该恢复过程最终使用了有界恢复预算 6 次并成功完成；第 7 次仍会被拒绝。恢复次数不是放宽发送策略，
每次均先验证已有数据库前缀，且最终外部副作用计数为 0。

## 隔离与 deny-egress 证据

- PostgreSQL `showra_growth_dry_run` 角色只拥有所需的 SELECT、INSERT 与列级 UPDATE；没有 superuser、
  create DB/role、inherit、replication 或 bypass RLS 权限。
- DRY_RUN、SANDBOX、LIVE 三种模式的可见性、最小写权限、跨组织/模式父对象和 Artifact producer-role
  拒绝探针全部通过；探针在单事务中执行并回滚。
- 正式 deny-egress 镜像在 `--network none`、只读根文件系统、无额外 capability、
  `no-new-privileges` 下运行；容器中只有 loopback，没有默认 IPv4/IPv6 路由，DNS 与公网连接被阻断。
- deny-egress 容器没有仓库挂载、Docker socket、dotenv、代理或带凭据环境变量；在这些限制下仍完成
  50 产品 → 8 Journey → 7 回执 → 3 Handoff → 1 抑制的完整固定场景，并报告外部副作用为 0。

## 质量门禁

- Growth 后端：522 项收集，520 passed、2 skipped。
- Ruff lint 与 formatter：277 个文件通过。
- Django migration drift：`No changes detected`。
- Provider Contract、Registry 与 Conformance Suite：通过。
- Growth Web：TypeScript 通过，Vitest 9 passed，production build 通过。
- 根级 Admin、Growth、Showroom Web typecheck/build：通过；Admin 仍有既有的大 bundle warning。
- PostgreSQL 正式 Slice 3 acceptance 连续两次通过。
- Temporal 当前 binding Replay 与全局 rolling replay：通过。
- OS deny-egress acceptance：通过。

## 尚未完成

- 尚未实现 `GraduationDecision → GrowthProgram(RAMPING) → 第二个 Campaign`，因此实验仍未转正，不能
  标记完整 `DRY_RUN_E2E_ACCEPTED`。
- 尚未实现跨 TeamRun 的持久 MemoryRecord、周期 Timer/Catalog 唤醒和持续第二批次。
- Search、Page、Channel、Event 仍为冻结 Simulation Provider；没有验证真实企业、真实公开渠道、
  真实页面托管或真实买家持续发现。
- 没有任何 LIVE Provider、LIVE 凭据、真实邮件/消息/表单发送或客户侧写操作。
- 生产 HA、备份、长期 retention、加密、删除和大规模多组织负载属于后续加固切片。

下一步进入 Slice 4：实现五类 GraduationDecision，固定正向场景必须实际完成
`PROMOTE → GrowthProgram(RAMPING) → 第二个 Campaign`，并继续通过 Slice 3 的策略、频率、预算、
抑制、幂等、Replay 和零外发门禁。
