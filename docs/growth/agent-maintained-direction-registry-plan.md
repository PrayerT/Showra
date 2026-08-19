# Growth 方向数据 Agent 自治改造计划

> 状态：草案
> 范围：只改 Growth 后端（`services/growth_api`），不改前端。
> 目标：移除业务方向的代码硬编码，改为「用户可配置 + Agent 可提案维护 + 确定性准入」；安全内核保持 fail-closed。

## 1. 目标与原则

### 1.1 目标

把当前写死在代码里的「方向」逐步下沉为可版本化、可审计的数据：

- 来源目录
- 行业 / 地区覆盖
- 研究轮次与 provider lane 策略
- SINTERA 产品-行业画像
- 场景与 fixture 选择
- Agent 指令 / 模型绑定 / 策略阈值

### 1.2 原则

1. **方向数据化**：业务方向以数据记录存在，Agent 可提案，确定性服务可准入。
2. **安全内核不外包**：SSRF、PII、DNS pin、验签、预算/频率、发送许可、外部副作用计数继续是确定性代码。
3. **用户输入与 Agent 提案分离**：用户通过 API 直接配置授权边界；Agent 只能提案，不能直接批准。
4. **所有变更可回放**：新策略必须有 version、content_hash、lineage、audit，旧版本不可变。
5. **不破坏既有门禁**：现有 `growth-runtime-check`、Replay、deny-egress、Worker 恢复门禁必须继续通过。

## 2. 边界冻结

### 2.1 允许下沉为数据的方向

| 方向 | 当前位置 |
|---|---|
| 来源目录 | `market_research/research_source_directory.py` |
| 行业/地区覆盖 | 同上 + `providers/simulation.py` |
| 研究轮次、上限、provider lane | `growth_runtime/live_research_round_strategy.py`、`live_research_round_planning.py` |
| 产品-行业画像 | `portfolio/hypothesis_services.py` |
| 场景 fixture 选择 | `portfolio/scenario_fixture.py`、`journeys/slice3_scenario.py`、`slice4_program_scenario.py` |
| Agent 指令、prompt/model 版本 | 各 `*_agents.py` |

### 2.2 禁止下放的安全内核

| 内核 | 文件 |
|---|---|
| 公网 HTTPS / SSRF 拒绝 | `providers/http_safety.py` |
| PII 识别与删除 | `providers/pii_safety.py` |
| DNS pin / IP 校验 | `providers/network_egress.py` |
| SourceFetch admission 签发 | `providers/source_fetch_admission_issuer.py` |
| Provider registry 能力校验 | `providers/registry.py` |
| Webhook 验签与幂等 | `webhooks/services.py` |
| 预算/频率预留与发送线性化 | `journeys/delivery_services.py` |
| 外部副作用计数与 fail-closed | `market_research/services.py`、各 Workflow |

## 3. 目标架构

```
用户输入（API）
  └─> Mandate / Scope / Budget 授权边界（可版本化）

Agent 提案（Artifact）
  └─> SourceProposal / StrategyProposal / ScopeProposal / FixtureProposal
        └─> RiskReviewer + 确定性准入服务
              └─> 写入不可变 Admission / Policy 记录
                    └─> 动态 SourceRegistry / StrategyRegistry / ScenarioRegistry
                          └─> Provider factory 注册
                                └─> 安全内核校验（HTTPS/SSRF/PII/授权/预算）
                                      └─> 有界 SourceFetch / Journey / Delivery
```

## 4. 阶段计划

### Phase 0：基线冻结与 ADR

**目标**：固化「方向数据 vs 安全内核」边界，建立可回退基线。

**任务**：
1. 新增 ADR：`docs/growth/adr/xxxx-agent-maintained-direction-data.md`
2. 建立硬编码方向清单测试：
   - 快照 `RESEARCH_SOURCE_DIRECTORY_V1`
   - 快照 live research 上限常量
   - 快照 SINTERA 画像与场景常量
3. 跑一次全量门禁，记录当前基线：
   - `make growth-lint`
   - `make growth-migration-check`
   - `make growth-test`
   - `make growth-runtime-check`

**验收**：ADR 合入；基线测试可重复运行。

---

### Phase 1：来源目录数据库化

