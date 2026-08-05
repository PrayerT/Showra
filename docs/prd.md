# Showra：仓库产品资产、图册与落地页平台 PRD

| 项目 | 内容 |
| --- | --- |
| 产品名 | Showra |
| 原项目代号 | Supplier Asset Studio |
| 文档版本 | v0.1 |
| 文档日期 | 2026-07-29 |
| 项目状态 | MVP 需求定义 |
| 目标读者 | 产品负责人、前后端工程师、AI 工程师、测试工程师、Codex |
| 默认 AI 服务 | 阿里云百炼 DashScope |
| 默认地域 | 华北 2（北京） |

> 本文是 Showra 的主实现依据。除非后续需求明确覆盖，工程实现不得扩展为通用 Agent 平台、ERP、Marketplace 或完整 CRM。海外产品通过配置切换可用地域；Tripo 仅通过独立北京地域配置和功能开关启用。

## 1. 产品定义

Showra 允许工厂、贸易商和供应商直接在仓库现场，通过手机照片、视频和语音逐条录入产品。系统把仓库中的实物转换为结构化商品数据、白底图、专业场景图、电商图、多语言文案、图册和交互式询价/采购意向页面，并可与企业已有 WMS、ERP 或库存设施连接。

一句话定义：Showra 把仓库中的实物快速转化为商品档案、专业图册和客户专属页面，并与企业现有库存系统连接。

### 1.1 核心价值

Showra 连续解决四个问题：

1. 产品知识散落在人员、图片、标签和聊天记录中，缺少结构化数据。
2. 供应商缺少可直接销售使用的高清图片、多语言文案和统一页面。
3. 销售通过聊天工具、邮件和 PDF 反复发素材，难以快速定制和归因。
4. 供应商无法判断客户关注的产品及采购意向强度。

### 1.2 产品边界

MVP 是数字资产采集、生成、分发和销售意向捕获系统：

- 不是 ERP 或 WMS，不负责采购、生产、库存流水、盘点、库位主数据、财务和物流履约。
- 可以导入/导出商品与 SKU，并缓存来自外部 WMS/ERP 的库存快照；外部系统始终是实时库存的权威来源。
- 不是跨供应商公开 Marketplace。
- 不是完整 CRM，只保存线索、询价、跟进状态和关键行为摘要。
- 不是 CAD 或工业仿真系统；AI 3D 仅用于营销与交互展示。
- 不是通用多 Agent 平台；使用确定性、可审计任务编排，不引入自主 Agent 决策。

## 2. 核心原则

### 2.1 原始证据优先

永久保留用户上传的原始照片、视频、音频和人工确认信息。结构化字段和生成资产必须可追溯到原始证据。

### 2.2 事实与生成内容分离

模型推断不能作为产品事实。每个字段必须包含来源、置信度、证据和确认状态。

字段来源：

- `observed`：从图片、标签或文档直接观察。
- `declared`：用户通过语音或文本明确说明。
- `inferred`：模型根据上下文推测，尚未确认。
- `confirmed`：用户已人工确认。
- `imported`：从外部系统或文件导入。

材质、尺寸、认证、价格、MOQ、交期、承重、安全等级和合规声明无明确证据时必须为空。关键字段未经确认不得自动公开。

### 2.3 采集模式共享底层资产

快速建档不是数据孤岛。两种模式都保存原始素材；单个产品可升级为精细建档，升级只补充缺失素材和字段。

### 2.4 生成资产标识

场景图、AI 补全图和 3D 模型在后台元数据中永久标记为 AI 生成。供应商可配置买家页是否显示“AI 场景示意”，但不能删除后台标记或覆盖原始素材。

### 2.5 商业信息由用户控制

价格、MOQ、库存快照、交期、工厂地址、联系方式和认证文件的公开范围由供应商配置，模型不得决定。库存信息必须显示来源与更新时间，陈旧快照不得伪装成实时库存。

## 3. 用户角色

