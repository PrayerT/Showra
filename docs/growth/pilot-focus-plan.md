# Showra Growth 首个甲方有限 Pilot：快速交付分段方案

状态：`ACCEPTED`（2026-08-19 产品方向已确认，正在同步续接台账与工程规格）
日期：2026-08-19
范围：Showra Growth 首个甲方有限 Pilot 与前置甲方可见检查点

本文不替代 `CURRENT_STATUS_AND_PLAN.md` 与 `PROJECT_SPEC.md`。它要解决一个更直接的问题：

> 现阶段的产品按完整生产系统设计，对第一次甲方可见交付太重，已经影响交付速度。

本文提出的是产品范围调整。公开企业信息研究按准入范围直接运行，不再被一个全局开关整体关闭；任何
第三方触达仍必须满足 Campaign 活动级授权、渠道合法依据、确定性发送门和停止机制。

---

## 0. 决策摘要

首个交付不再同时证明「持续经营、多轮研究、多 Provider、自动转正、长期 GrowthProgram」全部成立。
这些目标没有错，但不应绑在第一次给甲方看的结果上。

从现在起，把交付拆成两步：

1. **甲方可见交付检查点 A**：先完成通用公开网页采集内核，再用同一条代码路径跑至少两个不同
   产品—市场垂类，完成
   「AI 选方向 → 自主找企业与来源 → 独立复取 → 确定性筛选 → 生成专属产品图册」。全程
   `LIVE`、`simulation=false`，但不联系第三方，`provider_send=0`、`customer_side_effect=0`。
2. **有限真实 Pilot B**：P2 canonical 证据/资格门、渠道许可、发信身份和甲方 Campaign 授权就绪后，
   系统从验证通过的企业中
   自动选择 1～3 家，运行一次低频真实 Canary，取得 Provider receipt，并正确处理回执、回复、退订
   和投诉。

这里不重新定义 `AGENTS.md` 中的 Demo：**A 是 Pilot 之前的甲方可见交付检查点，不算 Demo/Pilot
完成；只有 B 通过后，才称甲方有限 Pilot 已验收。** 两者必须在页面、数据和文档中分开标识，不能把
A 宣传成「已经找到真实买家」或「真实获客已完成」。

### 为什么会做重

- 把「DRY_RUN 与 LIVE 复用同一路径」进一步变成了「第一次可见交付也要验收完整生产系统」，导致
  Demo 复杂度接近生产复杂度。
- 需求从研究预览转向产品图册时，通用爬取这个核心能力与 auto-expand、长期 Program 等外围通用化混在
  一起，没有先把「跨垂类找来源并复取」单独交付。
- 研究判断、产品图册和外发触达三个不同交付物被绑进同一条完成定义。
- 必须前置的安全门，与可以后置的规模、多 Provider 和长期经营能力，被放进了同一批工程前置条件。

---

## 1. A 阶段验证的是通用爬取，不是一个黄页脚本

A 阶段只回答这一个问题：

> Showra 能否根据不同产品—市场假设，自主寻找适合该行业的公开企业来源，用同一套 canonical
> Search/SourceFetch 账本和安全边界复取证据，并生成可核验的目标企业与专属产品图册？

首个验收至少选择两个差异明显的产品—市场垂类，例如「泵转子 → 液压/泵阀 OEM」和
「齿轮/轴套 → 电动工具或工业设备 OEM」。垂类来自 Agent 对真实 Catalog 的选择，不写死在业务服务；
行业差异通过 Mandate、ProductMarketHypothesis、查询计划、来源准入和结构化判断表达。

站点差异可以存在于 Provider adapter 或版本化解析策略中，但核心业务服务不得出现针对某个行业、
甲方或网站的特殊分支。新增垂类应主要增加配置、来源准入或解析模板，不重写 Search → SourceFetch →
Evidence → Qualification 主链。

A 阶段不证明：

- AI 能持续数月经营；
- 所有行业、地区和公开网站都已覆盖；
- 候选企业存在采购意向；
- 图册访问等于有效互动；
- 已产生真实买家、询价或成交；
- GrowthProgram 已具备自动放量条件。