**目标**：把 `RESEARCH_SOURCE_DIRECTORY_V1` 从唯一真源改为「seed + 已准入提案」。

**改动**：
1. 在 `market_research/research_source_directory.py` 中：
   - 保留 `RESEARCH_SOURCE_DIRECTORY_V1` 作为 `bootstrap_seed`
   - 新增 `load_research_source_directory(*, organization_id)`
   - 返回值 = seed ∪ `ResearchSourceAdmission`
   - `select_research_sources()`、`lookup_research_source()`、`derive_source_types_for_selection()` 改为支持动态目录
2. 在 `market_research/selectors.py` 中：
   - 新增 `list_admitted_research_sources(organization_id)`
3. `record_research_source_admission()` 保持幂等，并增加 lineage/hash 校验。
4. 迁移：确认 `ResearchSourceAdmission` 字段满足动态目录，不足则补迁移。

**验收**：
- seed 来源仍可被选择
- DB 中已准入来源可被选择
- 未准入来源仍 fail-closed
- 旧测试通过

---

### Phase 2：Agent 来源提案闭环

**目标**：让 Agent 在覆盖不足时提出新来源，并自动进入准入流程。

**改动**：
1. 新增 WorkItem 类型：
   - `SOURCE_PROPOSAL`
   - `SOURCE_ADMISSION`
2. 在 `growth_runtime` 增加：
   - `source_proposal_activities.py`
   - `source_proposal_contracts.py`
   - `source_proposal_workflows.py`
3. 复用现有能力：
   - Agent 产出 `ResearchSourceProposalV1` Artifact
   - RiskReviewer 复核
   - 确定性 `admit_research_source_proposal()`
   - `record_research_source_admission()`
4. 增加管理命令：
   - `run_growth_source_proposal_worker`
   - `audit_research_source_admissions`

**验收**：
- Agent 提案 → 准入 → 持久化 → 可选来源全链路可重放
- 重复提案幂等
- AUTHORIZED_COMMERCIAL_API 提案被确定性拒绝
- 含 PII 或非法 URL 的提案被拒绝

---

### Phase 3：研究轮次与 provider lane 数据化

**目标**：去掉 `CNINFO_OFFICIAL_ZERO_COST_V1` 和硬编码上限。

**改动**：
1. 新增模型/文档：
   - `ResearchStrategyPolicy`
   - `ResearchLaneAuthorization`
2. 字段：
   - `provider_lane`
   - `provider_id`
   - `provider_version`
   - `max_rounds`
   - `max_search_calls`
   - `max_documents`
   - `max_pdf_fetches`
   - `max_model_requests`
   - `max_verification_terminals`
   - `cost_limit_micros`
3. `LiveResearchRoundStrategyInputV1` 与 `LiveResearchCyclePlanningRequestV2` 不再从 Python 常量取上限，而是从已冻结 authority/policy 文档取。
4. 纯策略服务增加 `admit_research_lane_proposal()`，校验：
   - lane 属于已准入 Provider
   - 上限不超 Mandate/Study 授权
   - 外部副作用预算为零或受控
5. 保留旧常量仅为测试基线，不用于生产路径。

**验收**：
- 不同组织可以拥有不同研究 lane 和上限
- 非法 lane 被拒绝
- Replay 仍通过

---

### Phase 4：Mandate 方向动态版本化

**目标**：允许 Agent 提案 Mandate 方向变更，但保留授权边界。

**改动**：
1. 新增 `ScopeProposalV1`：
   - `allowed_regions`
   - `blocked_regions`
   - `blocked_industries`
   - `allowed_account_types`
   - `allowed_channels`
   - `allowed_product_ids`
   - `excluded_product_ids`
2. 确定性服务 `apply_scope_proposal()`：
   - 校验预算、渠道、地区、产品范围
   - 生成新 `GrowthMandate` version
   - 旧版本不可变，保留 lineage
3. 用户 API 继续作为最高优先级输入；Agent 提案必须落在用户授权的 Mandate 框架内。

**验收**：
- Agent 可提案扩展地区/行业
- 越权提案被拒绝
- Mandate 版本历史完整可审计

---

### Phase 5：SINTERA 画像与场景选择数据化

**目标**：移除 `_SinteraProposalProfile` 和 Slice 场景常量的运行时作用。