- 供应商管理员：企业、成员、品牌、审核、发布和线索管理。
- 产品采集员：通过手机照片、录音和问答建立产品。
- 销售人员：选择产品，为客户生成定向页面和追踪链接，跟进询价。
- 采购方：通常免注册浏览、选择规格和数量、加入采购清单、申请样品或提交意向。
- 平台运营人员：处理异常内容和失败任务，维护采集模板和模型路由。

最低权限角色：`OWNER`、`ADMIN`、`EDITOR`、`SALES`、`VIEWER`、`PLATFORM_OPERATOR`。

## 4. 核心业务链路

### 4.1 供应商主动发送

采集产品 → 生成结构与资产 → 销售选择产品 → 配置语言、币种、价格、MOQ、有效期和客户称呼 → 生成唯一链接/二维码 → 客户浏览、比较、下载、选数量、询价 → 链接归因和意向摘要 → 销售跟进。

### 4.2 采购方主动发现

供应商发布可索引公开页 → 系统输出 SSR、结构化数据、站点地图和多语言元信息 → 采购方从搜索引擎、展会二维码、社媒或官网进入 → 匿名会话记录兴趣但不推断真实身份 → 采购方主动提交信息后关联会话 → 供应商收到线索和摘要。

两条链路共享产品资产库、页面组件和询价系统，仅可见性、个性化、归因和 SEO 配置不同。

## 5. 快速建档与精细建档

### 5.1 快速建档（`FAST`）

- 通常 1–3 张照片和 10–60 秒语音。
- 最多提出 3 个阻断式问题。
- 优先生成结构化草稿、1 张标准白底图和基础销售文案。
- 场景图默认 1 张且可关闭；3D 默认不生成。
- 非关键字段允许为空并标记“待补充”。
- 文本和页面骨架完成后可进入审核，图片任务异步且不阻塞草稿。
- 默认“审核后发布”，可由用户明确选择“自动发布草稿”。

### 5.2 精细建档（`QUALITY`）

- 按品类引导拍摄正反面、侧面、细节、标签、包装和尺度参照等 6–12 个素材。
- 完成较完整语音介绍或逐项确认。
- 每次只问一个问题，直到关键字段完整度达到阈值或用户结束。
- 生成多张白底图、至少 2 张场景图、详细多语言文案和完整规格表。
- 用户可选择快速 3D 预览或高精度 3D。
- 所有生成资产通过自动 QA 后进入人工审核。

### 5.3 数据枚举

```text
CaptureProfile = FAST | QUALITY
AssetQuality = PREVIEW | STANDARD | HIGH | ULTRA
ProductCompleteness = critical_fields_score + media_coverage_score
                      + commercial_fields_score + localization_score
                      + total_score
```

## 6. MVP 范围

### 6.1 P0

- 企业、成员、权限与审计。
- Flutter 拍照、录音、重拍、缓存和上传。
- 快速/精细模式、实时 ASR 和最终校正。
- 图片质量判断、引导拍摄、OCR、多模态抽取、追问和字段确认。
- 产品、规格、变体、商业字段和证据链。
- 白底图、场景图、自动 QA、重试和人工审核。
- 中英文文案；架构支持更多语言。
- 公开产品页与链接可见客户专属页。
- 采购清单、规格/数量选择、询价和采购意向。
- 基础/详细追踪、线索、确定性评分和意向摘要。
- 模型任务、失败重试、成本账本和平台运营后台。
- 产品/SKU CSV 导入导出、外部 SKU 映射、库存快照导入和页面库存展示策略。

### 6.2 P0.5 功能开关

- Tripo 快速 3D 预览。
- AI 语音播报提问。
- 多语言自动翻译。
- 产品图文语义搜索。
- 页面密码和有效期。
- 实时访问提醒。

### 6.3 明确不进入 MVP

在线支付、正式合同、自建实时库存账本、库存流水/盘点/调拨、物流/海关/税务计算、完整报价审批、完整 CRM、跨供应商 Marketplace、工业数字孪生、自由拖拽编辑器、自主外呼/营销、模型自动修改价格/MOQ/交期。

## 7. 移动采集体验

