# Showra Growth Agent Sandbox

这是一个隔离的框架验证工程，用于回答一个有限问题：

> PydanticAI 负责类型化 Agent 推理、Temporal 负责可恢复编排时，是否能够支撑“每家供应商企业一个持续运行的 AI 营销团队”的核心技术形态？

它不是正式 Showra Growth 实现。ADR-0004 已将 PydanticAI + Temporal 接受为正式实现基线，但该决策
不等于生产可用，也不允许把本目录代码直接导入正式模块；完整项目规格、领域模型、状态机、API、
页面和实施切片以 `docs/growth/PROJECT_SPEC.md` 为准。

## 本次验证范围

沙箱实现两层运行时：一个轻量、可换代的公司级 Supervisor，以及由它启动的有界营销团队周期：

```text
SINTERA 场景 Fixture
        ↓
CompanyGrowthSupervisorWorkflow
        ↓ 每轮启动一个有界 Child Workflow
CompanyGrowthTeamWorkflow
        ↓
PortfolioStrategist
        ↓ 结构化 AgentArtifact
MarketResearcher
        ↓ 结构化 AgentArtifact
RiskReviewer
        ↓ ALLOW_DRY_RUN / BLOCK
GrowthLead
        ↓ 结构化决策
SimulationChannel Activity
        ↓
等待模拟客户事件或 72 小时计时器
        ↓
一次模拟跟进，或询价转 Handoff
        ↓
组织级已触达账户抑制
        ↓
等待下一轮 / 暂停 / 停止 / Continue-As-New
```

Supervisor 只保存代次、周期计数、状态和当前 Child Workflow ID，不保存完整研究材料或 Agent 对话。测试通过三轮上限结束；不设置上限时，它会持续等待下一轮，直至收到停止 Signal。

四个 Agent 使用独立名称、Prompt 和结构化输出：

| Agent | 当前职责 |
| --- | --- |
| `portfolio_strategist_v1` | 从固定产品组合中提出产品—市场假设 |
| `market_researcher_v1` | 验证直接客户层级并返回模拟企业渠道 |
| `risk_reviewer_v1` | 审查事实、产业链、渠道及承诺边界，只能批准 Dry-run |
| `growth_lead_v1` | 综合前三个带来源产物，形成一次受控运行决策 |

每个 Agent 都通过 PydanticAI `TemporalDurability` 接入 Temporal；模型请求由 Temporal Activity 承载，Workflow 负责可重放的确定性协调。

## 核心结构

```text
src/showra_growth_sandbox/
├── agents.py       # PydanticAI Agent、TestModel 和固定 Agent 名称
├── activity_names.py # 稳定、版本化的 Activity 名称
├── contracts.py    # 跨 Workflow/Activity 边界的版本化 Pydantic Contract
├── workflows.py    # 公司团队的单周期 Temporal Workflow、Signal 和 Query
├── supervisor.py   # 公司级长期 Supervisor、子流程与 Continue-As-New
├── runtime.py      # PydanticAIPlugin 与 Worker 注册
├── journal.py      # 本地 SQLite Journal 和幂等 Simulation Activity
├── fixtures.py     # SINTERA 粉末冶金固定场景
├── demo.py         # 三个全本地演示场景及 JSON 汇总输出
└── egress_probe.py # Docker 无网络运行验收
```

Temporal 保存 Workflow 推进位置；`SandboxJournal` 使用独立 SQLite 文件记录：

- 带来源关系的 Agent 产物；
- 已接受的模拟客户事件；
- 模拟发送结果；
- Activity 尝试次数；
- 用于模拟“已提交但响应前故障”的一次性标记。

这里的 SQLite 只是验证 Activity 幂等与 Workflow 外持久化边界，不代表正式 Growth 会采用 SQLite。正式业务真相仍应由 Growth 自己的 PostgreSQL 与确定性服务层负责。

## 强隔离边界

本目录受 [AGENTS.md](AGENTS.md) 约束，并采用以下失败关闭策略：

