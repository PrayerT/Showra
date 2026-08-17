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

## 5. 待定项与 HARD-BLOCK

| 项 | 状态 |
| --- | --- |
| 通用 Network/canonical SourceFetch（官网归属复取） | Slice 7B HARD-BLOCK，待授权 |
| 世界工厂网 / 中国制造网 官方开放接口或数据许可 | 待确认（决定页面复取 vs API） |
| 下游匹配模型选型（获准模型 + 结构化输出 + prompt 版本） | 待定，复用现有 deepseek/qwen 获准配置 |
| 官网归属的确定性判定方法（ICP 备案 vs 官网主体声明） | 待定，需一次获准窄桥真实运行 |

## 6. 接入清单（初步，非本轮）

1. 契约落账：`market_research` 新增 `WebsiteAttributionEvidence` / `B2bDirectoryEvidence` /
   `DownstreamMatchReceipt` / `TargetAccountQualification` 模型 + 迁移 + trigger 校验。
2. SourceFetch 通用执行器：官网归属复取（精确域名白名单）+ B2B 黄页复取（世界工厂网/中国制造网）。
3. 下游匹配 Agent：获准模型 + 结构化输出 `verdict + rationale`，落 receipt。
4. 资格门服务：三 AND 确定性判定 + reason_codes，落账可回放。
5. 验收：历史 V1 Replay、跨版本负向、双消费、post-commit crash、租户隔离、零 Journey/零发送。
