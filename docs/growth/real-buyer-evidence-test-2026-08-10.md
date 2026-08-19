# SINTERA 真实买家证据测试

测试日期：2026-08-10（CST）；自动多轮续验：2026-08-11（CST）
产品快照：`PM-GEROTOR-001 / 粉末冶金内外转子组件`
执行边界：仅公开企业信息只读搜索与独立复取；未发送邮件、消息、表单或产生任何客户侧外部副作用。

> **现行边界说明（2026-08-19）：** 本报告冻结 2026-08-10 当日的运行证据，文中
> `SEARCH_ONLY`、`supports_fetch=false`、通用路径未开放等表述只描述当时部署，不是当前产品政策。
> 现行规则允许通用公开企业网页在 Mandate/Study、Provider/来源政策、预算和只读网络策略内受控读取；
> 完整三 Worker、transfer store 与 opaque locator 属于生产加固，不再是公开读取前置。Canary、发送和
> 第三方写操作仍需独立授权。

## 1. 结论

本轮已找到并复核至少一条真实买家证据，证据对象为 **湖南美湖智造股份有限公司**（原湖南机油泵
股份有限公司，证券代码 `603319`）：

- `BUYER_EXISTENCE=VERIFIED`
- `CURRENT_CATEGORY_PROCUREMENT=VERIFIED`
- `PRODUCT_CATEGORY_FIT=SUPPORTED_WITH_PRIMARY_SOURCES`
- `ACTIVE_BUYER_SIGNAL=UNKNOWN`
- `NEW_SUPPLIER_OPENNESS=UNKNOWN`
- `PUBLIC_CORPORATE_CHANNEL=VERIFIED`
- `PROCUREMENT_CHANNEL=UNKNOWN`
- `CONTACT_PRIORITY=TIER_B / HUMAN_REVIEW`
- `MANDATE_SCOPE=OUT_OF_SCOPE`（当前 LIVE Mandate 只允许 `CN-JS`，该主体位于湖南）
- `CANONICAL_GROWTH_ADMISSION=NOT_CREATED`

因此，本轮通过的是“存在真实企业、真实生产场景和当前品类采购事实”；没有通过“正在开放采购、愿意
换供、具体规格匹配或可立即触达”。这几类状态不得互相替代。

本节的 `VERIFIED` 是人工对多份官方披露、官网和监管来源做交叉复核后的研究结论。后续正式 TeamRun
只消费其中一份半年报并保持 issuer identity=`UNVERIFIED`、region=`UNKNOWN`；它只产生
`DIRECT_ACCOUNT_ROLE/MAKE_OR_BUY=SUPPORTED` 的 SourceVerifier proposal，不能把本节的人工结论
自动搬成系统资格事实。

后续 §5.4 已在不改写该 TeamRun 历史账本的前提下，以其 accepted AccountResearcher
Artifact 为唯一 query 来源执行一次真实单轮 batch。该 batch 扩展了“一次可研究多个
发行人”的只读能力，但所有主体/地域状态仍未验证，也没有创建 qualification 或 Journey。
§5.5 进一步记录 2026-08-11 的正式自动三轮验收；它取代“只有单轮”的当前态，
但不改变主体、地域、资格和发送仍未准入的边界。

## 2. 主证据链