- 不导入 `services/api` 或 `services/growth_api` 的 Django 模型；
- 不读取根目录 `.env`；
- 不连接 Catalog 数据库、Growth 数据库或 Redis；
- 不注册 Search、Showra Page、Channel 等任何 LIVE Provider；
- 不读取真实企业联系方式，也不创建真实页面或真实发送；
- `pydantic_ai.models.ALLOW_MODEL_REQUESTS = False`，只允许本地 `TestModel`；
- Workflow 仅接受 `ExecutionMode.DRY_RUN`；
- 模拟发送 Activity 会再次检查运行模式，非 `DRY_RUN` 立即失败；
- 所有模拟发送回执固定记录 `simulation=true` 和 `external_side_effect_count=0`；
- Workflow 内不执行 ORM、文件、网络或系统时间 I/O，SQLite 操作只存在于 Activity；
- Agent 名称、Workflow 名称、Task Queue、Activity 名称和 Contract 都带稳定版本。
- 独立 deny-egress 镜像在运行时仅保留 loopback，不存在默认路由，且不挂载宿主机目录或 Docker Socket。

`ExecutionMode` 枚举中保留 `SANDBOX` 和 `LIVE` 只为验证契约边界；沙箱没有进入这两种模式的运行路径。

## 环境要求

- Python 3.12+
- `uv`
- 首次运行 Temporal Python 测试环境所需的本地测试服务器组件
- Docker（仅操作系统级 deny-egress 验收需要）

沙箱拥有独立 `pyproject.toml`、`.venv` 和 `uv.lock`，不会向 `services/growth_api` 添加依赖。当前锁文件中的 Python 包来源为阿里云 PyPI 镜像。

在仓库根目录同步依赖：

```bash
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY \
    -u http_proxy -u https_proxy -u all_proxy \
    UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple \
    uv sync \
      --project experiments/growth_agent_sandbox \
      --all-groups \
      --frozen
```

该命令不使用 Clash 代理。不要把真实模型或 Provider 密钥写入本目录。

## 运行演示

从仓库根目录执行：

```bash
uv run --project experiments/growth_agent_sandbox growth-agent-sandbox
```

默认使用临时 SQLite Journal，进程结束后自动清理。若要保留 Journal 以便检查：

```bash
mkdir -p artifacts/growth-agent-sandbox

uv run --project experiments/growth_agent_sandbox \
  growth-agent-sandbox \
  --journal artifacts/growth-agent-sandbox/run.sqlite3
```

命令运行三个场景：

1. `sintera-followup-v1`：初次模拟发送在数据库提交后故障一次，Temporal 重试；随后显式重复同一发送命令；72 小时无互动后自动产生一次模拟跟进。
2. `sintera-inquiry-v1`：发送后接收同一个询价事件两次；第一个事件创建 Handoff，重复事件被 Workflow 去重。
3. `sintera-company-team-v1`：Supervisor 连续运行三轮、跨一次 Continue-As-New；第一轮完成模拟触达，后两轮因组织级重复账户抑制而停止发送。

Temporal 的 time-skipping 测试环境会把 72 小时等待自动推进，因此演示无需真实等待三天。输出是 JSON，包含三个 Workflow 结果、SQLite Journal 摘要及零外部副作用声明。

## 质量检查

```bash
uv run --project experiments/growth_agent_sandbox \
  ruff check experiments/growth_agent_sandbox

uv run --project experiments/growth_agent_sandbox \
  ruff format --check experiments/growth_agent_sandbox

uv run --project experiments/growth_agent_sandbox \
  pytest experiments/growth_agent_sandbox/tests
```

请保留显式测试路径；在 Monorepo 根目录执行裸 `pytest` 会错误收集其他 Python 项目。当前本机完整结果为 `10 tests passed`，沙箱 Ruff 检查与格式检查均通过。这些命令只检查沙箱，不代替正式 Growth 的 `make growth-check`。

### 冻结证据

当前结果冻结为 `growth-agent-sandbox-2026-08-06-v1`：

```text
执行日期：2026-08-06
PydanticAI：2.24.0
Temporal Python SDK：1.31.0
测试：10 passed
Ruff：check/format 均通过
source+lock manifest SHA-256：318f5dc4c7e41a961652c53b8874e253df6b6914d83d595234f50b5f5c4b2a44
```

