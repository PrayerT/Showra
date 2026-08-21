# Live Research：把豆包接入自动轮转（设计）

## 目标
让多 Agent 团队在 RESEARCH_ONLY 授权下，用豆包全网检索（范围更广）作为发现手段，
并让它像 CNINFO 官方披露一样参与多轮自动轮转（ITERATE → 下一轮），不需要人工逐轮授权。

## 现状与根因
- 自动轮转由 growth.runtime.materialize_pending_live_research_rounds（beat 每 2s）物化
  已记录的 ITERATE intent 驱动。
- finalizer 里 _doubao_whole_web_search_recorded() 命中时跳过 cycle finalization
  （live_research_team_django_port.py L5672/L5709/L5733），豆包 run 不记 decision、不记 intent。
- 更深一层：豆包分支（_prepare_search_stage L3382-3472）不冻结 cycle plan，也不投影
  net_new_issuer_key_refs；官方 CNINFO 分支（L3473+）才会 _freeze_initial_cycle_plan。
- 因此豆包 run 的 usage 里没有 live_research_cycle_plan_v2 / live_research_round_plan_v2 /
  live_research_initial_round_batch_v2，续跑种子也无法构造。

## 关键事实（已生产核实）
- 豆包 run 的 run_input 确实带 official_research_cycle_authority（非空）。
- 但豆包 run 的 query plan 里 REGULATORY_DISCLOSURE 变体数为 0，whole-web 变体数为 7：
  即 Agent 选的是纯豆包全网检索，query plan 里没有 CNINFO 官方披露变体。
- cycle 规划 DTO（LiveResearchCyclePlanningRequestV2）把 provider_id / provider_version /
  source_type / original_discovery_request 全部 Literal 成 CNINFO 官方披露，
  且 original_discovery_request 是「日期窗口披露请求」。豆包是全网检索、没有日期窗口，
  因此无法复用现有 _freeze_initial_cycle_plan 冻结 CNINFO cycle plan。

结论：不是删守卫能解决，必须做 schema 泛化（给 cycle DTO 增加豆包 whole-web 来源），
或新增一条独立、更简单的「豆包有界检索循环」续跑路径。

## 设计：豆包 = 发现搜索，CNINFO = 验证
不新增第二套 cycle，而是让「豆包搜索 + CNINFO 复取」作为 cycle 的发现阶段接入现有
cycle 账本，保持 reducer/scheduler 复用。

每轮：豆包全网检索（排除已见 issuer）→ CNINFO 官方复取验证 → 投影 net_new issuers
→ reduce_live_research_cycle_v2 决策 ITERATE/STOP → 自动 WAKE 下一轮。

豆包范围更广，天然产生更多候选，因此是更优的发现手段。

## 改动点（按序）
1. 豆包分支冻结 cycle plan + round plan（新 helper，用 run_input 的
   official_research_cycle_authority + 豆包 variant 的 product/application terms）。
2. 豆包 commit 投影 round snapshot / batch / terminals，产出 net_new_issuer_key_refs。
3. finalizer 移除对豆包的 cycle-finalization 跳过（保留豆包特有的 ledger 校验）。
4. 续跑种子用豆包检索结果（而非 official_search_results）构造下一轮输入。
5. reducer/scheduler 对豆包来源的 snapshot 做兼容（若有字段差异）。

## 测试策略（按“只需要能用”）
- 一个最小闭环：豆包 run 完成 → decision=ITERATE → intent 被 reconcile → WAKE 生成。
- 复用现有 scheduler/cycle 测试，不新增完整矩阵。
- 部署前只跑相关单测 + ruff，不跑全量慢速 Temporal 套件。

## 风险
- Temporal 确定性：活动代码变更不影响已录制历史的重放（活动结果已缓存），新 run 走新路径。
- 回放兼容：豆包旧 history 无 cycle plan，需保留“无 cycle plan 时跳过 finalization”的兼容分支。
