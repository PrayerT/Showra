# 下游目标客户发现与验证 契约草案

状态：`DRAFT`（待评审，未接入代码）
日期：2026-08-17
口径：目标客户 = 真实主体 + 下游匹配 + 可触达渠道；不做企业信用登记；不要求公开招标
来源：官网归属 + B2B 黄页（世界工厂网 gongchang.com / 中国制造网 made-in-china.com）

> 本草案替代此前「CNInfo 官方披露窄桥」方向（只覆盖上市/挂牌公司）。关联决策见
> `CURRENT_STATUS_AND_PLAN.md` §0 2026-08-17 条目。

## 1. 目的与边界

把「Doubao 全网搜索命中的候选」推进到「可触达的下游目标客户」，不产生任何外部发送。核心是一条
只读、可追溯、确定性收口的链：

```text
AccountResearcher（Doubao 全网搜索，已接）
  → SearchCandidateObservation（UNVERIFIED，候选企业名 + 来源 hint）

SourceVerifier（独立复取两个来源，通用 SourceFetch 待解锁）
  ① 官网归属：候选企业名 → 官网 → 验证归属 → 复取产品线/联系页
  ② B2B 黄页：候选企业名/产品词 → 世界工厂网/中国制造网 → 行业分类 + 公开联系方式

下游匹配（模型判断 + receipt）
  读「官网产品线 + B2B 行业分类」→ 判定 下游/上游/同行/无关 → DownstreamMatchReceipt

确定性资格门
  真实主体 AND 下游匹配 AND 可触达渠道 → TargetAccountQualification
```

- 只发现与验证，零发送：全程 `provider_send=0 customer_side_effect=0`。
- 「可触达下游厂商」≠ 采购意向/成交概率，仅作为目标客户；发送仍需甲方 Campaign 活动级授权。
- 公开招标 / ACTIVE buyer signal 不在本链硬门槛内，仅作后续资源排序信号（AccountMatchScore）。

## 2. 数据契约（类型草案，落账域 = Growth market_research）

### 2.1 官网归属证据

```python
class WebsiteAttributionEvidence:
    candidate_key: str                 # 确定性 legal-name key
    official_domain: str               # 验证后的官网域名
    attribution_basis: str             # 归属依据：ICP备案主体 / 官网主体声明（确定性判定）
    product_lines: list[str]           # 官网产品线/主营（复取正文，事实）
    public_channels: list[PublicChannel]  # 官网公开联系渠道（电话/邮箱/地址，公开企业渠道）
    fetched_at: datetime
    source_hash: str                   # 复取正文 hash
    evidence_level: str = "WEBSITE_ATTRIBUTION"
```

### 2.2 B2B 黄页证据

```python
class B2bDirectoryEvidence:
    candidate_key: str
    platform: str                      # "gongchang" | "made-in-china"
    industry_tags: list[str]           # 行业分类（齿轮泵/液压件/汽车零部件…，事实）
    company_name: str                  # 平台企业名
    public_contact: list[PublicChannel]  # 平台公开联系方式（可能部分缺失，缺失=不可触达证据不足）
    profile_url: str                   # 只存 origin + 稳定 id，不存 query/token
    fetched_at: datetime
    source_hash: str
    evidence_level: str = "B2B_DIRECTORY"
```

### 2.3 下游匹配 receipt（模型判断，非事实）

```python
class DownstreamMatchReceipt:
    candidate_key: str
    input_refs: list[str]              # 引用的证据 ref（官网 product_lines + B2B industry_tags）
    verdict: Literal["DOWNSTREAM", "UPSTREAM", "PEER", "UNRELATED", "UNKNOWN"]
    rationale: str                     # 可解释依据（逐条引用来源）
    model: str                         # 获准模型名 + 版本
    prompt_version: str
    created_at: datetime
    # 模型判断是证据，不是事实；最终准入由确定性资格门叠加，模型不能反向把候选标为 VERIFIED
```

### 2.4 确定性资格门