1. 用户点击“录入产品”，选择“快速建档”或“精细建档”，创建 `CaptureSession`。
2. 首张照片返回候选品类、模糊/曝光/遮挡/主体大小问题、下一角度和采集模板。
3. 精细模式显示已完成、待完成和可选视角；快速模式只显示最少要求。
4. 录音实时显示转写，结束后允许直接编辑。提示用户介绍名称、型号、材质、尺寸、颜色、MOQ、定制内容和市场，并明确未知内容不会自动编造。
5. 系统合并图片、OCR 和语音，只追问产品身份、规格、商业、合规和营销中高价值的缺失字段。
6. 完成后分别展示整理信息、生成白底图、生成场景图、需要补充或可以审核等异步状态；不得用无限加载页阻塞离开。

追问停止条件：FAST 已问 3 个阻断问题；QUALITY 关键字段完整度 ≥90%；用户稍后补充；剩余均非关键；或无法生成新的高价值问题。

## 8. 领域数据

### 8.1 事实字段

```json
{
  "value": "FL-200",
  "source_type": "observed",
  "evidence_ids": ["ocr-block-uuid"],
  "confidence": 0.96,
  "confirmation_status": "unconfirmed"
}
```

### 8.2 Product

```json
{
  "id": "uuid",
  "organization_id": "uuid",
  "capture_profile": "FAST",
  "status": "NEEDS_REVIEW",
  "name": {},
  "model_number": {},
  "category_id": "uuid",
  "description": {},
  "selling_points": [],
  "attributes": [],
  "variants": [],
  "commercial_terms": {},
  "certifications": [],
  "assets": [],
  "completeness": {},
  "created_at": "iso8601",
  "updated_at": "iso8601"
}
```

### 8.3 ProductAttribute

属性包含 `key`、`display_name`、`value`、`unit`、来源、证据、置信度、确认状态和 `visibility`。

### 8.4 ProductVariant

变体轴必须结构化支持颜色、尺寸、功率、材质和包装，不能仅保存自由文本。变体包含 SKU、option values、MOQ、价格策略、价格/币种、交期和状态。

### 8.5 Evidence

Evidence 包含类型、原始资产、音频时间段或图像 bounding box、原始文本、创建者和 `model_run_id`，用于将每个事实追溯到原始证据。

### 8.6 核心表

```text
organizations, organization_members, factory_profiles, capture_templates,
capture_sessions, capture_media, audio_transcripts, transcript_segments,
ocr_blocks, evidences, products, product_localizations, product_attributes,
product_variants, product_variant_values, commercial_terms, certifications,
assets, generation_jobs, model_runs, model_prompts, share_pages,
share_page_products, share_links, buyer_sessions, tracking_events,
buyer_contacts, leads, lead_scores, inquiries, inquiry_items, audit_logs,
usage_ledger
```

所有业务表必须含 `organization_id`，Repository/QuerySet 统一注入租户过滤。不得依赖前端组织 ID 授权。

## 9. 状态机

```text
CaptureSession: DRAFT -> CAPTURING -> UPLOADING -> PROCESSING
                -> NEEDS_INPUT | REVIEW_READY -> COMPLETED
                terminal: FAILED | CANCELED

Product: DRAFT -> PROCESSING -> NEEDS_INPUT | NEEDS_REVIEW
         -> ACTIVE -> PAUSED | ARCHIVED

GenerationJob: QUEUED -> RUNNING -> SUCCEEDED
               | FAILED_RETRYABLE -> QUEUED
               | FAILED_FINAL | CANCELED

SharePage: DRAFT -> PUBLISHED -> EXPIRED | PAUSED | ARCHIVED

Inquiry: SUBMITTED -> ACKNOWLEDGED -> QUOTING -> NEGOTIATING
         -> WON | LOST
         any applicable state -> SPAM
```

所有状态变化写入 `AuditLog`，非法转换由领域服务拒绝。

## 10. AI 处理流水线

系统使用确定性任务 DAG，模型不得改变顺序或调用未授权工具。

