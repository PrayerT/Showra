# ADR-0002：GrowthMandate 与 Portfolio Autopilot

- 状态：已接受；长期团队技术形态与 Demo Provider 边界已由 ADR-0003/0004 修订
- 日期：2026-08-05

> 本 ADR 保留 Portfolio Autopilot、GrowthMandate 和实验转正的业务决策。其“Celery + 角色 Prompt、
> 不建设长期 Agent”及“Demo 先接真实 Provider”的技术约束已被 ADR-0003/0004 和 PROJECT_SPEC
> v0.5 取代，不应单独用于指导实现。首个 Canary 的数量和并发只是活动配置，不是产品硬上限。

## 背景

单产品 Autopilot 仍要求用户先选择产品和市场，再由系统执行 Campaign。工业供应商通常不知道哪个产品—市场组合更值得投入，这会把最关键的增长策略工作重新交给用户。市场实验如果不能转为持续运营项目，也只能证明一次性执行能力。

## 决策

Showra Growth 的系统根改为 `GrowthMandate + Portfolio Autopilot`：

1. 用户一次授权产品范围、地区、行业、客户类型、渠道、预算、频率和风险边界。
2. Growth 读取 Catalog 全部获准推广产品的轻量索引，并按需加载完整 ProductSnapshot。
3. Portfolio Strategist 生成并排序完整 `ProductMarketHypothesis`。
4. 确定性 Orchestrator 在 Mandate 内运行有界 `MarketExperiment`；首个 Canary 默认并发为 1，但系统
   保留可配置并发能力。
5. 实验产生 `GraduationDecision`；有效实验转为 `RAMPING` GrowthProgram。
6. GrowthProgram 在原 Mandate 配额内持续创建有限 `AutopilotCampaign` 执行批次。
7. `ProspectJourney` 记录单个企业从发现、页面、发送、行为、跟进到接管的完整过程。

核心关系：

```text
PortfolioSnapshot
→ GrowthMandate
→ ProductMarketHypothesis
→ MarketExperiment
→ GraduationDecision
→ GrowthProgram
→ AutopilotCampaign
→ ProspectJourney
```

`AutopilotCampaign` 是执行记录，不是产品根对象。

## 自主性边界

AI 可以扫描产品、生成市场假设、推荐实验、解释选择和提出转正建议。AI 不能：

- 修改 Catalog 事实；
- 突破 GrowthMandate；
- 直接发送；
- 自动增加总预算；
- 进入新国家或新高风险行业；
- 仅根据页面访问率扩大资源；
- 承诺价格、认证、交期或最终技术适配。

权限、状态机、产品准备度最终状态、硬门槛、评分、预算、频率、实验并发、抑制、发送许可、转正上限和审计由确定性代码执行。

## 实验转正

`MarketExperiment` 不是终点。评估结果为：

```text
PROMOTE | ITERATE | STOP | INCONCLUSIVE | REVIEW
```

页面访问或邮件打开不能单独触发 `PROMOTE`。自动转正只进入有限 `RAMPING`，不能扩大 Mandate 的国家、渠道、总预算或频率。任何外扩必须创建新 Mandate 版本并由人授权。

## 技术形态

Demo 使用确定性 Orchestrator、多个专业角色 Prompt、Celery 和结构化 Schema，不建设 Agent 自由开会、动态 Agent、长期常驻 Agent、自由文本共享记忆或每客户常驻 Agent。

## 结果

优点：系统承担产品组合选择工作，用真实实验验证产品—市场组合，并能把有效实验转为持续增长项目。

代价：需要 Catalog 组合读取、事件投影、实验评估、转正、项目重验证和更严格预算控制。

约束：首个 Canary 默认同时运行一个实验、启用一个真实搜索源、一个企业邮件渠道和一个页面模板；
这些是 Campaign 配置，不是产品架构上限。系统不自动增加总预算，不以名单数量或页面访问率证明成功。