哈希覆盖沙箱的 `.dockerignore`、`.gitignore`、`Dockerfile.egress`、`pyproject.toml`、`uv.lock`、
`scripts/`、`src/` 和 `tests/`；排除 README、AGENTS、虚拟环境、缓存与 artifacts。复算命令：

```bash
find experiments/growth_agent_sandbox \
  \( -path '*/.venv' -o -path '*/.pytest_cache' -o -path '*/.ruff_cache' \
     -o -path '*/__pycache__' -o -path '*/artifacts' \) -prune -o \
  -type f ! -name 'README.md' ! -name 'AGENTS.md' ! -name '.DS_Store' -print \
  | LC_ALL=C sort \
  | while IFS= read -r source_file; do shasum -a 256 "$source_file"; done \
  | shasum -a 256
```

任何被覆盖文件或 lockfile 改变后都必须签发新 evidence ID；不得继续引用本证据结论。

## 操作系统级零外发验证

从仓库根目录运行：

```bash
experiments/growth_agent_sandbox/scripts/verify-deny-egress.sh
```

构建阶段通过阿里云 PyPI 和 Docker 的 DaoCloud 镜像配置获取依赖；运行阶段使用：

```text
--network none
--read-only
--cap-drop ALL
--security-opt no-new-privileges
```

镜像内的 Temporal Server 与 Worker 只通过 loopback 通信。验收会同时确认：只有 `lo` 网卡、没有默认路由、外部 IPv4 和 DNS 均不可达、代理变量为空、三轮 Supervisor 正常结束、重复账户没有再次触达、外部客户副作用为零。镜像不加入 `showra_default` 网络，不发布端口，也不挂载 Showra 数据目录。

## 验收项

| 验收项 | 验证方式 | 当前边界 |
| --- | --- | --- |
| Agent 输出为严格结构 | Pydantic `extra="forbid"` Contract 与 Workflow 测试 | 只覆盖固定 TestModel 输出 |
| Agent 产物可追溯 | `AgentArtifact.source_artifact_ids` 与 SQLite Journal | 未接正式审计表 |
| 72 小时等待可快速验证 | Temporal time-skipping | 未验证真实三天运行 |
| Activity 提交后故障可恢复 | 首次发送提交后抛错，Temporal 重试 | 只验证本地 SQLite Activity |
| 重复发送不产生第二条记录 | 组织级 `idempotency_key` 唯一约束 | 未接真实 Channel Provider |
| 重复客户事件不会重复处理 | Workflow 内 `event_id` 去重 | 未接真实签名 Webhook |
| Worker 生命周期恢复 | 停止首个 Worker，以新 Worker 重放历史并处理待决 Signal | 另有独立进程强杀测试 |
| Worker 进程强杀恢复 | Activity 提交后 `Process.kill()`，不同 PID Worker 重连恢复 | 未覆盖 Temporal Server 同时故障 |
| Workflow 可回放 | 用 Temporal `Replayer` 回放已完成历史 | 只验证当前代码与当前历史版本 |
| 长期 Supervisor 换代 | 三轮运行跨一次 Continue-As-New，逐 Run Replay | 未确定生产历史阈值与升级策略 |
| 暂停、恢复和停止 | Signal 控制轮次；停止时取消活跃 Child | 未接正式控制 API 与权限 |
| 跨轮账户抑制 | 每轮从 Journal 查询已触达账户，重复账户不再发送 | 未接正式全局抑制表与频率策略 |
| 组织数据分区 | 两个组织复用相同场景、账户和事件 ID 并行运行 | 只验证 Workflow/SQLite 键，不代表正式 RBAC |
| 询价停止自动流程并转 Handoff | `INQUIRY_SUBMITTED` Signal 场景 | 未接正式接管中心 |
| 非 Dry-run 失败关闭 | Workflow 与发送 Activity 双重校验 | 未覆盖正式模式切换授权 |
| 外部客户副作用为零 | 无 LIVE Provider、测试模型、模拟回执计数 | 不代表真实 Provider 已安全验收 |
| OS 级网络不可达 | Docker `--network none` 内运行完整三轮 Supervisor | 只覆盖该固定本地镜像和场景 |