---

## 2. 甲方实际看到什么

甲方不看九个 Agent、Temporal、receipt hash、binding epoch 或二十多个领域对象。甲方只走一条路径：

```text
登录
→ 查看本次经营范围并点击「开始本次获客」
→ 查看 AI 从全部可推广产品中选出的产品族和理由
→ 查看自主发现的下游企业及其核验状态
→ 打开为目标企业生成的专属产品图册
→ 决定是否进入真实 Campaign 授权
```

结果页只回答五个问题：

1. 这次选了哪些产品，为什么？
2. 找到了哪些企业？
3. 哪些已经核验，哪些仍是未知？
4. 为什么认为它适合，是否已有可用企业渠道？
5. 下一步能不能授权真实触达；不能时缺什么？

甲方不选择、审批或理解底层 Provider/网站。来源 URL、抓取时间、receipt 和 hash 继续保存在可展开的
审计详情中，但不占据结果页主路径。研究预览、内部 Risk Artifact 和运行诊断只在受限运维入口查看。

---

## 3. 两阶段交付

### A. 甲方可见交付检查点（先交付，不算 Demo/Pilot 完成）

范围冻结为：

```text
1 个甲方组织
+ AI 从真实 Catalog 全部可推广产品中选择至少 2 个产品—市场垂类
+ 1 个地区
+ 通用 canonical Search + SourceFetch 生产链
+ 至少 2 类已准入来源 adapter（B2B 企业目录 + 企业官网/其他公开企业来源）
+ 每个垂类 1 次有界 TeamRun
+ 每个垂类 3～5 个自主发现候选
+ 每个垂类 1～3 个独立复取对象
+ 每个垂类至少 1 份专属产品图册
+ 0 次第三方触达
```

这里的数量是本次运行配置，不是产品或数据库硬上限。系统仍须从 Catalog 组合中自主选品，不允许用户
手选企业、提供 URL、搜索结果或证据正文。

公开企业信息读取默认可用，不再等待完整 Network Worker、一次性 capability、加密 transfer store 和
三 Worker 分派全部完成。每次读取只需要满足一组可直接落地的运行规则：

1. 来源是无需登录、无需验证码、无需绕过访问控制的公开企业页面；
2. Provider 或来源策略已进入当前组织的可执行目录，且用途为公开企业研究；
3. 只允许 HTTPS 公网地址，阻断本机、内网、异常端口、跨域重定向和超限响应；
4. 请求受 Mandate、Study、预算、超时、响应大小和批次上限约束；
5. 结果记录来源 URL、取得时间、内容 hash 和 receipt，并在保存前剥离受限制个人数据；
6. 读取能力声明 `public_web_read_only=true`、`customer_side_effects=false`；
7. 单个来源不满足规则时只拒绝该次读取，并让 Agent 换用其他已准入来源，不关闭整条通用采集链。

完成标准：

- 产品选择引用真实、当前的 ProductSnapshot 和批准 Claim；
- `AccountResearcher` 自主生成查询，候选落账后仍为 `UNVERIFIED`；
- `SourceVerifier` 通过 canonical SourceFetch 独立重新取得来源，不复述发现摘要自证；
- 确定性服务按「真实主体 + 下游匹配 + 可触达公开渠道」给出结果；
- 无法验证的企业诚实显示 `UNKNOWN/REVIEW/EXCLUDED`，不为演示强行 PASS；
- 至少生成一份只使用批准产品事实、可访问、可停用、可过期的专属产品图册；若目标企业尚未通过
  资格门，该图册只能作为明确标记的受控内部结果，不能创建可发送 Journey；
- Web 只显示本次 LIVE lineage，不混入 DRY_RUN/SANDBOX；
- `provider_send=0`、`customer_side_effect=0`。