```text
CAPTURE_FINALIZED
  ├─ FINAL_ASR
  ├─ MEDIA_QUALITY_ANALYSIS
  ├─ OCR_EXTRACTION
  └─ VISUAL_PRODUCT_ANALYSIS
       -> FACT_MERGE_AND_CONFLICT_CHECK
       -> MISSING_FIELD_EVALUATION
          ├─ NEEDS_USER_INPUT
          └─ STRUCTURED_DRAFT_READY
               -> COPY_AND_TRANSLATION
               -> WHITE_BACKGROUND_ASSET
               -> SCENE_ASSET
               -> MULTIMODAL_ASSET_QA
                  ├─ REGENERATE (最多 2 次)
                  ├─ MANUAL_REVIEW
                  └─ REVIEW_READY
                       -> USER_APPROVAL -> PUBLISH
```

3D 独立且不阻塞发布：

```text
USER_REQUESTS_3D -> INPUT_COVERAGE_CHECK
  ├─ REQUEST_MORE_ANGLES
  └─ GENERATE_3D -> 3D_QA -> USER_APPROVAL
```

### 10.1 ModelGateway

所有 DashScope 调用经过统一网关。网关负责：

- 按逻辑任务和质量模式选择模型。
- 注入地域、Workspace、超时、限流与重试。
- 记录请求元数据、模型快照、耗时、Token、媒体数量和成本。
- 校验结构化输出并执行受控降级。
- 屏蔽供应商差异；开发/CI 使用 `MockProvider`。
- 生产固定模型快照，避免稳定别名更新导致漂移。

### 10.2 模型用途

- 实时 ASR：`qwen3-asr-flash-realtime`；保存音频与实时文本。
- 最终 ASR：FAST 使用 `qwen3-asr-flash`，QUALITY 使用 `fun-asr-flash-2026-06-15` 并注入企业和行业热词。
- 视觉理解/抽取：Flash 用于快速反馈；Plus 用于多图关联、变体和冲突；Max 仅用于疑难升级。
- OCR：`qwen3.5-ocr`；保留文本块位置，不能覆盖已确认字段。
- 白底图：Plus/Max 只做背景、边缘、阴影和画面增强，不得改变形状、接口、开孔、按钮、纹理、Logo、铭牌、文字或颜色。
- 场景图：Wan 标准/Pro；不得虚构功能、认证、文字或品牌。
- 3D：Tripo P1.0/H3.1，仅北京地域；生成前检查视角覆盖，输出立即保存自有对象存储。
- 搜索：MVP 默认 PostgreSQL 全文；可选 VL Embedding + Rerank。

完整逻辑路由由版本化配置管理，见 `packages/model_schemas/model-routing.yaml`。

### 10.3 Prompt 与 Schema

Prompt 以 `task/version.md` 保存，`ModelRun` 关联 `prompt_version`。事实抽取和 QA 必须使用 JSON Schema，禁止解析非结构化自然语言更新数据库。验证失败先执行一次修复，仍失败进入人工队列。

## 11. 资产管理与 QA

资产类型：`ORIGINAL_IMAGE`、`ORIGINAL_VIDEO`、`ORIGINAL_AUDIO`、`WHITE_BACKGROUND`、`SCENE_IMAGE`、`DETAIL_IMAGE`、`DIMENSION_IMAGE`、`PACKAGING_IMAGE`、`GENERATED_COPY`、`PDF_EXPORT`、`THREE_D_PREVIEW`、`THREE_D_HIGH_QUALITY`、`CERTIFICATE`、`MANUAL_UPLOAD`。

每个资产保存源资产、生成标记、模型运行、质量级别、QA 状态、尺寸、MIME、存储 Key、公开范围和时间。

白底图 QA 检查主体完整、纯白背景、颜色、Logo/文字、接口/孔位/按键/部件、分辨率和伪影。场景图 QA 检查主体身份、比例、用途、虚构内容和渠道构图。每个资产最多自动再生成 2 次，随后人工审核。

## 12. 页面与买家交互

页面类型：

- `Public Catalog`：公开，可配置搜索引擎索引。
- `Targeted Sales Page`：仅链接访问，可按客户配置。
- `Quick Quote Page`：复用 Targeted 数据模型，功能开关开放。