## 已经证明的内容

在这个小型、固定且完全模拟的场景内，沙箱可以证明：

- PydanticAI 2.x Agent 可以通过官方 Temporal 集成参与可恢复 Workflow；
- 多个专业 Agent 可以用版本化、结构化产物串联，而不是共享不可审计的自由文本记忆；
- Agent 结论可以先经过独立 RiskReviewer，再由 GrowthLead 决策；
- Temporal 计时器可以表达“等待客户行为，否则跟进”的流程；
- Activity 在“写入成功但调用方未收到响应”的故障窗口中能够依靠业务幂等键安全重试；
- 相同发送命令和相同模拟事件能够被去重；
- 停止一个 Worker 后，替换 Worker 能从 Temporal 历史重放并继续处理事件；
- Worker 独立进程在提交后被强杀时，不同 PID 的替换 Worker 能恢复且不重复发送；
- 当前版本 Workflow 可以重放其已完成历史而不发生非确定性错误；
- 轻量 Supervisor 可以启动有界子流程、暂停/恢复、取消活跃子流程，并通过 Continue-As-New 保持跨代统计；
- 组织级已触达账户能阻止后续轮次再次触达同一模拟企业；
- 两个组织即使复用相同业务标识，Journal 记录和模拟发送也按组织分开；
- 在只有 loopback、无默认路由且外部 DNS/IP 均不可达的容器中，完整 Supervisor 链路仍能运行；
- Dry-run 可以走真实形状的状态、产物、事件、发送回执与 Handoff 路径，同时不触发客户侧副作用。

以上结论只在当前 Fixture、TestModel、本地 Temporal 测试服务器和 SQLite Journal 范围内成立。

## 尚未证明的内容

沙箱没有证明以下能力，不能据此对外宣称 Showra Growth 已具备这些能力：

- 正式 Growth 领域对象、数据库迁移、API、页面、RBAC、组织隔离和审计已经实现；
- 公司团队能在生产环境跨天、跨周持续运行；
- Temporal Server 重启、集群故障、跨代码版本升级和历史兼容已通过验证；
- 多企业并发、公平调度、成本上限、背压和历史膨胀已经解决；
- 生产用 Continue-As-New 阈值、Worker Versioning 和跨版本 Contract 迁移策略已经确定；
- Qwen、OpenAI 或其他真实模型的输出质量、费用、延迟和稳定性满足要求；
- AI 能正确扫描真实 50 个产品、发现真实市场机会或选择最佳产品；
- 真实 Catalog、SearchProvider、ShowraPageProvider、ChannelProvider 或 Webhook 已接入；
- 真实邮件能够合法送达，退订、投诉、频率、预算和抑制策略已经生产验收；
- 打开率、回复率、询价率或商业转化效果得到验证；
- 正式 Django/PostgreSQL 适配、生产 Temporal 运维与 LIVE 安全门已经通过；ADR 的框架选择不提供这类
  实现证据，也保留通过 AgentRunner/Workflow adapter 迁移的退出路径。

## 正式集成的进入边界

ADR、完整规格、真相边界、版本策略和三模式隔离设计已经完成，可按规格进入 Slice 1 的正式控制平面，
但只能重新实现契约，不能复制或导入沙箱模块。以下生产证明仍必须按后续切片完成：

1. 在正式 Django/PostgreSQL 中实现组织隔离、command/inbox/outbox、幂等、审计和对账。
2. 对正式 Workflow/Activity/Contract 做 Replay、跨版本、Server/Worker 故障和长期 history 测试。
3. 在存储、身份、Secret、日志与网络层实施并负向验证 DRY_RUN/SANDBOX/LIVE 隔离。
4. 完成真实 50 产品扫描、完整八角色、资源上限、多租户公平性和 production-equivalent Conformance。
5. 只有后续 LIVE Shadow/Admission/Canary 通过，才允许注册真实 Provider 或产生客户侧副作用。

本目录始终保持可删除、可替换、与正式部署无依赖的实验性质。