A 的完成定义包括让 production Network/canonical SourceFetch 按上述规则直接运行，并用至少两个
垂类的真实 lineage 证明它不是单站点、单行业脚本。世界工厂网、中国制造网和候选官网只是首批
adapter/来源样本；它们不定义产品上限，也不能在核心业务服务里成为硬编码分支。

如果本轮没有企业通过确定性资格门，A 阶段的正确结果是「本轮未找到可用目标，并展示原因」，不是换成
假企业或人工把候选改成 VERIFIED。团队可以在既定预算内调整查询再跑一次，但不为通过演示放宽 Gate。

### B. 有限真实 Pilot（渠道就绪后交付）

只在 A 已通过，且 P2 canonical 证据/资格门、真实渠道、合法依据、发信身份、Webhook 和甲方
Campaign 授权全部就绪后启动：

```text
1 个甲方组织
+ 1 个已验证产品市场
+ 1 个真实 Channel Provider
+ 1 次 Campaign 活动级授权
+ 系统自动选择首批 1～3 家
+ 每家最多 1 次首次触达
+ 第一批 max_followups=0
```

首批先不做自动跟进。`max_followups=0` 是本次 Campaign 配置，不是产品永久能力。这样仍能验证最危险、
最重要的环节：授权、发送临界事务、Provider receipt、Webhook、回复停止、退订/投诉抑制和 Handoff。

完成标准：

- 甲方在产品内完成具体 Campaign 授权，开发请求不能代替；
- 发送候选由系统从 verifier-PASS 集合自动选择，甲方不逐家勾选；
- 渠道存在可复取的合法依据；公开邮箱或电话号码本身不等于允许营销触达；
- 至少一次真实提交取得 Provider receipt，未知提交结果不盲目重发；
- 至少接收并正确处理一个真实 Provider 状态或 Webhook 事件；
- 回复、询价、索样立即停止自动动作并创建 Handoff；
- 拒绝、退订、投诉立即停止并进入抑制；
- 未授权发送、重复发送、退订后发送、无证据 Claim 和受限制个人数据均为 0。

没有收到合格回复时，Pilot 商业结果为 `INCONCLUSIVE`，不等于工程交付失败。只有符合
`PROJECT_SPEC.md` §15.1 的 `QualifiedBusinessOutcome` 才计入商业北极星。

---

## 4. 真正减掉什么

### 4.1 A 阶段前不再做

以下工作全部后置，不再占用 A 阶段关键路径：

- `auto_expand_policy` 的甲方 UI 和自动扩市场演示；
- 无界的全网漫游、任意 URL 抓取和未经准入的站点自动接入；
- 完整多 Provider 自动 fallback、质量路由和成本优化；首版仍须保留可注册多个 Provider 的稳定契约；
- 三个定时研究轮次和 30 候选盲审金标；
- 第三个及更多垂类的大规模覆盖、多地区和多语言模板；
- 多租户规模放大、公平队列和新的容量证明；
- 自动转正、LIVE GrowthProgram RAMPING 和持续第二批次；
- 自学习评分、采购概率和自动预算扩张；
- 新 Agent 角色、新领域对象、新协议版本和新的通用安全抽象；
- 为展示完整平台而新增页面、看板或配置项。

三轮研究和 30 候选盲审只有在团队准备宣称「能够持续、稳定发现目标企业」时才恢复。A 阶段只声明
「本次真实运行得到了这些结果」。

### 4.2 已经建好的重能力怎么处理

不推倒、不重写，也不要求 A 阶段全量运行：

| 已有能力 | A 阶段处理 |
| --- | --- |
| 九角色 roster | 保留兼容；本轮不需要的 WorkItem 直接 `SKIPPED`，不为凑齐九角色调用模型 |
| Supervisor / Continue-As-New | 保留；A 只运行一次有界 TeamRun，不验收长期循环 |
| Mandate / Experiment / Campaign / Journey 链 | 复用现有对象，不新增「Demo 专用」平行业务表或快捷状态机 |
| DRY_RUN / SANDBOX / LIVE 隔离 | 保留，A 继续使用独立 LIVE lineage |
| RLS、receipt、幂等、审计 | 保留，不再扩展与 A/B 无关的新证明矩阵 |
| 动态来源目录与 Agent 来源提案 | 保留并进入 A；Agent 只提案，确定性 admission 决定能否进入可执行目录 |
| Graduation / GrowthProgram | 保留已有实现，但不作为 A 或首批 B 的交付门；样本不足时保持 `INCONCLUSIVE` |