MVP 只提供受控模板。可配置 Logo、品牌、主色、封面、企业简介、联系方式、语言、币种、产品排序、价格、MOQ/交期、CTA、询价字段、可见性、索引、有效期/密码、AI 标签、下载许可和追踪级别。禁止任意脚本、自定义 JavaScript、自由信息架构和自由询价逻辑。

采购方可浏览、看图/3D/规格/MOQ/认证、选择变体和数量、加入采购清单、比较最多 4 个产品、下载允许文件、申请样品并提交询价或订单意向。

MVP 交易模式只实现 `QUOTE_REQUEST` 和 `DRAFT_ORDER`。DRAFT_ORDER 明示“提交后由供应商确认价格、库存、交期和交易条款”。

价格策略：`HIDDEN`、`RANGE`、`EXACT`、`TIERED`、`RECIPIENT_OVERRIDE`。客户覆盖价格保留创建人、更新时间和有效期。

询价默认收集姓名、公司、国家/地区、邮箱、电话/WhatsApp、数量、目标交期、目的地、要求和附件；至少保留一种可回复联系方式。

## 13. 行为追踪与意向

### 13.1 追踪级别

- `OFF`：只记录询价和安全日志。
- `BASIC`（默认）：页面/产品浏览、下载、采购清单和询价；第一方匿名会话。
- `DETAILED`：增加回访、停留时间分段、规格/图片/比较/3D 互动和专属链接归因；按地区和配置提供隐私提示/同意。

身份层级：`ANONYMOUS_SESSION`、`KNOWN_RECIPIENT_LINK`、`SELF_IDENTIFIED_LEAD`、`VERIFIED_COMPANY_CONTACT`。IP 仅用于安全、粗粒度地域和反滥用，不得展示为具体自然人身份。

允许事件：页面/产品曝光浏览、图库、规格展开、下载、3D、变体/数量、比较、采购清单、样品、联系、询价和回访。禁止采集未提交表单、密码、剪贴板、跨站浏览、细粒度鼠标轨迹或设备指纹。

事件通过 `POST /api/v1/public/events/batch` 批量提交，服务端按 `event_id` 去重，客户端支持本地队列和失败重试。

### 13.2 确定性评分

```yaml
page_view: 1
product_view: 3
spec_expand: 4
gallery_open: 2
document_download: 10
three_d_interaction: 6
compare_add: 8
inquiry_cart_add: 15
sample_request_start: 20
return_visit_7d: 12
inquiry_submit: 35
```

```text
score = min(100,
  event_score_with_time_decay + identity_bonus + revisit_bonus
  + product_breadth_bonus)
```

展示使用“意向信号较强”“建议优先跟进”等表达，不能声称必然采购。结构化事件可由模型生成解释摘要，但分数仍由规则计算。

## 14. API 范围

API 基础路径 `/api/v1`，包含：

- 认证/企业：登录、刷新、当前用户、组织和成员。
- 采集：会话、预签名上传、完成上传、回答、finalize/cancel、下一问题和 ASR WebSocket。
- 产品：列表、详情、修改、确认字段、升级、发布、资产和 3D 生成。
- 页面：页面 CRUD、发布、链接和分析。
- 公开：`/p/{public_slug}`、`/s/{share_token}`、公开产品、事件和询价。
- 询价/线索：列表、详情、状态和备注。
- 任务/运营：任务查询/重试/取消、模型运行和成本。

所有创建类接口支持 `Idempotency-Key`。

## 15. 技术架构

```text
Flutter mobile ── REST/WebSocket ─┐
React + Vite admin ── REST ───────┼─ Django 5 + DRF
Next.js showroom ── REST/SSR ─────┘    ├─ Channels
                                       ├─ Celery + Redis
                                       ├─ PostgreSQL
                                       ├─ ModelGateway -> DashScope
                                       └─ StorageAdapter -> OSS/CDN
```

公开页面必须 SSR；团队若拒绝 Next.js，可使用 Django SSR + React Islands，但纯 SPA 不得承担 SEO 页面。