**改动**：
1. 将 6 个 SINTERA 画像迁移到 seed 数据文件 / DB：
   - `portfolio/fixtures/research_profiles/*.json`
2. 将 Slice3/Slice4 场景保留为「验收 fixture」，不再作为运行时默认方向。
3. 新增 `ScenarioSelectionPolicy`：
   - Agent 按行业/地区选择 scenario
   - 确定性服务校验 scenario 冻结且可回放
4. `providers/simulation.py` 中的 `industry=电动工具`、`region=CN-JS` 改为从 fixture 读取。

**验收**：
- 新增地区/行业 scenario 不需要改 Python 代码
- 旧 Slice3/Slice4 验收仍通过

---

### Phase 6：Agent 指令与模型绑定外置

**目标**：把 Agent 的 instructions、model、prompt/toolset 版本从代码常量改为配置数据。

**改动**：
1. 新增 `AgentBindingProfile`：
   - `agent_name`
   - `roster_version`
   - `instructions_version`
   - `model_binding`
   - `prompt_version`
   - `toolset_version`
2. `teams/roster.py` 保留 roster 常量作为默认值，运行时优先读 binding profile。
3. Agent 构建时从 profile 加载；模型密钥仍从平台环境读取，不进入 Agent 可控数据。

**验收**：
- 不同执行模式可以绑定不同 agent profile
- 模型密钥不落库、不被 Agent 提案修改
- 现有 OFFLINE_REPLAY agent 行为不变

---

### Phase 7：验收、回滚与文档

**目标**：证明改造没有破坏安全与可回放性。

**任务**：
1. 新增端到端测试：
   - Agent 提案 → 准入 → 来源选择 → SourceFetch gate
   - 跨行业/地区动态覆盖
   - 安全内核拒绝 SSRF / PII / 未授权 lane
2. 运行完整门禁：
   - `make growth-lint`
   - `make growth-migration-check`
   - `make growth-test`
   - `make growth-runtime-check`
   - `make growth-runtime-replay`
   - `make growth-agent-worker-recovery-check`
3. 更新文档：
   - `docs/growth/PROJECT_SPEC.md`
   - `docs/growth/CURRENT_STATUS_AND_PLAN.md`
   - 本计划文档
4. 回滚策略：
   - 每个 Phase 独立开关
   - 默认使用 seed/旧常量，新数据路径通过 feature flag 逐步启用
   - 若 Replay 或 deny-egress 失败，立即回滚该 Phase

**验收**：全部门禁通过；动态来源/策略/画像可离线验证；回滚路径清晰。

## 5. 非目标

- 不开放任意 URL 直接抓取
- 不把 PII、SSRF、DNS pin、Webhook 验签、预算/频率预留下放给 Agent
- 不在本计划内实现多渠道、自动双向对话、复杂 CRM 或自学习评分
- 不改变 Catalog 只读边界和模式隔离

## 6. 风险与对策

| 风险 | 对策 |
|---|---|
| 动态来源引入不可信 Provider | 每个来源必须过 `admit_research_source_proposal` + registry capability 校验 |
| Agent 提案质量差或刷提案 | 限制提案速率、要求 RiskReviewer、记录 proposal lineage、去重 |
| 策略参数过宽 | Mandate/Study authority 上限不可被 Agent 提案突破 |
| 破坏 Temporal Replay | 所有策略文档冻结 hash，Workflow 内不读可变 DB |
| 迁移期间新旧目录不一致 | Phase 开关 + 双读测试 + seed 兜底 |
| 商业 API 凭据被 Agent 提案 | 明确禁止 `AUTHORIZED_COMMERCIAL_API` 由 Agent 提出 |

## 7. 建议执行顺序

1. Phase 0（基线冻结）
2. Phase 1（来源目录数据库化）
3. Phase 2（来源提案闭环）
4. Phase 3（研究 lane/上限数据化）
5. Phase 4（Mandate 方向版本化）
6. Phase 5（画像与场景数据化）
7. Phase 6（Agent 指令/模型绑定外置）
8. Phase 7（全量验收）

前 3 个 Phase 已经具备较好的代码基础，建议优先落地；Phase 4-6 涉及 Mandate 与 Workflow 契约，需要更谨慎地分小步合入。