| 要证明的命题 | 结果 | 独立来源与定位 | 证据解释 |
| --- | --- | --- | --- |
| 主体与直接 OEM 身份 | `VERIFIED` | [2025 年半年度报告](https://static.cninfo.com.cn/finalpage/2025-08-29/1224602867.PDF)，第 9 页 | 发行人正式披露其大批量生产转子式、外啮合齿轮式、双作用叶片式及月牙形摆线齿轮式变速箱油泵。 |
| 当前品类采购 | `VERIFIED` | 同一半年度报告，第 21 页 | 发行人把内外转子列入公司采购的主要原材料，构成当前报告期内的直接采购事实。 |
| 年度交叉验证 | `VERIFIED` | [2025 年年度报告官方地址](https://static.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-04-21/603319_20260421_SIGP.pdf)，第 11、33 页；[可复取全文镜像](https://stockmc.xueqiu.com/202604/603319_20260421_SIGP.pdf) | 2025 年年度披露再次同时确认油泵量产与内外转子采购，避免只依赖半年度单一披露。 |
| 粉末冶金供应关系与垂直整合风险 | `VERIFIED / RISK` | [2024 年收购公告](https://static.cninfo.com.cn/finalpage/2024-07-03/1220520955.PDF)，第 3、6 页 | 公告披露苏州莱特具备 8AT 变速箱油泵高精度内外转子产品，并是美湖泵类滑块、转子的核心供应商之一；美湖随后将其收购。因此品类需求真实，但外部新供应商切入空间不能据此推定。 |

复取文件完整性：

- 2025 年半年度报告：官方巨潮直链，181 页，SHA-256
  `ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b`。
- 2025 年年度报告：以上交所地址为 canonical source，经公开镜像复取，222 页，SHA-256
  `3d6a0d84aaaa12f2337d2f788acb604a974507d924a3cc28366bca0c2cabb6aa`。
- 2024 年收购公告：官方巨潮直链，6 页，SHA-256
  `500f18328779c944a473a6c8506aa7569009df19858160a75711f6c94849672d`。

相关页已同时进行文本抽取和页面渲染核对；没有仅凭搜索摘要升级事实。

## 3. 事实、推断与未知

### 已验证事实

1. 美湖在报告期内生产多类油泵，并把内外转子列为主要采购原材料。
2. 苏州莱特具备粉末冶金相关能力及油泵内外转子产品，并曾是美湖泵类滑块、转子的核心供应商之一。
3. 美湖在 2024 年完成对苏州莱特的体系内整合；2025 年公开披露继续存在内外转子采购项。

### 支持性推断

1. 美湖是真实的内外转子使用方和品类买家，与 `PM-GEROTOR-001` 的应用方向高度相关。
2. 由于供应链垂直整合，作为新增外部供应商切入的优先级应低于“买家存在性”本身所暗示的优先级。

### 仍未知

1. 当前是否开放外部供应商准入、询价或换供。
2. 在采内外转子的材料、齿形、尺寸、公差、寿命、介质、月用量和目标价格是否与 SINTERA 完全匹配。
3. 集团内供与外采的当前比例，以及是否存在第二来源策略。
4. 截至测试日，没有找到仍开放且明确采购粉末冶金内外转子组件的公开 RFQ。

## 4. 当前 Mandate 内的江苏结果

江苏公开来源可以证明存在高匹配直接 OEM，也可以证明江苏供应商向多家液压 OEM 稳定供货，但当前
没有找到足以把某一家江苏 OEM 与“外采该粉末冶金内外转子”精确绑定的公开原始材料。因此江苏候选
只能保持 `VERIFIED_OEM / MAKE_OR_BUY_UNKNOWN / REVIEW`，不得展示为已核验买家。

## 5. 系统落账测试

按 2026-08-10 当时实现，通用 canonical market-research 路径仍不能把上述公开证据直接写成合格账户。以下是正式 TeamRun
official bridge 接通前冻结的阻断，也解释了为什么 §5.3 的验收只接受 evidence proposal、不接受
qualification：

- 现有真实 Search receipt 验签通过，但两个持久化候选均为同行供应商；
- `SourceFetchAttempt`、`SourceEvidenceSnapshot`、`LegalEntityIdentity`、`BuyerSignalObservation` 和
  `ShadowQualificationDecision` 当前均为 `0`；
- 当前真实 Search binding 为 `supports_fetch=false`，admission 为 `SEARCH_ONLY`；
- 当前生产 Search sink 仍把 locator 降为公开根域与不可逆 HMAC，新增的一次性加密 locator 基础尚未接线；
- SearchRun 在搜索提交后立即 finalize，而 SourceFetch reserve 要求 run 仍为 `RUNNING`；
- 当前生产可达的唯一 SourceFetch adapter 仍只支持特定国家电投 PDF 路由；新增通用官方 PDF V2 adapter
  尚未注册，官网 HTML 与官方登记 adapter 仍缺；
- 官方登记 Provider 未实现，确定性主体门无法完成。

定向账本、签名 evidence sink 与资格门隔离测试通过 `67/67`。这证明底层门禁可复用，不证明真实证据已
经正式 Agent-led Workflow 落账。为保持可信边界，本轮没有手工插入数据库，也没有把网页结论伪装成
`SourceEvidenceSnapshot`。

### 5.1 官方文件 transport/provenance 复测

新增但尚未接入生产 registry 的 V2 adapter 对同一官方文件执行了真实只读 GET，结果如下：

| 文件 | receipt | bytes / pages | content hash | 命中位置 |
| --- | --- | --- | --- | --- |
| 2025 半年度报告 | HMAC 验签通过 | `1,140,729 / 181`，投影前 40 页 | `sha256:ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b` | 第 9 页油泵产品；第 21 页“主要原材料”“内外转子” |
| 2024 收购公告 | HMAC 验签通过 | `464,133 / 6` | `sha256:500f18328779c944a473a6c8506aa7569009df19858160a75711f6c94849672d` | 第 6 页“核心供应商”；第 2、4 页“100%股权” |

解析器固定为 `pypdf-6.14.2-bounded-projection-v1`。两条 receipt 的语义范围都严格为
`ADAPTER_FETCH_AND_PROVENANCE_ONLY`；`publisher_identity_verified=false`、
`semantic_extraction_verified=false`、`semantic_grants=[]`。也就是说，这次复测证明“指定官方 URL
返回了这些 hash-bound 字节和页级摘录”，不由 adapter 自身证明企业身份或采购命题。

同时，确定性资格门已改为：官网归属、直接客户、一跳下游和 make-or-buy 的 PASS 必须来自不同
`ACCOUNT_RESEARCHER→SOURCE_VERIFIER` WorkItem 的 accepted LIVE Artifact，并通过逐谓词
SourceFetchAttempt/Snapshot/content-hash 重验后生成 `ArtifactApplication`；Journey admission 会再次
重验。聚焦资格/账本测试 `40/40` 通过。该门禁消除了调用者直接自报 PASS 的路径，但生产
SourceVerifier Django port 和自动取证在该段复测时尚未接通；§5.3 后续已接通一个 Mandate-bound
TeamRun official bridge，但按当时边界，通用 canonical SourceFetch 尚未进入该条正式 lineage。

SourceVerifier 的 OFFLINE Temporal Replay 还做了语义 ownership 反例：输入摘录使用半年报第 9 页
油泵产品与第 21 页“公司采购的主要原材料……内外转子”，同时故意把上游 `MAKE_OR_BUY` 状态设为
`REFUTES`；模型输入在进入 Agent 前会删除上游 status/reason，Agent 仍按摘录输出 `SUPPORTED`。这只
证明 Verify Agent 不再机械复制上一个组件的结论；它不等于 LIVE 模型调用、正式事实授予或 canonical
数据库落账。

### 5.2 搜索性能最小对比

本轮用同一 known-positive 证据目标做了小样本对比：寻找“生产油泵且公开披露采购内外转子”的直接
账户，并以美湖 2025 年半年报作为已知真例。两个 Provider 的请求 DTO 不同，因此这不是严格的同参数
吞吐基准；比较的主指标是一次有界查询能否让已知真例进入结果、首次排名、能否返回**可复取的官方
完整 URL**以及能否抽到 `MAKE_OR_BUY` 原文。文档命中数、唯一法人提示数和已核验企业数分开计数；
搜索阶段的法人提示仍为 `UNVERIFIED`。

| 路径 | 有界调用 | 本轮实测 | 可复取官方 PDF | 唯一法人提示 / 已核验企业 | 判定 |
| --- | --- | --- | --- | --- | --- |
| DashScope Account Discovery V2（`qwen-plus / turbo`） | 1 次、首屏 | `raw documents=7`，`accepted documents=1` | `0` | `1 / 0` | 能给宽泛候选，不能直接给本题官方证据 |
| DashScope `max` 策略探针 | 1 次 | 约 `26.4s`，`raw documents=6` | `0` | `0 / 0` | 更慢，未改善官方证据召回 |
| DashScope `turbo + assigned_site_list` 探针 | 1 次 | 约 `5.5s`，`raw documents=9` | `0` | `0 / 0` | 限站点后仍未命中官方 PDF |
| 通用网页索引精确短语检索 | 1 次 | 约 `2–3s`，能返回与采购命题直接相关的报告/评级材料 | 不稳定；本轮结果排序不保证 canonical URL | 搜索摘要不授予身份 | 语义召回优于 DashScope，可作宽搜，但必须再走官方查找 |
| CNInfo 官方全文 discovery（无企业 seed） | 1 次公开 GET | 约 `0.59–0.82s`；上游 `46`、首屏 `30`、有界官方文档 `10` | `10` | `4 / 0` | 本题最佳主检索；已知半年报 rank 3，签名 receipt 验签通过 |
| CNInfo 法人名精确 lookup | 每类报告 1 次公开 GET | 单类约 `0.23–0.38s`；美湖半年报与年报均命中 | `1–2` | `1 / 0` | 适合作为二阶段精确查找 |

DashScope 的 `accepted documents` 是 URL/文档数，不是买家公司数；CNInfo 的 `targets` 同样是官方文档
数。任何搜索路径在 SourceVerifier 和确定性主体门之前，`identity_verified_account_count` 都是 `0`。

最小结论：DashScope 没有失效，但对中文监管公告的长尾全文召回不适合作为唯一主路径。推荐把
AccountResearcher 的有界 Search Tool 组合改为：

```text
AI 生成/迭代检索词
→ CNInfo/SSE 官方全文检索优先
→ 通用网页索引补充候选
→ DashScope 作为宽搜 fallback
→ 官方 PDF 独立复取
→ SourceVerifier 只读摘录并提出 proposal
```

“AI 自己搜索”在这里指 AI 决定查询、观察结果并在预算内改写查询；真正联网仍必须通过获准 Search
Tool，不能让模型凭内部知识生成 URL。本轮 CNInfo discovery 已接受无企业 seed 的 Agent terms
`公司采购的主要原材料 / 内外转子 / 机油泵`，窄化到 2025-01-01～2025-09-01 后共命中 17 份官方
文档，Top 1 为美湖 2025 年半年报。该发行人提示仍保持 `UNVERIFIED`，随后才进入独立复取。
当前 Pilot runner 只执行一个 Agent-owned variant 的一次 GET；“观察结果后再改写 terms”的 2～3 次
有界 tool loop 尚未接入正式 TeamRun，不能把本轮 one-shot 测试描述成已完成的自主迭代搜索。

最初的官方 adapter 按发布日期排序后再截前 10 条，导致同一已知真例落在 raw rank 14 以后；这不是
索引缺失，而是排序策略错误。现已按巨潮官方全文检索前端的相关性语义冻结 `sortName=nothing`，排序
策略进入 query/prompt/receipt hash。默认复合 terms `粉末冶金内外转子 / 变速箱油泵` 的复测仍能在
`0.82s` 内让美湖半年报进入 bounded rank 3，摘要文档被排除。检索词拆分仍由 AccountResearcher 负责，
服务端不擅自把模型短语改写成新的商业判断。

最小可执行命令 `run_real_buyer_evidence_pilot --fetch-only` 已真实复取上述半年报：receipt 与官方路由
均验证通过，`1,140,729 bytes / 181 pages / 60 projected pages`，内容哈希仍为
`sha256:ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b`。第 9 页只进入
`DIRECT_ACCOUNT_ROLE` 证据槽，第 21 页只进入 `MAKE_OR_BUY` 证据槽；八个最终 predicate 仍全部
`UNKNOWN`，`ACTIVE_BUYER_SIGNAL` 与 `SIGNAL_FRESHNESS` 的 evidence count 为 `0`。这证明真实检索和
复取可用，不冒充正式模型结论或资格授予。未配置专用 receipt key 时，`--fetch-only` 使用进程临时
HMAC key 并明确输出 `receipt_durable=false`；receipt 可在本次进程内验证，但不能被描述为可跨进程
复验的正式账本。完整模式仍要求独立持久 key 和获准真实模型。

本次代码变更的聚焦测试为 `160/160`；完整 Growth 后端测试按四个新进程区间执行，合计
`1698 passed / 232 skipped / 0 failed`。全量 Ruff、迁移漂移和 diff whitespace 检查通过。单进程全套
曾在约 85% 的既有 Temporal 资源段等待超过 10 分钟，已中止并用相同文件集合分区复跑；该环境现象
不被记录成单进程全套通过。

### 5.3 正式 TeamRun official bridge 验收

随后在干净的 SINTERA Growth 组织上，通过正常 Mandate 授权、Supervisor、ProductTruth 和九岗位
TeamRun 路径完成一次正式 `LIVE / simulation=false` 运行；没有手工提供企业名或来源 URL。

| 项目 | 正式结果 |
| --- | --- |
| TeamRun | `8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e`，`COMPLETED / NOOP` |
| 岗位 | 9 个 WorkItem；前 7 个 `SUCCEEDED`，Content/Engagement 因门禁 `DEFER` |
| 模型 | DashScope `qwen-max`，7 个模型请求；无 FunctionModel/TestModel 回退 |
| 官方检索 | CNInfo 1 次公开 GET；无企业 seed |
| 官方复取 | 尝试 5 份 PDF、3 份验签成功、rank 5 文档入选 |
| 入选证据 | 美湖 2025 半年报；`sha256:ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b` |
| SourceVerifier | `DIRECT_ACCOUNT_ROLE=SUPPORTED`、`MAKE_OR_BUY=SUPPORTED`；其余 6 项 `UNKNOWN` |
| 业务结果 | issuer `UNVERIFIED`、region `UNKNOWN`、qualification grant `0`、`NOOP` |
| 客户侧影响 | Journey、DeliveryAttempt、SMTP、Engagement 与外发全部 `0` |

该运行共落 7 个 `ACCEPTED` Artifact 和 7 个 Application。SourceVerifier 不接收上游 Agent Artifact，
只消费官方 fetch receipt 约束的 evidence index；第 9 页油泵摘录与第 21 页“采购主要原材料包括内外
转子”摘录分别进入同谓词证据槽。finalizer 因主体地域未确认返回
`BUYER_EVIDENCE_PROPOSAL_RECORDED_SCOPE_UNCONFIRMED`，没有把美湖升级为 Mandate 内账户。

独立只读验收命令随后同时核对 PostgreSQL 与 Temporal，返回 `accepted=true / failures=[]`：16 个
result refs 精确对应 1 个 result、7 个 Artifact、7 个 Application 和 1 个 evidence snapshot；Supervisor
root 为 `RUNNING / WAITING`，成功 child 为 `COMPLETED`。该验收本身没有 dispatch、WAKE、Provider、
模型或数据库写入。

因此可接受的是“Agent 团队自主形成 receipt-bound 买家证据 proposal 的有限正式主链”。尚未接受：
通用 Network/SourceFetch、canonical 主体与地域登记、ACTIVE buyer signal、确定性 qualification、多轮
query rewrite、Journey 或发送。

### 5.4 真实单轮候选 batch 扩展

本节记录发生在 §5.3 之后的一次性 report-only 扩展验收。执行仅接受 organization ID
和 source TeamRun ID；企业名、URL 与搜索词均从 source TeamRun 中已 accepted 的 AccountResearcher
QueryPlan 读取，操作员没有提供候选或证据。

| 项目 | 真实结果 |
| --- | --- |
| source TeamRun | `8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e` |
| 模式 | `LIVE / simulation=false / COMPLETED_READ_ONLY_BATCH` |
| Agent-owned query | `粉末冶金内外转子 + 油泵` |
| CNInfo discovery | 1 次公开 GET；raw documents `10` |
| 发行人分组 | `3`，全部仅为 `UNVERIFIED_ISSUER` 去重组 |
| PDF 复取 | attempts `3`；`2 SUCCEEDED / 1 FAILED` |
| Provider calls | `4` = CNInfo `1` + PDF `3` |
| SourceVerifier | DashScope `qwen-max`；model requests `1` |
| 业务表 | before/after delta 全为 `0` |
| 下游对象/副作用 | qualification、Journey、page、channel、DeliveryAttempt、send 与 external side effect 全为 `0` |

三个发行人组的分支是：

1. 美湖股份（发行人提示）：PDF 复取成功且同时拥有油泵产品和“采购主要原材料包括内外转子”的
   核心摘录，因此调用 `qwen-max` 一次。SourceVerifier 对 `DIRECT_ACCOUNT_ROLE` 与
   `MAKE_OR_BUY` 提出 `SUPPORTED`，其余 6 项保持 `UNKNOWN`。
2. 海昌新材：PDF 复取成功，但同一证据 bundle 不具备两个必需核心谓词的完整证据。系统
   确定性跳过 SourceVerifier 模型调用，model request 为 `0`，8 项全部 `UNKNOWN`。
3. 江苏雷利：PDF 复取失败；系统不重试、不用模型填空，model request 为 `0`，8 项全部
   `UNKNOWN`。

`UNVERIFIED_ISSUER` 只是用 CNInfo organization ID 和证券代码组合得到的文档去重单元，不等于
已验证法定主体。三个候选 identity 全为 `UNVERIFIED`，region 全为 `UNKNOWN`；本轮没有
将任何发行人升级为 `VERIFIED_LEGAL_ENTITY`、`VERIFIED_DIRECT_ACCOUNT` 或 Mandate 内可接触企业。

与 report-only 命令同时完成的正式 batch bridge 保持更窄的兼容语义：V2 将单轮签名 batch
receipt 写入 TeamRun usage `live_research_official_batch_results_v2`，上限为 10 份文档、5 个发行人、
5 次 PDF 复取；现有 V1 SearchStage/SourceVerifier 只接收第一个核心证据完整的候选。其他
成功/失败候选保留于 V2 batch receipt，不伪造额外 SourceVerifier Artifact。

在 §5.4 记录节点，已有一个最多 3 轮、全局 issuer-key 去重、无净新即 STOP 的纯函数策略契约，
但当时只真实执行了上述 1 轮，Supervisor 尚未根据策略结果自动 WAKE 并创建第 2/3 个
TeamRun，所以当时的“三轮自主搜索与筛选”为 `NOT_READY`。该限制已由 §5.5 的三轮运行验收
取代。

### 5.5 2026-08-11 自动三轮 official discovery 验收

§5.4 记录的是自动调度接线前的单轮历史状态。后续已在新的 epoch 6 binding
上通过正式 `LIVE / simulation=false` 路径完成三个自动轮次；运行不接受操作员企业 seed、
URL、搜索结果或证据正文。

| 项目 | 验收结果 |
| --- | --- |
| RuntimeBinding | `9be172b9-fda0-4b04-bf12-98074c87f40b`（epoch 6） |
| research cycle | `official-research-cycle:f04b4dba409a0b1e5bd1238d0dfb34c4` |
| round 1 | TeamRun `330e4be9-aefa-4f75-aff4-a0ae0a1170c4`；`2025-08-10..2026-08-10`；`6 / 6 / 1 / 1`；`ITERATE` |
| round 2 | TeamRun `8ff8b9cf-1226-53dd-aed0-285bdead48b2`；`2024-08-09..2025-08-09`；`6 / 2 / 0 / 0`；`ITERATE` |
| round 3 | TeamRun `fe054888-6b78-5652-aff6-8be77a2d577d`；`2023-08-10..2024-08-08`；`7 / 4 / 0 / 0`；`STOP` |
| 四元统计口径 | `observed issuers / net-new issuers / evidence-complete issuers / SourceVerifier terminals` |
| 周期总量 | CNInfo search `3`；official documents `30`；issuer-candidate verification attempts `11`；PDF fetches `11`；SourceVerifier model requests `1` |
| 独立验收 | PostgreSQL + Temporal；`accepted=true / failures=[]`；Supervisor `WAITING` |
| 禁止业务写入 | qualification/Journey/page/channel/DeliveryAttempt/Provider send/customer side effect 均为 `0` |

第 1、2 轮持久化的 `ITERATE` 决策自动驱动后续 TeamRun；第 3 轮到达冻结轮次上限后
确定性 `STOP`。三个公开披露窗口互不重叠，轮间以 issuer key 做全局排除；第 2、3 轮
没有 evidence-complete candidate，因此没有 SourceVerifier plan，也没有为了得到“验证结果”而
调用模型填空。

这次真实运行还暴露了两个需要失败关闭的边界，修正后再完成上述验收：

1. PDF 各页分别脱敏后，两页边界的数字仍可能在合并投影中拼成联系方式样式。
   adapter 现在会对合并文本再做 PII 检测，以不可重试的 safety error 拒绝该投影；
   轮次执行将对应候选的 fetch claim 记为 `FAILED` 后继续其他候选，不把该文本持久化或
   升级为证据。
2. runtime 对“SourceVerifier plan 数为 0”的轮次按契约不写空 settlement ledger；
   auditor 原先把这种合法缺省当成 ledger 丢失，产生假阴性。修正后只有在 plan-key 集合确为
   空时才归一化为空 ledger；只要存在 plan，任何 settlement ledger 缺失仍会失败关闭。

因此，可接受的新结论是“正式 TeamRun 可在冻结 Mandate 与配额内自动执行最多 3 轮
官方资料发现，跨轮去重，对证据不足/安全失败候选不调模型填空，并自动停止”。
这仍只是 official disclosure evidence proposal 边界：发行人单元不等于已验证法定主体，本周期
没有授予地域、直接客户、ACTIVE buyer signal、qualification、Journey、渠道或发送资格。

## 6. 验收判定

- “能否找到真正的真实买家证据”：`PASS`
- “正式 Agent 团队能否自主发现、独立复取并落 receipt-bound evidence proposal”：
  `PASS / LIMITED_OFFICIAL_BRIDGE`
- “能否基于 accepted Agent query 单轮自动扩展到多个发行人并对不完整证据失败关闭”：
  `PASS / READ_ONLY_SINGLE_ROUND_BATCH`
- “能否完成主体/地域/活跃信号验证并进入 canonical qualification”：`NOT_READY`
- “正式 TeamRun V2 是否已能记录有界单轮 batch usage”：`PASS / WIRED`
- “正式 official bridge 是否能自动调度 3 个有界轮次并筛选”：
  `PASS / LIVE_AUTOMATIC_MULTI_ROUND_OFFICIAL_DISCOVERY`
- “通用 Network/canonical SourceFetch/多 Provider fallback 是否完成”：`NOT_READY`
- “是否找到当前开放的明确 RFQ”：`INCONCLUSIVE`
- “是否可以创建可发送 Journey”：`BLOCKED`（超出 Mandate 地域，且无活动级授权、渠道与发送许可）

## 7. 主体可信度与可接触性复核

### 主体和经营真实性

- [2025 年年度报告](https://static.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-04-21/603319_20260421_SIGP.pdf)
  披露统一社会信用代码 `914304001854002881`、A 股代码 `603319`、注册地址和法定代表人；财务报告
  获标准无保留审计意见。2025 年营业收入约 22.45 亿元、归母净利润约 1.04 亿元、经营现金流净额约
  3.15 亿元，主体和持续经营状态可信，但净利润同比下降约 35.82%，仍存在经营压力。
- 公司截至 2026-07-28 仍在上交所持续披露；湖南省政府及省工信厅 2026 年 6 月的公开信息也记录了其
  新能源汽车泵创新中心和生产线项目，可交叉证明实体经营活动。
- 年报披露的官网为 `hnjyb.com`；官网全称、证券代码、地址、企业邮箱域和备案信息一致，当前 HTTPS
  联系页返回正常，邮件域存在 MX 记录。因此 `OFFICIAL_DOMAIN=VERIFIED`。

### 公开渠道与采购角色

- [官网联系页](https://www.hnjyb.com/Contactus/)公开总公司电话 `0734-5239037` 和企业邮箱
  `luolf@hnjyb.com`，构成公开企业渠道。
- 国内销售部、国际市场部和市场开发部均是美湖作为卖方的营销渠道，不等于采购入口；年报中的
  `0734-5239008 / hnjyb@hnjyb.com` 属证券事务渠道，也不应接收供应商推介。
- 未找到公开采购部直线、采购/SQE 邮箱、供应商注册门户、开放 RFQ 或正在引入内外转子新供应商的
  声明。因此只能确认“公司可达”，不能确认“采购角色可达”或“新供应商准入开放”。
- 官网旧版联系页把地址写为“北正街 69 号”，正式年报和当前工商披露为“衡岳北路 69 号”；如后续
  需要线下资料，应以正式披露为准，不能直接依赖旧网页地址。

### 监管与信息质量风险

[湖南证监局 2026-05-22 监管决定](https://www.csrc.gov.cn/hunan/c104484/c7634491/content.shtml)
认定公司微信公众号对一份机器狗零部件框架合同的产品描述、金额含义和风险提示存在不准确、不完整
问题，并采取监管谈话、记入诚信档案。该事项不否定企业主体或经审计采购事实，但公司官网、公众号等
宣传性内容必须降权；采购和商业判断应继续以交易所披露、合同、RFQ 或独立来源为准。

### 接触判定

- 商业上：存在公开企业渠道，可以在人工审核后询问供应商合作的正确采购/SQE 路由。
- 优先级：`TIER_B`。收购苏州莱特后集团已具备内部粉末冶金和油泵转子能力，只有第二来源、特殊规格、
  产能备份、海外本地化或可量化成本/寿命优势成立时，才值得升为 `TIER_A`。
- 当前系统：`BLOCKED`。生产库 LIVE Mandate 仅允许 `CN-JS`，`allowed_channels=[]`、发送日限额为 `0`，
  且当前没有 LIVE Campaign、活动级授权、Journey 或已验证 ChannelEndpoint。
- 即使后续扩大 Mandate 并完成活动级授权，首次也应由人工拨打官网总机，只询问应转采购部还是 SQE；
  不应自动提交留言、使用投资者关系渠道或在采购角色未验证前发送产品资料。
