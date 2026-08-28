# Growth 获客漏斗：从线索池到可触达名单

更新时间：2026-08-22 CST（UTC+08:00）
状态：分析稿，结论待产品确认后进入实现

## 0. 结论

线索池（lead pool）和可触达名单（contactable list）不是两套东西，而是**同一根漏斗的上半段和下半段**。

当前系统的真实状态是：**工程上「能自动转」，业务上「交不出可交付名单」**。

- 上半段（线索池）没有形成漏斗，是一个「只转圈、不沉淀」的循环。
- 下半段（触达转化）结构是对的，但被上半段饿死——上游产出是 0。

一句话：**我们在给一个「不产出可交付结果」的循环做基建。**

---

## 1. 漏斗全景

一根完整漏斗，7 段，映射到系统里真实存在的实体。分界线就是之前定下的授权语义：

> 内部轮转不需要许可；对外触达需要许可。

| # | 漏斗阶段 | 对应实体 | 当前值 | 需要授权 |
|---|---|---|---|---|
| 1 | 全网线索 | doubao whole-web 候选（`legal_name_hint`） | 13（未验证、含噪声） | 否 |
| 2 | 规范候选 | `SearchCandidateObservation` | 2 | 否 |
| 3 | 证据快照 | `SourceEvidenceSnapshot` | 1 | 否 |
| 4 | 唯一主体（已验证） | `LegalEntityIdentity` | **0** | 否 |
| 5 | 可触达旅程 | `ProspectJourney` | 0 | **是** |
| 6 | 已触达 | journey `SENT` / `ENGAGED` | 0 | **是** |
| 7 | 回应 / 转人工 | engagement / handoff | 0 | **是** |

- **1 → 4 = 线索池**：目标「准」，内部轮转，不需要许可。
- **4 → 5 是唯一需要授权的一跳**：从「已验证主体」升级为「可触达旅程」。
- **5 → 7 = 可触达名单 + 转化**：目标「转化」，对外触达需要许可。

现有前端 `journeyFunnel` 只覆盖了 5 → 7（以 `ProspectJourney` 为起点）；
现有「研究进展」（`LiveResearchSummary`）覆盖 2 → 4 的**计数**，但两者没有连成一根漏斗。

---

## 2. 现状数据快照（2026-08-22 实测）

组织 `c9a45e22-2ab0-4e34-9e14-687a225c5132`，live 账本：

| 指标 | 值 |
|---|---|
| search_runs | 16（完成 8，运行中 7，失败 1） |
| search_attempts | 16（成功 9，可重试失败 5，ambiguous 1） |
| candidate_observations（规范候选） | **2** |
| source_evidence_snapshots（证据快照） | **1** |
| **legal_entity_identities（唯一主体）** | **0** |
| live_shadow_studies | 19 |

doubao whole-web 原始候选按名称去重后 **13 个**（全部 `UNVERIFIED`，`jurisdiction_hint` 全为 `CN-JS`）：

1. 上海汽车粉末冶金有限公司（跨 93 轮重复出现）
2. 北京博研智尚信息咨询有限公司（跨 125 轮）
3. 湖南机油泵股份有限公司（58 轮）
4. 湖南美湖智制股份有限公司（35 轮）
5. 住友电工运泰克(无锡)有限公司（23 轮）
6. 以东睦新材料集团股份有限公司（1 轮）
7. `0广州耐路克汽车零部件有限公司`（带噪声前缀「0」）
8. `0朝阳晟博粉末冶金制品有限公司`（带「0」）
9. `产品信息厦门瑞谱仪器有限公司`（带「产品信息」）
10. `其中泊头市特种泵阀制造有限公司`（带「其中」）
11. `净化器有限公司`（截断名）
12. `华市宇森迪自动化科技有限公司`（疑似「金华市」误切）
13. `硬质合金金华市宇森迪自动化科技有限公司`（带「硬质合金」前缀）

### 从这些数据能直接看出三个问题