```python
class TargetAccountQualification:
    candidate_key: str
    entity_verified: bool              # 真实主体：有官网归属 或 B2B 目录记录
    downstream_match: bool             # 下游匹配：receipt.verdict == DOWNSTREAM
    reachable: bool                    # 可触达：存在公开企业渠道（官网 or B2B 公开联系方式）
    decision: Literal["QUALIFIED", "UNQUALIFIED", "UNKNOWN"]
    reason_codes: list[str]
    # 三 AND 全 PASS 才 QUALIFIED；任一缺失为 UNKNOWN（继续换源/换企业），不降级放宽
```

```text
decision 规则（确定性服务端，模型不可覆盖）：
  entity_verified && downstream_match && reachable → QUALIFIED
  有证据但任一 FAIL（如判定为上游/同行，或无任何公开渠道）→ UNQUALIFIED
  证据不足/未复取 → UNKNOWN（在限额内继续搜索或换源）
```

## 3. 可信数据规则

- 官网产品线、B2B 行业分类、公开联系方式 = **事实**，带来源 URL（origin）、复取时间、hash。
- 下游匹配 verdict = **模型推断**，落 receipt（输入 ref + rationale + model + prompt_version），不反向成为事实。
- 资格门 decision = **确定性服务端规则**（三 AND），模型/AI 不能覆盖。
- 候选企业名在复取命中官方/平台主体前保持 `UNVERIFIED`；搜索摘要不得升级为企业事实。

## 4. 合规护栏（fail-closed）

- 只取公开企业渠道：官网公开联系页、B2B 平台公开企业/产品页。
- 不抓受限制个人信息（个人手机/邮箱/微信/QQ）；只保留企业公开渠道。
- 不绕过验证码、登录墙或自动化无正式接口的平台——已排除 1688（登录墙）、百度爱采购（滑块）、
  顺企网（滑块）、慧聪（IP 封禁）、黄页88（内容低质）。
- 通用 Network/SourceFetch 解锁后，egress 冻结于精确域名/IP/端口白名单 + 安全重定向，默认 deny。

## 5. 四项抉择（2026-08-17 已定）

| 项 | 决策 |
| --- | --- |
| 通用 SourceFetch（官网归属 + B2B 黄页复取） | 不整体绕过 HARD-BLOCK；走通用 canonical SourceFetch 门禁，逐项 Provider 接入 + egress 精确白名单 = 世界工厂网（gongchang.com 域）+ 中国制造网（made-in-china.com 域）+ 候选官网域名（逐域名校验），默认 deny（不再走 CNInfo 窄桥模式） |
| 平台接入方式 | 公开页复取（两家实测公开无验证码、普通 HTML/SSR），先跑通；生产再签官方接口/数据许可 |
| 下游匹配模型 | 获准 qwen-plus，结构化输出 verdict + rationale，带 prompt_version + receipt（复用现有 DashScope 配置） |
| 官网归属判定 | 官网正文含企业全称（确定性字符串匹配）+ 域名归一化，fail-closed，不接 ICP API |

## 6. 原型跑通结果（2026-08-17，真实只读，simulation=false）

用真实世界工厂网公开页 + 获准 qwen-plus 跑通「B2B 黄页复取 → 下游匹配 receipt → 确定性资格门」三段：

- 复取：世界工厂网搜「齿轮泵/液压泵/粉末冶金」，分别提取 35/35/38 家企业名（正则提取，有噪声待去噪）。
- 下游匹配：qwen-plus 对齿轮泵 Top10 全部判定 DOWNSTREAM，rationale 逐条可解释。
- 资格门：真实主体(B2B记录) ∧ 下游(DOWNSTREAM) ∧ 可触达(公开商铺) → 10/10 QUALIFIED。
- 目标客户示例：济南元懿液压设备有限公司、上海航欧机电设备有限公司、徐州博力乐液压技术有限公司、
  上海航欧机电设备有限公司等。