必须保留 `AccountResearcher` 与 `SourceVerifier` 的职责分离。其他角色可以因为本轮没有对应工作而
`SKIPPED`，但不能让发现 Agent 自己核验，也不能让模型直接授予资格或发送许可。

### 4.3 不能减掉的部分

以下能力直接决定结果能否相信，不能为了赶交付省略：

- 产品事实只来自 Catalog ProductSnapshot 和批准 Claim；
- 候选发现与独立来源复取分开；通用 canonical SourceFetch 按公开企业只读规则直接运行；
- 主体、下游关系、渠道资格和发送许可由确定性服务计算；
- 受限制个人数据不采集，验证码、登录墙和访问控制不绕过；
- LIVE、DRY_RUN、SANDBOX 不混账；
- 页面可停用、可过期，未知项不改写成事实；
- 真实外发必须有 Campaign 授权、合法渠道依据、发送 CAS、Provider receipt；
- 回复、拒绝、退订和投诉必须先停止后续动作。

---

## 5. 立即执行顺序

只保留一条在制关键路径，顺序如下：

1. **冻结最小通用采集 Contract**：A 阶段只固定 Search result、SourceFetch request/document、来源
   URL、抓取时间、content hash、receipt、SourceEvidenceSnapshot 和错误分类；行业语义不得进入
   transport Contract。opaque locator、加密 transfer envelope 与完整三 Worker 分派进入生产加固
   backlog，不作为甲方检查点前置。
2. **开放公开企业读取**：删除全局 Network 关闭开关，按 §3.A 的七条运行规则准入 Provider 和来源；
   `max_source_fetches` 由每次 Mandate/Study 的有界预算决定，不再固定为 0。
3. **接入首批通用 adapter**：把 B2B 企业目录与企业官网/其他公开企业来源接入 Provider registry；
   Agent 可以提出来源和选择来源，但只有确定性 admission 通过后才能执行。
4. **跑两个垂类**：由 Agent 从真实 Catalog 选择两个产品—市场方向，用相同的
   Search → SourceFetch → Evidence → Qualification → 图册主链完成真实、零外发运行。为第二个垂类
   新增业务分支即验收失败；只能增加配置、准入记录或 adapter/解析策略。
5. **完成甲方主路径**：运行详情只显示选品、企业、核验状态、来源、图册和下一步阻断，不继续扩 Web
   信息架构。
6. **部署并验收 A**：记录两个垂类的 LIVE lineage、来源、receipt、页面和零外发证据。A 通过后即可
   交给甲方看。
7. **并行解决 B 的外部依赖**：确定一个可合规使用的 Channel Provider、发信身份、同意/主动采购依据、
   Webhook、退订入口和甲方 Campaign 授权时间。
8. **运行 B 的 1～3 家 Canary**：只补 A 到真实发送和事件所需的最短链路，不开启自动扩量或自动跟进。

任何新任务进入关键路径前必须回答：

> 不做这件事，A 阶段是否无法让甲方看到真实、可核验的「选产品—找企业—出图册」结果，或 B 阶段是否
> 会产生未授权、不可追溯或无法停止的真实触达？

如果答案是否定的，任务后置。

---

## 6. 成功标准与指标

### A 阶段交付成功

- 甲方无需终端命令即可完成主路径；
- 至少两个产品—市场垂类使用同一套主链完成真实产品选择、来源发现、canonical 独立复取、确定性结果
  和专属图册；
- 第二个垂类没有新增行业/甲方专用业务分支，来源差异只落在配置、admission 或 Provider adapter；
- production Network/SourceFetch 按公开企业只读规则运行，`max_source_fetches` 来自本次
  Mandate/Study 的有界额度；