1. **没有已验证主体**：`legal_entity_identities = 0`，漏斗第 4 层是空的，下游全部没有输入。
2. **名称脏，约一半不可用**：`0`、`产品信息`、`其中`、`净化器有限公司`、`硬质合金` 等前缀/截断不是工商主体名。
3. **辖区错误 + 去重失败**：13 个全标 `CN-JS`（江苏），但实际有上海、湖南、北京、广州、无锡、厦门、金华；且同一公司跨几十上百轮重复出现，机器在原地打转。

---

## 3. 流程是否合理（营销负责人视角）

### 上半段：不合理

- 线索不落账：doubao whole-web 按设计不写 canonical 账本，13 个线索只躺在 `TeamRun.usage` 里，永远进不了 `SearchCandidateObservation`。
- 验证不产出：`SourceVerifier → SourceEvidenceSnapshot → LegalEntityIdentity` 产出为 0，最后一步是断的。
- 去重口径错：`net_new` 是「当轮证据条数」，不是「真正新增的唯一企业数」，导致永远重复发现同一批公司。
- `round_number` 硬编码为 1，`max_rounds` 不生效，等于没有停止条件。

### 下半段：结构合理，但被饿死

- `ProspectJourney → 渠道就绪 → 专属页面 → 已触达 → 回应 → 转人工` 的转化结构是对的。
- 授权分界也放对了（4 → 5 需要授权）。
- 问题是第 4 层是 0，授权后也没东西可触达。

---

## 4. 三个断点

- **断点 A：1 → 2 断**（线索进不了漏斗）。whole-web 候选不写 `SearchCandidateObservation`，所以第 2 层只有 2，而不是 13+。
- **断点 B：2 → 3 → 4 断**（验证 0 产出）。这是最致命的一环——上半段最终交不出任何唯一主体。
- **断点 C：4 → 5 被合理拦截，但前提是 4 得有货**。现在是「想授权也没东西可授权」。

---

## 5. 修复方案（按优先级）

1. **打通断点 B：验证产出唯一主体。**
   查清 `SourceVerifier → SourceEvidenceSnapshot → LegalEntityIdentity` 为什么 0 产出。
   这是从「不可用」到「可用」的关键一步。

2. **打通断点 A：让线索落进漏斗第一层。**
   把 whole-web 候选写进 `SearchCandidateObservation`（标 `UNVERIFIED`），
   让第 1、2 层接上，线索池有账可查。

3. **修正去重与停止条件。**
   `net_new` 改成「新增唯一主体数」（按统一社会信用代码 / 官方域名 / 归一化名称归并），
   并让 `round_number` 随续跑递增、`max_rounds` 真正生效。

建议顺序：**先 1 + 2，把漏斗上半段（线索池 → 唯一主体）打通并让第 4 层有正数；第 3 个和下半段触达授权一起做。**

---

## 6. 已完成但不足以验收的工程部分

轮转链已经闭环（epoch-16 实测：16 个 TeamRun，15 完成、0 失败、1 运行中，连续 7 轮 `ITERATE`）。
本阶段为此修复的代码已部署：

- `ca75001` supervisor→team terminalization 跨 Temporal 沙箱边界用 `model_dump`
- `593b331` 续跑 admission/terminalization 比较剥离后到账的 `product_truth_receipt`
- `d1d153b` materializer 产出规范 `team-work-item:<uuid5>`
- `a2f8802` materializer 预建 TeamRun 补齐 scope 字段
- `13f1763` admission 时把 live receipt 冻结进持久化 `run_input`

但**工程闭环 ≠ 业务可用**。上面的断点 A/B 和去重口径不修，这根漏斗就没有产出价值。

---

## 7. 验收口径（给产品）

在标记「可用」之前，至少满足：

- `legal_entity_identities > 0`，且每个唯一主体有 `registration_identifier` 或 `official_domain` 之一。
- 候选落进 `SearchCandidateObservation`，线索池可审计、可去重。
- `net_new` 按唯一主体计算，`max_rounds` 生效，循环能自然停止。
- 名称不再带 `0` / `产品信息` / `其中` / 截断 等噪声。
- 授权后，第 4 层的主体能进入 `ProspectJourney`，第 5 → 7 层有正数流动。