### 15.1 仓库结构

```text
apps/mobile_flutter
apps/admin_web
apps/showroom_web
services/api/config
services/api/domains/{accounts,capture,products,assets,pages,inquiries,analytics,ai}
services/api/tests
packages/{contracts,ui,model_schemas}
infra/{docker,terraform,monitoring}
docs
```

### 15.2 事件存储

MVP 使用 PostgreSQL 月分区 `TrackingEvent`，Celery 聚合日统计。单日事件 >500 万、查询 P95 >2 秒或影响核心交易查询时迁移 ClickHouse。

## 16. DashScope 接入与成本

- API Key 仅存在服务端 Secret Manager/环境变量，前端不直连。
- `ModelRun` 记录地域、Workspace、逻辑任务、实际模型、模型快照和 Prompt 版本。
- 3D 独立路由北京地域；多地域凭据由 Workspace 配置管理。
- 文本/视觉结构化任务优先 OpenAI 兼容接口；实时 ASR、Wan、Tripo、Embedding/Rerank 使用官方原生协议。
- 异步优先回调/事件；轮询指数退避。
- 429、5xx、网络超时可重试；参数、合规拒绝和 Schema 错误不可盲目重试。

每个组织维护月度 AI 账本：输入/输出 Token、图片数、音频秒数、生成图数、3D 任务数、延迟、估算成本和实际成本。

FAST 默认 1 张白底、1 张场景、无 3D、非默认 Max、最多 2 次再生成。QUALITY 默认 3 张白底/多角度、2 张场景、3D 单独确认、Max 仅冲突升级和疑难审核。

## 17. 审核体验

审核页并列展示原始照片、生成资产、转写、OCR、结构化字段、证据与置信度、缺失/冲突、生成标识和发布预览。用户可确认/修改/标未知、删除错误资产、单项重生成、请求补拍、保存草稿或发布。

认证、价格、MOQ、交期和尺寸未经确认不得公开。

## 18. SEO 与公开发现

公开页面具备 SSR、独立 Title/Description/Canonical、Product/Organization/Breadcrumb 结构化数据、hreflang、XML Sitemap、Open Graph、索引开关、图片 Alt、供应商身份、联系入口和性能优化。

SEO 文案只基于已确认字段，禁止无法证明的“行业第一”“最高等级”“100% 合规”等表述。

## 19. 通知

P0 支持站内和邮件：草稿完成、需要补充、图片失败、可以审核、新询价、已知客户回访、高意向线索和重要文件下载。微信、WhatsApp、飞书后续集成；通知模块先定义 Provider 接口。

## 20. 隐私、安全和审计

- 数据最小化、第一方追踪、不跨站追踪。
- 上传使用短期预签名 URL；原始文件默认私有；公开使用派生副本和 CDN。
- 验证 MIME、扩展名、尺寸和恶意内容；原始与生成资产使用不同前缀。
- 审计商业字段、发布、专属页、价格覆盖、导出、删除、模型重试、路由修改和平台人员访问租户。

## 21. 非功能要求

| 指标 | 工程目标 |
| --- | --- |
| 拍照后基础质量反馈 | P95 <3 秒 |
| 实时字幕首个有效结果 | P95 <1 秒 |
| FAST 结构化草稿 | 上传完成后 P95 <90 秒 |
| FAST 可审核页面骨架 | P95 <3 分钟，图片可异步 |
| QUALITY 结构化草稿 | P95 <5 分钟 |
| QUALITY 完整图片资产 | P95 <20 分钟 |
| 公开页移动 LCP | P75 <2.5 秒 |
| 事件批量上报成功率 | ≥99% |
| MVP API 月可用性 | 99.5% |

模型异常不得影响已发布页面和既有资产。统一 Trace ID 覆盖请求与任务。监控 API/Celery/模型、重试、图片 QA、单位产品成本、询价转化、事件丢失和链接归因。

## 22. 质量评价与测试

Golden Dataset 至少覆盖灯具、家居用品、五金工具、宠物用品和小家电；每类覆盖正常、低光、反光、透明、相似型号、模糊标签、方言/术语和中英混合型号。