结论：口径成立，核心三段能真实跑通；剩余为生产接线（Growth 后端模型/迁移/Temporal + egress 白名单窄授权
+ 官网归属复取仍 HARD-BLOCK）+ 提取去噪（产品标题片段误当企业名、过滤同行粉末冶金厂）。

补充复测（2026-08-17 续，真实只读）：
- 双源都通：世界工厂网「齿轮泵」6 家（济南元懿液压/上海航欧机电/河南合信矿山…）+ 中国制造网「齿轮泵」6 家
  （厦门乾球自动化/东莞市铭泓自动化/昆山南部精机…）。
- 可触达证据真实存在：济南元懿液压商铺页含 实名认证/企业认证/工商信息（真实主体）+ 主营「液压维修,液压泵,
  液压马达,液压配件」+ 公司座机 0151-54196819 + 公司地址（公开企业渠道）。
- 资格门三 AND 全真实证据：主体 PASS + 下游 PASS（qwen DOWNSTREAM）+ 可触达 PASS → QUALIFIED。
- 合规发现：商铺页同时含个人手机/QQ（受限制个人信息），生产必须脱敏、只保留企业座机/地址/官网——与现有
  SourceEvidenceSnapshot 的 removed_contact_count/personal_data_present 字段对应。

## 7. 接入清单

> 已完成（2026-08-17）：确定性下游资格门纯逻辑模块
> `market_research/downstream_target_qualification.py`——`DownstreamVerdict`（下游/上游/同行/无关/未知）、
> `GateOutcome`、`TargetAccountDecision` + `derive_target_decision` 三 AND 门 +
> `parse_downstream_verdict` 关闭式校验 + `downstream_outcome_from_verdict`；15 项测试 + Ruff 通过。
> 该模块纯 Python/Pydantic，不导入 Django/Temporal/SDK，后续由 Django 模型/服务包装落账。
>
> 已完成（2026-08-17 续）：契约落账——`market_research.models.DownstreamMatchReceipt`
> （LiveShadowLedgerModel，LIVE-only，verdict + rationale + model/prompt_version + input_refs +
> receipt_hash，CheckConstraint 零副作用）+ 迁移 `0043` + 服务 `record_downstream_match`
> （关闭式 verdict 校验 + 组织 scope + 落账）；4 项服务测试 + 15 项纯逻辑测试 + Ruff + 迁移漂移 +
> Django system check 全绿。
>
> 已完成（2026-08-17 续）：下游匹配模型适配器——`growth_runtime/downstream_match.py`
> （`DownstreamMatchInputV1` + `DownstreamMatchDecisionV1`（verdict 五选一 Literal）+ Agent
> output_type 结构化输出 + 确定性回归模型 + `generate_downstream_match` 入口）；2 项测试 + Ruff 通过。
> 真实模型判定已在 §6 原型用 qwen-plus 验证（齿轮泵 Top10 全 DOWNSTREAM）。
>
> 已完成（2026-08-17 续）：编排 + 列表——`market_research/services.evaluate_downstream_target_account`
> （落 receipt → 推导三 AND 决策，entity/reachable 显式入参，证据未落账前 UNKNOWN fail-closed）+
> `market_research/selectors.list_downstream_targets`（只读目标候选短列表）；3 项编排测试；全链 24 项测试全绿。

1. 契约落账（部分完成）：已落 `DownstreamMatchReceipt` 模型 + 迁移 + 服务；剩余
   `WebsiteAttributionEvidence` / `B2bDirectoryEvidence` 证据模型（依赖官网+B2B 复取，HARD-BLOCK）。
2. SourceFetch 通用执行器：官网归属复取（精确域名白名单）+ B2B 黄页复取（世界工厂网/中国制造网）。
3. 下游匹配 Agent（已完成）：`growth_runtime/downstream_match.py` 结构化输出 + receipt 落账。
4. 资格门服务（已完成）：`evaluate_downstream_target_account` 编排 + `derive_target_decision` 三 AND。
5. 验收：历史 V1 Replay、跨版本负向、双消费、post-commit crash、租户隔离、零 Journey/零发送。
