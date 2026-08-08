# Showra Growth Slice 5A fresh 一键验收记录

> 当前阶段提示（2026-08-08）：本页保留 DRY_RUN 历史证据和降级边界；当前事实和剩余任务以
> [`CURRENT_STATUS_AND_PLAN.md`](./CURRENT_STATUS_AND_PLAN.md) 为准。

验收日期：2026-08-06  
执行模式：`DRY_RUN / OFFLINE_REPLAY`  
当前状态：**`SLICE5A_FRESH_DRY_RUN_ACCEPTED`**

> 证据边界更正（2026-08-07）：本页记录的历史运行发生在 fresh 脚本第二次重置数据库 ACL、但尚未把
> LIVE Shadow `network`、`ledger`、`broker` 三个角色重新加入 `CONNECT` 白名单的版本上。因此该
> 结果只保留为 Slice 5A DRY_RUN 历史证据，**不能作为 exact-operation Broker（B）或 Slice 7 的
> 验收证据**。修正后的脚本必须在新鲜 PostgreSQL 上重新执行，才能产生新的 B 验收候选证据。

## 结论

Slice 5A 已将 fresh PostgreSQL、模式角色、迁移、冻结 Catalog 投影、Slice 2 legacy 前置、Slice 3
升级、Slice 4 转正/第二 Campaign、独立 Temporal namespace、Company Worker、模式隔离与 deny-egress
收敛为一个命令：

```bash
make growth-slice5a-fresh-acceptance
```

正式 v2 验收从空数据库开始，完整命令内部连续执行两次顶层 Slice 4 链路；两次稳定 ID、业务摘要和
canonical 持久账本完全一致，客户侧外部副作用为 0。脚本只停止自己启动且 PID 血缘匹配的 Worker，
数据库与 namespace 保留供审计。

## 正式证据

权威结果文件位于本地忽略目录：

```text
artifacts/growth/slice5a/v2-20260806a/evidence.json
```

| 项目 | 正式结果 |
| --- | --- |
| 数据库 | `showra_growth_slice5a_v2_20260806a`，本次生命周期新建 |
| Temporal namespace | `showra-growth-slice5a-v2-20260806a` |
| Company task queue | `showra-growth-portfolio-offline-replay-v1` |
| Worker build | `slice3-company-f57a6a4a381736b4` |
| 顶层完整运行 | 2 次 |
| Temporal Replay | 5 条要求 history |
| canonical ledger | 两次完全一致 |
| 客户侧外部副作用 | 0 |

canonical 账本冻结以下计数：

```text
PortfolioReadModel       50
PortfolioSnapshot         2  （epoch 1 legacy + epoch 2 current）
ProductSnapshot          24  （每代按需加载 12）
ProductMarketHypothesis  12  （每代 6）
GrowthMandate             2
TeamRuntimeBinding        2
TeamRun                   4
MarketExperiment          1
GraduationDecision        1
GrowthProgram             1
AutopilotCampaign         2
ProspectJourney          16
DeliveryAttempt          14
EngagementEvent          12
Handoff                   6
SuppressionEntry          2
MemoryRecord              2
```

正式 canonical fingerprint 为
`sha256:e18025c6ec948ebdef0a3089fb15d62a176ac8c3a61d992822de4c1f30906f5e`；摘要
fingerprint 为 `sha256:fc5b1971c9231d283b78d84d07501dc3ea8524be66c167a84f49ed56489eef1b`。

## 恢复证据

v1 环境在门禁开发期间分别暴露并保留了三个问题：控制平面错误使用 mode Worker 身份、Worker PID
早于 poller/current 就绪的启动竞态、以及对不可变两代账本的错误单代预期。修复后未删除数据库或
namespace，而是在同一环境续跑成功：

```text
database:  showra_growth_slice5a_v1_20260806a
namespace: showra-growth-slice5a-v1-20260806a
result:    SLICE5A_FRESH_DRY_RUN_ACCEPTED
```

这证明前置投影、legacy scan、Temporal TeamRun、升级后 binding 与完整 Slice 4 账本可以按已提交阶段
安全恢复；不会通过删库或手工补写掩盖失败。

## 门禁范围

一键脚本同时验证：

- 该次历史运行的目标数据库显式撤销了 `PUBLIC CONNECT`，但重复 ACL 段只重新授予 owner 与三种
  mode role；这正是上述证据降级的原因；
- DRY_RUN/SANDBOX/LIVE 的可见性、最小写权限和跨模式拒绝；
- 管理命令与 Worker 禁止读取仓库 `.env`，不注入 LIVE/Provider 凭据；
- Company Worker 使用独立 `0700` 状态目录，并对启动 health 做有界重试；
- `--network none` deny-egress 容器只有 loopback，无默认路由、DNS、宿主代理、仓库挂载或 Docker
  socket；
- 两次顶层执行不会增加 operation、Campaign、DeliveryAttempt、receipt、Memory 或 Audit 账本；
- 所有模拟 DeliveryAttempt 都保留唯一幂等键和完整模拟 Provider receipt；
- 所有持久业务对象均为 `DRY_RUN + simulation=true`，外部副作用为 0。

## 严格边界

`SLICE5A_FRESH_DRY_RUN_ACCEPTED` 只证明 fresh/恢复/幂等的一键部署基础。它不证明：

- 找到了真实企业、直接采购账户或真实买家信号；
- 真实 Search/Page/Channel Provider 或真实渠道送达；
- 当前 50 个 Catalog 产品具备真实可对外使用的批准 Claim；
- AI 产品市场判断已通过独立专家金标；
- 多组织长周期公平性、完整生产 HA、备份、retention 或告警；
- LIVE Shadow、LiveAdmission 或 LIVE Canary 获得授权。

真实外部发送继续 fail closed。下一子切片是 Slice 5B 多组织/多轮持续 DRY_RUN；真实市场验证必须先
建设无发送能力的只读 LIVE Shadow，并独立验证产品事实、企业主体、直接采购角色和来源许可。