- 结果中事实、推断和未知清楚分开；
- 没有第三方触达，没有模拟数据混入。

### B 阶段工程交付成功

- 一次活动级授权覆盖首批 1～3 家自动选择对象；
- 至少一次真实发送提交和一个真实 Provider 状态/事件可追溯；
- 全部零容忍安全指标为 0；
- 有合格互动则记录 `QualifiedBusinessOutcome`，没有则记 `INCONCLUSIVE`。

三层结论不能混用：A/B 链路和安全门通过，只代表工程交付成功；出现至少一个
`QualifiedBusinessOutcome` 才形成产品信号；达到预先冻结的样本量、观察窗口和成本目标，才构成商业
验证。**B 阶段工程交付成功不等于商业成功**，没有合格互动时保持 `INCONCLUSIVE`。

商业北极星继续使用 `PROJECT_SPEC.md` §15.1 的「每人工小时产生的有效客户互动数」。首批 Pilot 不另造
指标，也不要求一次小样本触达必须产生回复。

---

## 7. 外部依赖与停止条件

| 依赖 | A 阶段 | B 阶段 |
| --- | --- | --- |
| 甲方对公开页只读研究的授权 | 已成立，仍按精确范围执行 | 同 A |
| 平台 ToS / 官方商业许可 | 使用前必须形成当前 Provider 准入结论；未确认则换源或阻断 | 必须满足目标渠道用途 |
| Search Provider | Provider-agnostic Contract；至少接入 B2B 目录，并允许 Agent 从已准入目录按垂类选源 | 沿用获准发现路径 |
| production Network / SourceFetch | 默认按公开企业只读规则运行；只为已准入 Provider/source policy 和有界 Mandate/Study scope 开放 | 沿用 A 的 canonical receipt/evidence，但发送前重新验证当前性和资格 |
| 来源覆盖 | 至少两类 adapter、两个产品—市场垂类；不承诺无界全网覆盖 | 按 Campaign 目标使用已准入来源 |
| Channel Provider / 发信身份 | 不需要 | 必须就绪 |
| Campaign 活动级授权 | 不需要，因为 A 零外发 | 必须由甲方在产品内完成 |
| Webhook / 退订 / 抑制 | 不进入 A 关键路径 | 真实发送前必须就绪 |

出现以下任一情况立即停止对应运行：来源许可变化、验证码/登录墙、个人数据风险、产品事实或 Claim
失效、核验关键项为 UNKNOWN、渠道合法依据不足、甲方未授权、发送结果未知且无法查询、退订或投诉。

---

## 8. 与现有文档的关系

本文是一次明确的产品优先级变更，不能只把措辞改成「轻量」却继续按完整平台范围交付。

采纳后必须同步：

1. `CURRENT_STATUS_AND_PLAN.md`：把「开放通用 production Network/canonical SourceFetch，
   并用两个垂类验收」设为当前唯一工程主线；保留 Agent 来源提案/维护与动态来源目录，暂停
   auto-expand UI、完整多 Provider fallback 和持续 GrowthProgram 扩展。
2. `demo-delivery-plan.md`：新增「甲方可见交付检查点」与「有限真实 Pilot」两层完成定义；A 不替代
   P4/P5，也不宣称 Pilot 完成。
3. `PROJECT_SPEC.md`：明确通用公开网页采集是 A 的核心交付；A 不以三轮/30 候选、九角色全调用、
   自动转正或 RAMPING 为前置，但必须以两个垂类证明主链没有行业硬编码。
4. `AGENTS.md`：现有“Demo 是甲方可真实使用的有限 Pilot”定义保持不变；如需补充，只注明 A 是
   Pilot 前置的真实数据、零外发检查点，不属于 Demo/Pilot 完成结论。只有 B 完成后才称甲方有限
   Pilot 已验收。

本文已经确认并开始同步。同步只改变公开企业信息读取；外发授权、发送事务门和停止机制不变。