评价 ASR 术语/型号/数字单位准确率和修改率；抽取 Precision/Recall、无证据率、冲突和人工修改；白底图主体/Logo/文字/结构/接受率；场景图一致性、合理性和虚构率；追踪去重、归因、关联和摘要可解释性。

自动化测试包括后端单元/API Contract/租户权限/状态机/Mock/Schema/Prompt 回归、Flutter E2E、公开询价 E2E、离线事件重试和模型失败降级。CI 禁止调用付费模型，真实模型回归走独立定时任务。

## 23. MVP 验收标准

### 23.1 快速建档

给定 1 张清晰照片和 ≤60 秒中文语音，一次会话生成产品草稿、可追溯或待确认名称、结构化属性、1 张白底图、英文文案和可预览页面。无证据关键字段为空或标记推断。

### 23.2 精细建档

给定 ≥6 个引导视角和完整语音，生成产品/变体/规格，列出缺失与冲突，至少 2 张资产通过 QA，可选择 Tripo 预览，并在发布前完成字段/资产审核。

### 23.3 分享、发现和询价

销售可选产品创建唯一客户页并看到访问、浏览、下载、采购清单和询价。公开页可配置索引；匿名采购方可询价，供应商只看到来源、行为和主动提供的身份。询价保存明细、来源页面、分享链接、行为摘要和状态。

## 24. 路线图

- Phase 0 技术验证：工厂 ASR、标签 OCR、图音联合抽取、白底真实性、场景一致性和多图 3D；交付 Golden Dataset、基准、Prompt 和成本。
- Phase 1 MVP：双模式采集、审核、公开/专属页、采购清单、询价、基础追踪和模型运维。
- Phase 1.5 销售增强：价格覆盖、报价页、回访、多语言、PDF、分享卡片和详细分析。
- Phase 2 数字资产平台：批量导入、3D/AR、渠道导出、语义搜索、API、ERP/PIM 和协作审批。
- Phase 3 供应商网络：验证供应商规模、数据质量、真实需求和付费意愿后再评估 Marketplace。

## 25. Codex 实施约束

- 先建领域模型、状态机和 ModelGateway，再开发具体模型调用。
- 模型调用不得散落在 View、Serializer、Flutter 或 React。
- 不硬编码 DashScope Key、地域、URL 或模型名。
- 保存模型原始响应、解析结果和 Schema 校验状态。
- 事实字段必须有 Evidence 和来源；异步任务和创建接口幂等。
- 多租户查询由服务端限定；生成文件落自有对象存储。
- 不默认创建 3D，不默认自动发布，不实现自由 Agent/外部自动发送。
- 生成场景图不覆盖实拍；不通过 IP 展示自然人身份；不采集未提交表单。
- 每个模块具备单元、权限和失败重试测试。
- 首要闭环是“照片和语音 → 可审核产品页”。

## 26. 建议开发里程碑

1. 基础骨架：Monorepo、Django/PostgreSQL/Redis/Celery/存储、组织权限/审计、ModelGateway/MockProvider、CaptureSession/Product/Evidence/Asset/Job。
2. 采集闭环：Flutter、预签名上传、实时 ASR、OCR/视觉、结构抽取、追问和审核页。
3. 资产生成：白底、场景、自动 QA、重试/人工队列、资产版本与公开范围。
4. 页面与询价：公开/专属页、变体/数量/清单、询价、SEO 和分享卡片。
5. 追踪与意向：匿名会话、唯一链接、批量事件、规则评分、摘要和通知。
6. 3D Beta：覆盖检查、Tripo P1.0、持久化/Web 预览、H3.1、成本确认和开关。

## 27. 最终成功判断

成功不是生成了多少 AI 图片，而是验证：供应商在缺少图册和专业资料时能用手机采集产品知识；Showra 能生成可信、可审核、可分享资产；采购方能提交明确采购需求；供应商能识别值得优先跟进的客户和产品。只有产生真实询价、持续使用和付费意愿后，才扩展 3D、AR、数字孪生、渠道分发和供应商网络。
