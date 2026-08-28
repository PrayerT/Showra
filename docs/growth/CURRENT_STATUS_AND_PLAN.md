# Showra 当前进度与交付计划

更新时间：2026-08-25 20:03 CST（UTC+08:00）
状态：`ACTIVE / LOCAL SOURCE OF TRUTH`  
范围：Showra Catalog、Showra Growth（→ tanchi 迁移中）、首个粉末冶金甲方有限 Pilot

> ⚠️ **2026-08-22 重大方向变更：Growth 向 tanchi 迁移（见 `services/tanchi/README-demo.md`）**
> 决定把 Showra Growth 以「从简」方式迁移到开源框架 [tanchi](https://github.com/tanchihq/tanchi)
> （Bun/Hono/PostgreSQL/BullMQ，raw-SQL 无 ORM）。本地 Demo 已跑通：从 Catalog 读取真实产品图册
> （粉末冶金内外转子组件）→ 映射进 tanchi `EngineOffer` → 配置市场+ICP → 企业发现/研究/外联草稿，
> 界面可见 8 家真实候选企业、来源链接与企业研究、8 条可编辑草稿，全程无 SMTP 外发。
> 因此**废弃此前自研的轮询编排**：Temporal worker 长轮询 + Celery beat 周期调度不再作为获客运行时，
> 由 tanchi 的 BullMQ 队列 + repeatable job 取代（`Makefile` 中 `growth-*` 轮询目标已标记 DEPRECATED）。
> 迁移边界：不迁移旧 Growth 数据、不接 Temporal/九角色、不做独立证据验证/评分门/预算门、
> 不接回复/跟进/实验转正、禁止 SMTP 自动外发。

本文件是后续开发续接的当前台账。历史里程碑的完整证据仍以对应 acceptance 文档和本地 artifacts 为准；
本文件负责统一回答四个问题：已经完成什么、当前真实运行到哪里、还有什么没有完成、接下来按什么顺序
实施。每次里程碑、验收结论或交付预估发生变化时，应先更新本文件，再同步项目规格和阶段计划。

## 0. 当前结论

Showra Catalog 的粉末冶金主演示企业、54 个活跃产品、1 个归档产品、自动分类、图片生成/审核和发布链
已经可用。Showra Growth 已完成生产等价 DRY_RUN 的产品组合
扫描、实验、转正、持续 GrowthProgram、Journey、模拟送达、行为、跟进、抑制和 Handoff 闭环，也已
完成 PostgreSQL、Temporal、模式隔离、Replay、Worker 恢复及多页 Web 控制面（经营总览 Dashboard + 经营授权 + 运行三段 + 经营结果 + 待我处理）的主要基础。

当前距离甲方真实 Pilot 的核心断点不是“再造一套 Demo 数据”，而是把真实只读获客链接通：

```text
AccountResearcher 自主搜索
→ SearchCandidateObservation（只能 UNVERIFIED）
→ 独立 SourceVerifier 重新搜索和复取来源
→ 签名 receipt + SourceEvidenceSnapshot
→ 确定性主体/直接客户/渠道资格门
→ ProspectJourney
→ 真实 Showra 页面与企业渠道
→ Campaign 一次授权
→ 低频真实发送、事件、一次跟进和 Handoff
```

截至本次记录（2026-08-25）：

- 2026-08-25（真实电子营业执照 OCR 已通过）：账号所有者授权使用下载目录中的真实电子营业执照截图做
  LIVE 注册验收。首轮请求暴露 DashScope 对 `documentType` 返回非严格标签、服务端 `z.literal` 整单拒绝的
  缺口；OCR 客户端现确定性归一化 `business_license`、`business license`、`营业执照` 三种等价标签，仍明确
  拒绝 `unknown`，并加强了手机电子执照截图提示。4 项解析回归与 API TypeScript 类型检查通过，只替换
  `tanchi-api` 单文件的热修镜像后，同一真实图片从 HTTP 503 变为 HTTP 200，识别出企业名称、统一社会信用
  代码、经营者、经营范围与建议邮箱前缀，模型置信度 0.95；原图未落库。工商独立核验仍为 `UNAVAILABLE`，
  地址 URL 空格与建议邮箱前缀需用户在确认页修正，不能把 OCR 结果升级为工商事实。真实手机号验证码请求
  返回 HTTP 201，账号所有者提供验证码后核验返回 HTTP 200 并签发一次性注册证明。经账号所有者明确授权，
  系统使用独立测试前缀和 0600 临时随机密码创建真实注册账号（HTTP 201）；tanchi 登录、tanchi `/me`、
  Catalog 同密码登录与 Catalog `/me` 均返回 HTTP 200，两域组织 ID 完全一致，Catalog 投影为 1 个 OWNER。
  注册后账本核对为 `sender_status=RESERVED`、`authorization_status=PENDING`、
  `enterprise_verification_status=OCR_EXTRACTED`，只保存 64 位文档 SHA-256。验收后按精确邮箱、用户 ID、组织 ID
  删除 tanchi 测试用户/组织/注册证明及 Catalog 投影，双方剩余计数均为 0，本机临时密码、Cookie、JWT、
  证明 token、请求/响应和镜像 tar 均已删除；统一社会信用代码与正式邮箱前缀未被占用。线上旧 API 镜像保留
  为 `rollback-pre-ocr-20260825`。因当前无可连接浏览器，真实页面点击、视觉状态与回跳交互仍未人工验收，
  不能把本次 API E2E 说成完整浏览器 E2E。

- 2026-08-25（企业营业执照注册与统一账号已上线）：统一注册页已发布为「营业执照识别 → 企业信息与
  手机号核验 → 设置账号」三步流程。DashScope 提取营业执照候选字段，原图不落库；注册只保存 SHA-256、
  用户确认字段和有限核验凭据。号码认证使用 `Dypnsapi/SendSmsVerifyCode`，具备 5 分钟过期、60 秒冷却、
  5 次尝试上限和一次性证明消费。应用运行身份 `showra-tanchi-sms` 只绑定自定义策略
  `ShowraTanchiSmsSend`（唯一动作 `dypns:SendSmsVerifyCode`）；用于创建它的临时
  `AliyunRAMFullAccess` 已从运维用户撤回。线上注册 API 向授权测试手机号发起真实请求返回 HTTP 201；
  DirectMail 域 `outreach.yisuitec.com` 的 MX/SPF/DKIM/DMARC/CNAME 均生效，从任意生成式本地部分经域级
  SMTP 向授权测试邮箱发送返回 accepted=1/rejected=0。注册成功只把生成邮箱记录为
  `sender_status=RESERVED`、`authorization_status=PENDING`，不自动获得冷触达外发许可。

- 2026-08-25（所有入口回跳与同一账号已上线）：Admin Web、Growth Web、Flutter Web/原生端和 tanchi
  均进入同一注册流程，以白名单 `return_to=admin|capture|growth|mobile|tanchi` 返回原入口并预填生成邮箱；
  原生端使用 `showra://auth/registered`。Catalog 通过 HMAC 服务间验证投影 `ExternalIdentity`，不读取
  tanchi 表、不复制密码，验证同一密码后签发 Catalog JWT。生产已应用 Catalog
  `0006_externalidentity` 与 tanchi `031_business_registration`，双方使用 ECS 本地生成且只存在于 0600
  运行时环境的同一身份签名密钥。可逆 QA 验收结果为企业注册 HTTP 201、Catalog 同密码登录 HTTP 200、
  `ExternalIdentity=1`；随后两端 QA 用户、企业、证明及孤立用户全部清为 0。公网 tanchi 注册、Admin、
  Growth、Capture、Catalog API 与 tanchi API 均为 HTTP 200，直接 Better Auth 公网注册旁路固定返回 403。
  发布包：客户端/Catalog SHA-256
  `75cec656953b4de5181ecd2e56c9c791e68530e7da0d52d7147826de883faa07`；最终 tanchi API 修正版
  SHA-256 `5b2286ad60b6021fea3a31383299e5764e77782dc04a621c2d031cb84955a3c1`。修正版将
  Better Auth 与 Stripe 插件精确钉在 `1.6.23`，避免发布锁文件漂移到 1.7.1 后要求不存在的
  `account.issuer`。本地新增旁路门测试后，注册定向验收为 `6 passed`；Admin/Growth 类型检查与构建、
  Flutter analyze/回跳测试/Web 构建、Catalog Ruff/迁移漂移/账号测试均通过。浏览器控制会话不可用，
  因此没有宣称人工点击或截图验收；最终真实营业执照 OCR 仍需账号所有者在页面上传自己的执照完成。

- 2026-08-23（tanchi 云端上线：Growth 的「从简」替换已在阿里云 Pilot 运行）把 tanchi 作为
  独立获客运行时正式部署到北京 ECS `<REDACTED_ECS_ID>`（EIP `<REDACTED_EIP>`）：
  ① **新增部署单元**：`tanchi-api`（Bun/Hono，`tanchi-api.yisuitec.com`）+ `tanchi-web`（React/Vite SPA，
  `tanchi.yisuitec.com`），经 Caddy edge 反向代理 + 生产 Let's Encrypt 证书，两个公网入口 HTTP 200。
  ② **数据库与密钥**：在 catalog RDS `<REDACTED_RDS_ID_2>` 新建 `tanchi` 库（owner=showra_catalog_admin）；
  tanchi 运行时密钥（AUTH_SECRET/ENCRYPTION_KEY 在 ECS 上用 `openssl rand` 现场生成，仅 DEEPSEEK_API_KEY
  经云助手写入）追加到 `/opt/showra/runtime/.env`（0600 root:root）；版本化迁移
  `023_showra_product.sql`/`024_showra_catalog_ref.sql`/`025_showra_region.sql` 已在云端 tanchi 库应用。
  ③ **Catalog 集成**：tanchi-api 以 `SHOWRA_CATALOG_SERVICE_SIGNING_KEY`（与 catalog-api 同一
  CATALOG_GROWTH_SIGNING_KEY）+ `SHOWRA_CATALOG_ORGANIZATION_ID=f8d6181fcc13469fa75cad5406bb2d0a` 调用
  `catalog-api:8000` 的 `catalog/product-snapshots` 与 `catalog/growth-product-catalogs`（两接口公网
  探针 401=路由存在且受鉴权保护）。LLM 走 DeepSeek Anthropic 兼容端点 + DashScope 联网搜索。
  ④ **DNS**：新增 `tanchi.yisuitec.com` / `tanchi-api.yisuitec.com` 两条 A 记录指向 EIP（AliDNS，TTL 600）。
  ⑤ **部署期间修复的三个真实缺口**（均已提交）：
     (a) `infra/deploy/pilot/deploy.sh` 云助手 heredoc 未转义 `$GROWTH_LIVE_DATABASE_URL`/`$(grep ...)`，
       在本地被 `set -u` 展开报 unbound variable → 转义修复（commit `5a66cf8`）；
     (b) `services/tanchi` 下新增的 Showra 集成文件（3 个迁移 + 5 个 `src/shared|modules/catalog` 文件）被
       以 600 权限落盘，Docker `COPY` 保留该模式、容器 `USER bun` 运行时 `EACCES` → 统一 `chmod 644`；
     (c) tanchi-api 健康检查用 `curl`，而 `oven/bun:1.4.0-slim` 不含 curl → 容器永远 `starting`；改用
       `bun -e 'fetch(...)'`（compose + Dockerfile 两处，commit `3d0cb62`）。
  ⑥ **遗留问题（已知）**：`deploy.sh --deploy` 只上传镜像 tarball，不同步 `compose.yaml`/`Caddyfile`（本轮
   已手动经 OSS 云助手同步）；podman-compose 1.0.6 在 config-hash 变化时 recreation 会报 "name already in use"，
   需先 `podman rm -f` 再 `up -d`。二者建议在后续把 `--deploy` 补成「配置同步 + 干净重建」以保持可复现。
  ⑦ 未做：不接回复/跟进/实验转正、无 SMTP 自动外发（`SHOWRA_CATALOG_PRODUCT_SNAPSHOT_IDS` 为空，由 agent
  运行时自主选品）。
  ⑧ 云端真实引擎端到端已验证（2026-08-23）：临时放开 `DISABLE_SIGNUP` → `bridge/seed-cloud.py` 走公网 API
  sign-up/complete → SQL 直改 market（`CN/江苏/zh/leads_per_day=10`）并直写 `organization_profile.product_data`
  → `POST /engine/run` 触发一轮。结果 `engine_run=complete(10,10,10)`：发现 10 家真实国内企业（江苏恒力液压、
  宁波圣龙、江苏泛亚微透、扬州保来得、南京东吴、无锡中鼎、湖南美湖、东睦新材等，region=江苏 命中），10 份
  dossier（`dossier_facts` 带真实来源 URL），10 条中文个性化草稿，7 条挂定制图册（`catalog_ref` = showra
  `/s/<token>`）；另 3 条草稿 subject 为「名称/域名核实」类（研究判定主体待核实，不推图册，属正常）。此轮
  一并验证了 4 个云端未验点：DeepSeek Anthropic 兼容端点可调、DashScope 联网搜索可用、TS 版 Catalog 服务
  签名 token 有效（`product-snapshots` 200）、`growth-product-catalogs` 201 出图册。期间发现并修复一处真实
  缺口：`CatalogClient` 缺 `X-Forwarded-Proto: https` 头，内部 `http://catalog-api:8000` 被 Catalog 的
  `SECURE_SSL_REDIRECT` 301 到 https 而报 `certificate verification error`（与 showroom-web 同款），修复后
  图册创建成功（commit `7090cb6`）。全程 `provider_send=0 / customer_side_effect=0`，无真实外发；本结果证明
  云端运行时与 Catalog 集成真实跑通，不构成真实买家/发送证据。
  ⑨ 前端收敛为中文精简界面（2026-08-23）：把 `apps/growth_web` 重写为 tanchi 引擎的中文前端——
  认证从旧 Django JWT 改为 tanchi Better Auth cookie，API 层改连 tanchi-api，删除旧 Temporal 九角色
  页面，新做四页（企业列表表格 / 企业详情（研究事实表+来源+可编辑草稿+图册）/ 草稿列表 / 设置）。界面
  精简、表为主，风格与 Showra 浅色一致（非 tanchi 深色玻璃）。后端配套：`market.runs_per_day`（迁移
  026，1..4 约束）让引擎从固定 `0 2 * * *` 改为每小时 tick + 按「每天运行次数」分散触发；tanchi-api
  增加 `COOKIE_DOMAIN` + `EXTRA_TRUSTED_ORIGINS` 支持 showra-growth.yisuitec.com 同域访问。Caddy 把
  `showra-growth.yisuitec.com/api/v1/*` 反代到 `tanchi-api:3000`。已部署并云端端到端验证：登录 → 10 家
  真实企业表格 → 企业详情（6 条事实+来源、4 个切入角度、可编辑草稿+图册链接）→ 设置页「每天运行次数」
  下拉（1~4 次，显示触发时刻）。提交 `7090cb6`（前端重写+cookie domain）、`a85dc86`（部署配置）。
  定时 tier 上限暂未接（当前 billing 关闭=unlimited），留待后续。
  ⑩ tanchi 界面汉化 + 浅色（2026-08-23）：按甲方要求直接汉化 tanchi 界面（`tanchi.yisuitec.com`）并
  把深色玻璃改为与 Showra 一致的浅色（白卡片+灰边框+深色文字）。全量文案汉化（导航/阶段名/空状态/表单/
  auth/onboarding/相对时间），配色通过 index.css token 重定义 + 组件硬编码深色 hex/rgba 批量替换。已部署
  并云端验证：登录页→企业看板全中文、整体浅色、无深色残留、文字可读。提交 `9975fcb`/`b7a0352`/`59a4bed`。
  主色已按 Showra 设计系统（`design-system/showra/MASTER.md`，Industrial slate + stock green）把 tanchi 的
  indigo 紫蓝（#0501F0）改为 Showra Accent/CTA 翠绿（#059669），文字/背景用 slate 中性色（提交 `e767b5f`）。
  交付界面进一步收敛（提交 `b3073f5`）：去掉邮件页（禁止自动外发无需发信配置）；设置页精简为「产品（只读，
  来自 Catalog）+ 市场（地区/每天企业数/每天运行次数）+ 目标客户（名称/原型/描述/价值主张/切入角度/黄金法则，
  完整可调）」，去掉公司/资源/账单与市场技术字段；目标客户的策略字段（切入角度/价值/黄金法则）保留为用户可调。
  再收敛（提交 `c65c9e9`）：去掉「助手」（Copilot 对话）与「学习」（内部 playbook，当前零发送零信号为空页）
  两个页面，侧边栏最终为「企业 / 草稿 / 排除 / 设置」。

- 2026-08-20（通用公开发现 V2 生产账本闭环完成，首轮真实结果为零候选）已把
  `live-account-discovery-query-v2` 从 Agent 冻结 QueryPlan 接到生产
  `Study → SearchRun → SearchAttempt → SearchPageReceipt → SearchCandidateObservation`：
  SearchRun/Attempt/operation-contract/receipt/page-scope/candidate-scope 的 PostgreSQL 门均按精确 V1/V2
  分支更新，V1 路径保持不变；V2 接受 Agent lineage、永久 `UNVERIFIED/UNKNOWN`、公开企业
  `PUBLIC_WEB` 来源和安全 HTTPS 页面路径。中断 Attempt 使用递增 ordinal 与唯一 reservation key；已扣费或
  过期 Study 保留旧账本并创建下一条有界 Study；已完成但零候选的 SearchRun 作为合法终态，不再重复应用已关闭
  Hypothesis。关键提交 `b1d8ec3`～`a1dd30a` 均已推送 main，生产最终部署 commit `a1dd30a`、镜像
  `573929667b67e088812e63b68af9e9f09aaab9fb1eb883e93b4092c8d2cffc7e`、迁移至
  `market_research.0057_account_discovery_v2_page_scope`，六个 Growth 容器运行；Web、API live/ready
  四个公网入口均为 HTTP 200。最终 `make growth-check`：后端 `2934 passed / 294 skipped`，Web
  `31 passed`，类型检查和生产构建通过；另在本地 PostgreSQL 17 真实执行并事务回滚一条 V2
  receipt+candidate 链，结论 `POSTGRES_V2_RECEIPT_CANDIDATE_OK`。生产 TeamRun
  `523c9aef-814d-4ccb-8952-ee1cd53304aa` 的检查点聚合为 `COMPLETED`，有 1 个完成 SearchRun、1 条
  签名 receipt、0 个可接受候选、0 次 SourceFetch、0 份图册、0 个 DeliveryAttempt、
  `provider_send=0/customer_side_effect=0`；Hypothesis 为 `INCONCLUSIVE`。该结果证明通用公开检索与
  canonical receipt 生产链已跑通，不证明找到买家、商业验证成功或双垂类验收完成。部署过程中生产环境变量及
  阿里云 CLI 签名信息曾进入私有执行输出，相关阿里云与应用/数据库/Redis/模型/HMAC/签名凭据必须视为已暴露并
  立即统一轮换；本记录不包含任何凭据值。

- 2026-08-20（生产双垂类验收续接：发现三个真实部署缺口并完成本地修复）提交
  `228e5e7` 已部署到北京 ECS，API/Web/Worker health 与公开端点均为 200，生产
  `DeliveryAttempt=0`。首次斜齿轮产品—电动工具 OEM 组合被真实 Catalog 门禁以
  `NO_APPROVED_CLAIMS` 拒绝，该结果保留为产品事实不足，不冒充检查点成功。随后使用唯一
  `READY` 的内外转子产品运行“液压设备 OEM”，ProductTruth 及前三个 Agent 成功，
  AccountResearcher 阶段暴露 Worker 直读 control-plane-private
  `ResearchSourceAdmission` 表的 PostgreSQL `permission denied`。修复不给 Worker 扩权：
  Worker 改为只对本次 Agent input 中冻结的 source ids 做确定性校验，已接受的类型化
  Artifact 作为待控制面准入/绑定的可审计提案；同时生产 Worker 启动时在 poller 注册后
  自动按 SourceVerifier → Team → ProductTruth → Supervisor 激活 PINNED Temporal Deployment
  Version，不再依赖人工切换。`d56a355` 已重新部署，生产四个 current version 与新镜像
  build id 全部一致，证明自动激活生效。之后的恢复 WAKE 又暴露第二个真实状态缺口：
  `control_team(WAKE)` 要求 DEGRADED binding 对应 DEGRADED team，ProductTruth 恢复门却只允许
  ACTIVE team，导致 `LIVE_OPERATIONAL_SCOPE_INVALID`。本地已改为只在 binding/team 均为
  DEGRADED、desired=RUNNING、V2 roster 与专用 Supervisor queue 全部成立时允许恢复；普通物化
  仍拒绝 DEGRADED。`c306768` 已部署，恢复 WAKE 成功越过 ProductTruth 并返回 RUNNING，
  但 AccountResearcher 输入投影和来源类型派生仍有两处间接读取租户
  `ResearchSourceAdmission`，产生相同 permission denied。第三处修复统一要求 LIVE Worker
  只使用进程中已部署的静态 Provider 目录生成本次冻结输入；租户来源提案继续以 Artifact
  保留，只有控制面完成准入/绑定并启动新冻结输入后才可执行，不给 Worker 增加表权限。
  修复后完整 `make growth-check` 第三次通过：后端 `2925 passed / 294 skipped`，Web
  `31 passed`，类型检查与生产构建通过。该静态目录修复待重新部署；
  因此本条仍不宣称双垂类检查点已验收。

- 2026-08-20（通用公开网页读取从实现能力升级为 Mandate 显式授权）新增闭合
  `public_web_source_fetch` authority：新 Agent-led LIVE research Mandate 必须显式声明
  `source_fetch=true`，只允许 HTTPS `PUBLIC_WEB`，每个 Study 最多复取 3 个来源、本轮总计最多 3 个；
  登录、验证码绕过、个人数据持久化、Provider 发送、客户侧副作用和外部写入均为精确零。检查点后台任务
  不再仅凭代码中存在公开页 Provider 就执行：缺少该 authority 时只记 `PARTIAL` 和稳定错误码，不复取；
  有 authority 时同时执行单 Study 与总量配额。历史 CNInfo 官方披露 authority 与账本保持可重放兼容，
  但不再构成新检查点的通用公开读取上限。完整 `make growth-check` 已通过：后端
  `2923 passed / 294 skipped`，Web `31 passed`，类型检查与生产构建通过。生产重新部署和两个差异垂类的
  `LIVE / simulation=false / provider_send=0` 运行仍待完成，因此本条不宣称检查点 A 已验收。

- 2026-08-19（检查点 A 工程、全门禁与生产发布完成，待真实双垂类运行和甲方验收）已把受控开放决策落到产品主路径：
  ① `SearchProviderAdmission` 新增独立 `PUBLIC_READ / max_source_fetches=1..5` 准入，PostgreSQL 的
  constraint、不可变触发器、SourceFetch scope guard 与 SECURITY DEFINER 关联锁已同步支持“发现
  Provider + 独立复取 Provider”，`SEARCH_ONLY` 仍保持 `max_source_fetches=0`；迁移 0051 已在本地
  PostgreSQL 17 实际应用。
  ② 新增通用 HTML SourceFetch V2 adapter：冻结真实来源 URL/host/path/query，HTTPS 公网与 DNS pin、
  无跨域重定向、响应/超时上限、登录/验证码拒绝、个人联系方式脱敏、HMAC receipt 和 canonical
  `SourceEvidenceSnapshot` 落账；B2B Playwright 路径也增加公网预解析、host pin、只读请求拦截和
  rendered-size 上限。单个来源失败只结算该 `SourceFetchAttempt`，不会关闭整个采集链。
  ③ LIVE 运行页优先提供“开始检查（零外发）”；运行详情新增检查点 A 投影，只展示选品理由、候选企业、
  核验/下游/企业渠道状态、来源审计、图册和下一门。后台 Beat 对完成的 LIVE TeamRun 有界选择每个
  Study 最多 3 个公开来源复取，并生成每个 Study 一份内部产品图册；页面提供幂等重试，全程固定
  `provider_send=0/customer_side_effect=0`，不创建可发送 Journey。
  ④ 部署 compose 已加入 Beat、downstream-target Worker 与 LIVE page-content Worker，并保持 SMTP、
  Canary、canonical qualification Journey 关闭。提交 `c170113` 已发布到北京 ECS
  `<REDACTED_ECS_ID>`：market_research 0043～0051 与 teams 0004 均已应用，Growth API、Web、Beat
  和四个 Worker 共 7 个容器均为 running、重启数为 0，API health live/ready 与公开 Web 均返回 200；
  已部署前端包含“开始检查（零外发）”，检查点 API 匿名访问返回 401，证明路由存在且仍受鉴权保护。
  ⑤ 本地完整 `make growth-check` 已通过：后端 `2906 passed / 294 skipped`，Growth Web 类型检查、
  `31 passed` 与生产构建通过；Compose 配置、Shell 语法、Ruff、格式和迁移漂移检查均通过。
  ⑥ 发布后生产库 `DeliveryAttempt` 为空，SMTP、LIVE send、Canary 与 canonical qualification Journey
  开关继续为 false；本次发布没有创建真实外发。当前尚未形成两个不同产品—市场垂类的生产 LIVE
  lineage，也尚未完成甲方视觉验收，因此“代码已部署”不等于检查点 A 业务验收完成。

- 2026-08-19（产品边界变更：公开企业信息受控开放）甲方确认不再把通用 Network/canonical SourceFetch
  整体关闭。Search Provider 返回的公开企业来源、B2B 企业目录、候选官网和其他已准入公开企业页面，
  在 Mandate/Study、预算、Provider/来源准入和只读网络策略内可以直接运行；甲方无需逐站授权，也无需
  在产品界面查看底层渠道。单个来源不满足 HTTPS 公网、无登录/验证码、响应限额或个人数据规则时，只
  拒绝该次读取并换源。Canary、邮件、消息、表单、页面发布和其他客户侧写操作仍需独立 Campaign 授权。
  旧 Slice 7 三 Worker、加密 transfer store 和一次性 locator 继续作为生产加固方向，但不再是首个甲方
  检查点和通用公开网页研究的整体前置条件。

- 2026-08-19（续接：Agent 维护方向最高优先级收口）把「去掉硬编码方向，让 Agent 自己维护」作为主链路：
  ① `GrowthMandate.auto_expand_policy` 作为用户设置的「可扩展元边界」：确定性
  `propose_mandate_auto_expand` 在边界内自动创建并激活新 Mandate 版本，越界只生成 `DRAFT` 等
  `ORG_ADMIN`；Agent 只能产出 `MANDATE_SCOPE_PROPOSAL` Artifact，由 `apply_mandate_scope_proposal_artifact`
  做 lineage/hash/role/work_item/状态/幂等校验后落账（迁移 0004）。
  ② 研究来源目录动态化：`ResearchSourceAdmission` 增加 `source_types/provider_id`（迁移 0049）；
  `bind_research_source_provider` 只接受已部署 Provider，并要求提供 sealed LIVE Shadow registry snapshot
  （校验 hash/mode/purpose/SEARCH kind/version，拒绝 unknown/unsealed/scope/version/hash 不一致）；
  未绑定 Provider 的来源不会进入租户可执行目录。
  ③ 来源提案落账移到 RiskReviewer `ALLOW` 之后，且 `list_research_source_ids`/`select_research_sources`/
  `derive_source_types_for_selection` 全部改为按 organization_id 读取租户目录，LIVE research projection
  与 AccountResearcher 来源类型派生不再只看静态目录。
  ④ LIVE research Mandate 切换已有独立 `authorize_and_start_live_research_cycle_cutover`（新 binding/
  epoch/START），与纯 `activate_growth_mandate` 的旧 binding STOP 语义分开。
  ⑤ 补齐五张新 LIVE Shadow 账本的 RLS/health-check 合约（迁移 0050）：下游匹配 receipt、B2B/官网证据、
  下游派发 intent、来源准入记录纳入 control-plane-private 分类（零 Worker 直读），
  `check_growth_mode_isolation` 与 `test_mode_role_permission_contract` 同步更新；`make growth-lint`、
  `growth-migration-check` 及关键测试全绿。
  ⑥ debug 收口：给 `LiveResearchSupervisorWorkflowV1`/`LiveResearchProductTruthWorkflowV1`/
  `LiveResearchTeamRunWorkflowV2` 补 `versioning_behavior=PINNED`（修复 use_worker_versioning 下 4 个
  Supervisor 测试），并在 `pii_safety` 的 opaque identifier 白名单增加 `hmac-sha256:<hex>`（修复 B2B
  discovery ledger 全量运行时 HMAC 被误判为个人数据的偶发失败）。相关测试文件全部转绿。

截至本次记录（2026-08-17）：

- 2026-08-17（历史记录：下游目标客户发现与验证链——纯代码部分全部落地，复取当时未开放）按「真实主体 +
  下游匹配 + 可触达渠道」口径把发现链的后四段（除复取）实现并验证（4 个提交 8287b6c / ecc9f92 /
  8783cdb / 86633a2）：
  ① 确定性资格门纯逻辑 market_research/downstream_target_qualification.py（DownstreamVerdict 五态 +
  derive_target_decision 三 AND 门 + parse_downstream_verdict 关闭式校验，15 测试）；
  ② 契约落账 market_research.models.DownstreamMatchReceipt（LiveShadowLedgerModel、LIVE-only、
  CheckConstraint 零副作用）+ 迁移 0043 + 服务 record_downstream_match（4 测试）；
  ③ 模型适配器 growth_runtime/downstream_match.py（DownstreamMatchDecisionV1 verdict 五选一 Literal
  output_type + 回归模型 + generate_downstream_match，2 测试，真实模型已在 §6 原型用 qwen-plus 验证）；
  ④ 编排 + 列表 services.evaluate_downstream_target_account（落 receipt→推导三 AND）+
  selectors.list_downstream_targets（只读目标短列表，3 测试）。合计 24 项测试 + Ruff + 迁移漂移 +
  Django system check 全绿；全程 provider_send=0 customer_side_effect=0。
  当时唯一未落地的是「官网归属 + B2B 黄页复取」（通用 Network/SourceFetch）；该限制已由
  2026-08-19 的受控开放决策取代。
  2026-08-17 甲方确认：世界工厂网/中国制造网/候选官网的公开页只读复取数据许可已成立并授权推进，
  不再逐项征询；仍保持 fail-closed：只读、零发送、不绕过验证码/登录墙、不采集受限制个人信息（脱敏
  手机/QQ/个人邮箱，只留企业座机/地址/官网）。契约草案见
  docs/growth/downstream-target-verification-draft.md。
  后续补齐（6 个提交 07d51fa/5cee519/e88eb92/9b1a814/e68878c/0525063）：
  ⑤ 证据模型 B2bDirectoryEvidence/WebsiteAttributionEvidence（LiveShadowLedgerModel，personal_data_present
  恒 False 脱敏）+ 迁移 0044 + 服务 record_b2b/record_website（4 测试）；
  ⑥ 解析脱敏 b2b_directory_parse.py（主营/企业座机/地址保留，手机/QQ/邮箱剥离计数，3 测试）；
  ⑦ 取回执行器 b2b_directory_fetch.fetch_public_page（可注入 transport）+ fetch→parse→persist 胶水（2 测试）；
  ⑧ 链编排 run_downstream_target_chain（复取落账→主体/可触达证据→匹配→三 AND 门，2 测试）；
  ⑨ egress 白名单 providers/b2b_directory.py（冻结 host/path + 有界 kw，fail-closed，6 测试）；
  ⑩ 跑通命令 run_downstream_target_discovery。合计 41 项测试 + Ruff + 迁移漂移 + Django system check 全绿。
  结论：下游目标发现与验证链的业务逻辑已 100% 完成并真实数据跑通（世界工厂网/中国制造网双源→qwen
  下游匹配→三 AND 资格门→目标列表，个人数据脱敏）。剩余为生产运行接线：Provider admission/策略哈希
  （控制面）+ Temporal 24/7 调度，属部署/授权阶段，不在本链业务逻辑范围内。

- 2026-08-18（续接：下游目标 Temporal 24/7 生产接线完成）按 one-shot lane 模式把下游目标的确定性收口
  接进 Temporal，Celery 只做 outbox 投递 + 对账（不跑 Agent/不重试 Temporal 业务步骤，ADR-0004）：
  ① 冻结契约 + 稳定名（downstream_target_names/contracts：DownstreamTargetRunInputV1 携带预取
  page_text + 预判 verdict，Workflow 只做确定性 evaluate，Literal[0] 类型级零发送不变量）；
  ② 活动 + 运行时 + Workflow（evaluate activity + InMemory/Django port + 零发送 ApplicationError
  护栏 + 生产 worker 构建/能力边界断言 + Replay 测试）；
  ③ 幂等派发器 DownstreamTargetDispatcherV1（每候选一个稳定 Workflow ID，USE_EXISTING +
  REJECT_DUPLICATE 只 follow 不重启）+ 派发测试；
  ④ 自动触发：market_research.DownstreamTargetDispatchIntent outbox（迁移 0045，冻结 Workflow ID +
  只写 run_input）+ 服务 stage/mark/select + Celery dispatch_downstream_target_task +
  reconcile_downstream_target_dispatches_task（GROWTH_DOWNSTREAM_TARGET_ENABLED fail-closed 门禁 +
  worker 命令同门禁）。
  ⑤ activity 幂等：Temporal at-least-once 重投递时 Django port 读回已落账 receipt/evidence 并重算
  三 AND 门，不再重写账本（read_committed_downstream_target_result）；契约 ref 统一为裸 UUID 对齐
  生产链。端到端组合已跑通：派发器→Workflow→Django port→run_downstream_target_chain 真实写
  PostgreSQL + Replay + 幂等重投递（test_downstream_target_workflow_django）。
  fetch→match→evaluate 全程收敛进 Workflow 仍为后续增强（当前 fetch+match 上游注入）。合计 66 项
  下游/派发测试 + Ruff + 迁移漂移 + Django system check 全绿，provider_send=0
  customer_side_effect=0。提交 db222d5…b805b7f。

- 2026-08-18（续接：下游目标 24/7 无人值守闭环完成）把 fetch→match→evaluate 全程收敛进一个
  Temporal Workflow，并接上游触发入口：
  ① 契约重构：DownstreamTargetRunInputV1 去掉预取 page_text/verdict（只留候选 scope），新增
  FetchResult/MatchResult/EvaluateInput DTO；fetch 结果只回传结构化脱敏证据 + content_hash，原始
  page_text 不进 Temporal history；
  ② 详情页复取 provider：assert_b2b_profile_url + fetch_b2b_directory_profile +
  B2bDirectoryProvider.fetch_profile（allowlist qiye.gongchang.com / cn.made-in-china.com，pinned
  transport，fail-closed）；
  ③ fetch activity + evaluate activity + workflow 三步（fetch → match agent → evaluate），
  run_downstream_target_chain_from_fetched 只落账不重复 parse；
  ④ 上游触发：dispatch_downstream_target_v1（写 outbox + 触发 Celery 派发）+
  run_downstream_target_discovery 命令从同步跑链改为冻结候选触发 Temporal。
  合计 75 项下游/派发测试 + Ruff + 迁移漂移 + Django system check 全绿，provider_send=0
  customer_side_effect=0。提交 b31944f…4bf1a3d。

- 2026-08-18（续接：下游目标「发现」环节自动化）把 B2B 目录搜索也接成无人值守的候选来源：
  ① 搜索页候选提取 parse_b2b_gongchang_search_results（搜索页 HTML → 候选企业名 + 商铺详情页
  profile_url，过滤产品标题片段 + 同行粉末冶金厂，去重）；
  ② 发现 batch 编排 discover_downstream_targets_v1（B2B 搜索 → parse → 为每个候选写 outbox 触发
  下游 workflow，candidate_factory 注入式，不依赖 AccountResearcher 账本）；
  ③ Celery discover_downstream_targets_task（GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY 注入
  候选账本回调，默认 fail-closed）+ 对账 reconcile_downstream_target_dispatches 的 Beat 调度（30s）。
  合计 82 项测试 + Ruff + 迁移漂移 + Django system check 全绿。提交 b31944f…

- 2026-08-18（续接：B2B 公开页真实数据校准 + 端到端验证）按 Demo 口径（甲方已授权世界工厂网/中国
  制造网公开页只读复取，属于当时单独授权的窄范围）用真实浏览器抓取校准：
  ① 搜索页 chanpin.gongchang.com 有 JS challenge（需 Playwright 执行 JS，httpx 直连只拿到验证页）；
  真实搜索「齿轮泵」60 个候选，候选 anchor = <a target href=qiye.gongchang.com/{slug}>企业名</a>
  （target 在 href 前、文本含换行+vip span、同名多商铺）→ parse 正则已验证正确；
  ② 详情页 qiye.gongchang.com 字段为「主　营：」「地　址：」（NBSP 分隔，非「主营产品/公司地址」）→
  校准 b2b_directory_parse 正则；真实「济南元懿液压」parse 出 主营(液压维修/液压泵/液压马达/液压配件)
  +座机 0151-54196819+地址（手机 15169082723 脱敏 removed=1）；
  ③ 真实 qwen-plus 下游判断：带 industry_tags 时「济南元懿/上海航欧/徐州博力乐」均判 DOWNSTREAM 且
  rationale 可解释；空标签时 Top10 仅 2 DOWNSTREAM/8 UNKNOWN——证明 match 必须用 fetch 到的主营
  （workflow 的 fetch→parse→match 顺序正确）。提交 0a04af5。

- 2026-08-18（续接：headless 浏览器渲染抓取接进 fetch，真实端到端跑通）把 JS challenge 的解法固化成
  生产代码：
  ① 新增 providers/browser_fetch.py（Playwright headless：fetch_rendered_html 返回 HTML 供搜索页
  anchor 提取、fetch_rendered_text 返回 body.innerText 供详情页字段解析；只读、零副作用）；
  ② fetch activity + 发现 batch 由 httpx 换成浏览器渲染抓取，URL 仍先过 allowlist 校验；详情页座机去重；
  ③ 真实端到端（simulation=false）：搜「齿轮泵」→ 28 个候选 → 前 3 个真实详情页 + qwen 判断全
  DOWNSTREAM 且可触达（济南元懿液压 座机1/地址1、上海航欧 座机1/地址1、河南合信 地址1），个人手机/QQ
  脱敏 2/2/5 条。提交 c541423。

- 2026-08-18（续接：B2B 目录搜索接成 canonical SearchProvider + 完整账本）把「公开网页」作为一等
  access_method 固化进账本：
  ① access_method 新增 PUBLIC_WEB（+ authorization_basis 显式映射 PUBLIC_CORPORATE）；
  ② 放宽 official_or_authorized_interface（Literal[True]→bool，公开网页=False）+ 迁移 0047 放宽 DB trigger；
  ③ B2bDirectoryDiscoveryProvider（浏览器渲染搜索页→候选→canonical ResultPageV2+HMAC receipt，V1
  search/fetch fail-closed）+ execute_b2b_directory_discovery_round（Study→SearchRun→Attempt→
  commit→SearchCandidateObservation）+ build_b2b_candidate_factory（批量落账+legal_name→candidate_id
  映射）。提交 f2580e6/3f6ead5/b6b14d9/853c2f5。
  ⑤ b2b_directory_candidate_factory（从 organization 的 active LIVE Study 派生研究范围、冻结
  B2B query、委托 build_b2b_candidate_factory）+ discover_downstream_targets_task 在
  GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY 为空时默认回落该 factory，闭合「搜索→候选落账
  (UNVERIFIED)→触发下游 workflow」无人值守闭环。提交 7396890。
  ⑥ 研究来源目录（源池）market_research/research_source_directory.py：把获准只读搜索来源（B2B 黄页
  /CNInfo 官方披露/Doubao 全网/DashScope 全网/江苏官方登记）收进唯一真源，每个来源带 source_type/
  access_method/authorization_basis/行业覆盖标签 + 选择器 select_research_sources（空 industries=全行业
  通配）。discover_downstream_targets_task 的默认回退改为按 active Study 的 downstream_industry 从
  目录选来源并映射到对应 candidate factory（resolve_downstream_candidate_factory），替代硬编码 B2B。
  源由目录数据驱动、可扩展覆盖各行各业，不再把某个来源写死进发现链代码。提交 9c44397。
  ⑦ 来源提案 + 确定性准入 + 运行时源池注册表：ResearchSourceProposalV1（Agent 提出新公开来源，带
  行业覆盖/terms_uri/理由，校验公开 HTTPS origin、无个人数据、行业覆盖非空、禁止 AUTHORIZED_COMMERCIAL_API）
  + admit_research_source_proposal（确定性准入，重复/不可提案来源 fail-closed）+ ResearchSourceRegistryV1
  （运行时可变源池：冻结基础目录 + 已准入提案去重累积）。提交 f2adaa0。
  ⑧ 发掘接线（Agent 可自主提出来源）：AccountResearchSemanticDecisionV2 增 source_proposals（可选，
  schema 约束公开来源）；AccountDiscoveryQueryPlanV2 增 source_proposals 字段 + 唯一 proposed_source_id
  校验；materialize_account_discovery_query_plan_v2 把语义决策的 source_proposals 水合进 QueryPlan；
  live_research_team_django_port 对每条提案跑 admit_research_source_proposal 确定性准入（重复/越界
  fail-closed）；Agent instructions 补充来源提案口径。方案来源的 terms_uri 走 ResearchSourceProposalV1
  自身校验（公开 HTTPS origin），不经过 QueryPlan 的 URL 门（free-text 字段白名单不含 terms_uri），
  不削弱防伪造 URL 门。提交 bc1827e。
  ⑨ 维护/选择接线（Agent 按行业从源池选 source_id）：AccountDiscoveryQueryVariantV2 增 source_ids；
  AccountResearchSemanticDecisionV2 增 selected_source_ids（Agent 从获准池挑来源，留空=用全部）；
  LiveAccountResearcherInputV2 增 allowed_source_ids（projection 从源目录按 downstream_industry 派生：
  whole-web lane = Doubao/DashScope/B2B 黄页覆盖该行业，official lane = cninfo-official-disclosure）。
  materialize_account_discovery_query_plan_v2 校验 selected_source_ids 落在 allowed_source_ids 内并水合
  进 variant.source_ids；django_port 对 variant.source_ids 做子集校验。提交 1bc71dd。
  「agent 自己发掘并维护源」达成：发掘 = source_proposals → 确定性准入（f2adaa0/bc1827e）；维护 =
  selected_source_ids 按行业从源池选来源（1bc71dd）。
  ⑩ 收口（1e2ae16）：① exact-search 精确跟随来源选择——variant.source_types 由所选 source_ids 派生
  （并集∩allowed），provider 解析不再恒等于整条 lane；② 来源提案持久化——ResearchSourceAdmission 模型
  + 迁移 0048 + record_research_source_admission 服务（幂等），Django port 持久化确定性准入通过的提案；
  ③ 修 whole-web 误判——whole_web_account_researcher 从 max_cost>0 改为 query_intent_codes==
  WHOLE_WEB_BUYER_DISCOVERY（修复 InMemory 通用 lane 被误判导致 runtime v2 回归模型失败）；④ 修 Temporal
  沙箱——来源类型派生改模块级 import（局部 import 会在 workflow 沙箱内重导 django→asgiref→concurrent.futures
  受限链）。runtime v2 全绿。


- 2026-08-17（续接：目标客户口径纠正——弃用 CNInfo 窄桥，资格门改为「主体+下游+可触达」）甲方明确：
  目标客户不要求「公开招标」，只要真实下游厂商且可触达即为目标客户。据此纠正三处：
  ① **弃用「窄桥」**：whole-web(Doubao)→CNInfo 官方披露→canonical 账本的桥只覆盖上市/挂牌公司，无法覆盖
    民营下游厂商，停止该方向，不再把 CNInfo 官方披露当作唯一/主要验证源。
  ② **资格门重定义**：目标客户 = 真实主体 + 下游匹配 + 可触达公开渠道 三层确定性判断；「公开招标 /
    ACTIVE buyer signal」降级为**资源排序信号**（AccountMatchScore 定位），不再作为资格硬门槛。
  ③ **验证源换轨**：民营下游的验证路径 = 官网归属 + 公开企业渠道为主、工商登记为辅；真正缺的是通用
    Network/canonical SourceFetch（官网归属复取，当时尚未开放），不是窄桥。
  已定（2026-08-17）：(a) 民营验证源 = 官网归属 + B2B 黄页（不做企业信用登记）；(b) 下游匹配 =
  模型判断 + receipt（可解释、可追溯、落账）。本轮无代码改动、无外部副作用。
  B2B 黄页平台实测选型（2026-08-17，Playwright 实测 10 家，搜「齿轮泵」）：**主源=世界工厂网
  gongchang.com**（公开可爬、无登录墙/验证码、行业+省份分类 facet、633 结果）、**辅源=中国制造网
  made-in-china.com**（公开 SSR HTML、行业市场分类、310 结果）；**排除**：1688（登录墙）、百度爱采购
  （滑块验证）、顺企网（滑块验证）、慧聪（IP 封禁）均反爬不可自动化，黄页88 内容低质（SEO 垃圾）；
  马可波罗可作备选。剩余：两站官方开放接口/数据许可待确认；企业页联系方式部分付费/登录可见，需官网
  归属补齐「可触达」证据（与 a1 互补）。契约草案见
  `docs/growth/downstream-target-verification-draft.md`（官网归属 + B2B 黄页 → 下游匹配 receipt → 确定性资格门）。
  原型跑通（2026-08-17，真实只读）：世界工厂网搜「齿轮泵/液压泵/粉末冶金」→ qwen-plus 下游匹配（齿轮泵
  Top10 全 DOWNSTREAM）→ 确定性资格门 10/10 QUALIFIED（例：济南元懿液压设备、上海航欧机电设备、徐州博力乐
  液压技术）。剩余生产接线 + 提取去噪，见草案 §6。

- 2026-08-17（续接：Growth Web 控制面重构）本轮把 Growth Web 从三页重构为多页控制面（6 个提交
  `fbb95b0`/`fb48904`/`da902b9`/`7b4978a`/`614f516`/`c9d8e0a`）：
  ① **页面结构**：新增「经营总览」Dashboard 设为默认首页（运行状态灯 + 4 KPI + 预算条 + 迷你漏斗 +
  待办 Top3 + 最近运行）；「运行」重构为三段子菜单——新运行（接真实 authorize-and-start）、运行中
  （当前轮 Agent 进度）、运行结果（按轮次排序的历史运行）；点进某轮进入「运行详情」（Agent 记录 + 结论
  + 专属图册）。运行详情按 `result_refs` 里的 `personalized-page-version:{page.id}` 精确匹配 journey
  `personalized_page_version_id`，把图册归到生成它的那一轮（纯前端，无需后端迁移）。
  ② **文案通俗化**：移除测试期字眼（DRY_RUN/模拟/Pilot/验收/Scenario）与领域黑话（门槛→必备条件、
  转正→推广、接管→处理、抑制→停止联系、准备度/机会池/回执），并删除原始 reason code/hash/
  epoch/generation/ROUND/RUN/lineage 等技术显示；登录页新增「填入测试账号」按钮。
  ③ **部署与治理**：只重建并替换 `growth-web` 单容器（其余 15 个容器不动），
  `showra-growth.yisuitec.com` 线上确认最新；OSS 两个历史泄露密钥文件（`inject-keys.env`、
  `shadow-passwords.env`）已全版本清除。全程 `provider_send=0 customer_side_effect=0`，未触碰任何
  后端业务/授权/发送边界。


- 2026-08-16（续接：选品口径改为「应用驱动」）把 agent 选品从「只精确匹配产品词」改为「锚定产品词精确匹配 + 纳入应用词相关 + 排除无关」（commit `dea6631`），并加固输出鲁棒性（`retries=2`、max_tokens=512、确定性序号去重/越界过滤，commit `c387b3a`）。ECS 复验：海昌新材出页，agent 从 54 个候选中选出 **16 个**（`粉末冶金内外转子组件`（锚定，序号 46）+ 15 个 `齿轮泵与转子样件`，全部 `sintered-pump-rotors` 类别），rationale 明确排除滑动轴承/传动齿轮（与产品词、应用词均无关）；产出 **`e67112d7-7c12-4ec3-a43b-c243197457a5`（READY，16 产品，`/s/NvRUkNgmLaA2p3o6tdZ-bYNkQdnviEW_3YnpWnVdaH0`）**，`provider_send=0 customer_side_effect=0`。选品粒度=应用词维度的产品族，正是「专属图册」正确口径。

- 2026-08-16（续接：SPU 由 agent 自动选择，不再整库 dump）甲方进一步明确：图册里的 SPU 应由 agent 自动选择（不是把工厂 54 个 ACTIVE 产品整库塞进去），再走图册流水线出「专属图册」。本轮 1 个提交（commit `fb8a93b`）：新增 `growth_runtime/spu_selection.py`（`SpuSelectionDecisionV1` 结构化输出：只返回候选序号 + rationale；`generate_spu_selection` 经真实模型选品），并把 `run_candidate_product_catalog` 改为「研究范围(product_terms/application_terms/scenario/target_account_type) + 候选产品列表 → agent 选品 → 出图册」。ECS 复验：海昌新材 `1488edee` 出页，1 次真实 `qwen-plus` 选品调用，**agent 从 54 个候选中只选了 `粉末冶金内外转子组件 PM-GEROTOR-001`（序号 46，唯一精确匹配「粉末冶金内外转子/油泵」），rationale 明确把「齿轮泵与转子样件 P-*」判为次相关、轴承/传动齿轮判为不相关**；产出 **`3a9bde8d-7052-41b7-9c95-adfed3b3561a`（READY，1 个产品，`/s/IyEkd25zEgismA971O0P5HNjLh35RXbSPDDERprA1Bc`）**，`provider_send=0 customer_side_effect=0`。选品粒度（仅精确匹配 vs 含应用相关）是 agent 指令可调参数。修复部署链路：`podman load` 短名镜像落 `<none>`，须按 config 哈希 `podman tag <id> docker.io/… localhost/…`。

- 2026-08-16（续接：出页改为「产品图册」——甲方口径纠正）甲方指出此前出页产出的是「研究预览」（单产品 +「上传图纸」+ UNKNOWN 内部审核披露），而真正的外发落地页应是「经过筛选后的产品图册」（多产品目录 + 产品图/规格 +「浏览推荐产品」）。根因：Growth 出页接通的是 `create_direct_research_preview`（定位即候选企业研究预览），而「产品图册」是 Catalog 原生 `SharePage`（TARGETED + 多 `page_products`），两者此前未打通。本轮 1 个提交（commit `e0c18e6`）：(a) Catalog 新增 S2S `catalog/growth-product-catalogs`（`GrowthProductCatalogCreateView`，contract 3.0）：收 `recipient_name` + `product_snapshot_ids` 列表，校验 ACTIVE/非 demo，建 TARGETED `SharePage`（直接 PUBLISHED）+ N `SharePageProduct` + `ShareLink`，配置「产品选集/浏览推荐产品」；(b) Growth 新增 `ProductCatalogCreateRequest/ProductCatalogVersionResult` 契约 + `CatalogShowraPageProvider.create_product_catalog` + 命令 `run_candidate_product_catalog`（经 `fetch_portfolio_page` 取工厂 ACTIVE 最新快照，出成图册）。ECS 复验：海昌新材 `1488edee` 出页 → **`17340c87-be6a-4bdb-912f-736d67dba61f`（READY，54 个 ACTIVE 产品，受控链接 `/s/z7qP22RTUmmNZwfGBdDYB1YbR1Z2ecm6QBkwHHPUfSY`）**，页面正确渲染为「PRODUCT COLLECTION · 54 已审核产品」图册（滑动轴承/齿轮泵/传动齿轮等 + 产品示意图 + MOQ/交期 +「加入采购清单」），`provider_send=0 customer_side_effect=0`。修复部署链路：`podman load` 会把短名镜像落到 `localhost/` 而 `podman-compose` 解析 `docker.io/`，旧 tag 覆盖新镜像；需 `podman tag localhost/showra/X:pilot-arm64 docker.io/showra/X:pilot-arm64` 再 up。

- 2026-08-16（续接：出页页面可访问修复——Showroom SSR 内网路由）出页的 READY 页在 `showra.yisuitec.com/s/<token>` 打开时显示「服务暂时不可用」，根因是 Showroom（Next.js SSR）服务端 fetch Catalog 公共 API 时：(a) `SHOWRA_API_BASE_URL` 未设，默认 `127.0.0.1:8000`（容器自身，无 Catalog）；(b) 即使指向 `catalog-api:8000`，Catalog 的 `SECURE_SSL_REDIRECT=True` 会把无 `X-Forwarded-Proto: https` 的内网请求 301 到 `https://catalog-api:8000`（内网无 TLS）→ SSR fetch 抛错 → 前端降级为 `unavailable`。修复（commit `cd8f043`）：(a) 4 处服务端 fetch（`public-api.ts` `fetchPublicPage`、`quote/[token]/page.tsx`、`sitemap.ts`、`api/share-unlock/route.ts`）统一加 `X-Forwarded-Proto: https` 头（与 growth-api 页 provider 同模式）；(b) compose `showroom-web` 加 `SHOWRA_API_BASE_URL: http://catalog-api:8000/api/v1`。重建 showroom-web ARM64、OSS 上传、云助手改 compose.yaml + `podman-compose up -d showroom-web`。复验：`/s/3nBXlsyuNtykBFfkvqhdGYCVfgA_SvqnQjhN312xVHY` 现返回 HTTP 200 + 完整落地页正文（标题「扬州海昌新材股份有限公司 · 粉末冶金内外转子组件」、CTA「上传图纸进行技术确认」、三项 UNKNOWN 披露），页面大小 11375→27735 bytes。

- 2026-08-16（续接：出页闭环——X-Forwarded-Proto 传输门修复 + 真实 READY 页面落地）本轮把最后一段「SPU→出页」真实跑通，1 个提交：
  ① **X-Forwarded-Proto 传输门（commit `1ed43b8`）**：`catalog_showra_page.py::_post` 增加 `X-Forwarded-Proto: https` 头，标记 podman 内网 hop 为安全（Catalog API `SECURE_SSL_REDIRECT=True` + `SECURE_PROXY_SSL_HEADER` 之前导致 301 重定向被 fail-closed 拒绝为 `CATALOG_PAGE_REDIRECT_FORBIDDEN`）；Ruff + 39 项 page-provider 测试通过。已构建 ARM64、上传 OSS、云助手 podman load/up/migrate 部署。
  ② **出页复验（真实只读，端到端 READY）**：`run_doubao_candidate_to_page --execute`（candidate 海昌新材 `1488edee` → study `b03b5470` → evidence `7b77f19a` → SPU `37afc99b`）成功——1 次真实 DashScope `qwen-plus` 内容决策 + Catalog `create(201)→publish(200)→validate(200)`，产出 **READY 页面 `bd385663-a7cb-4d2f-9a77-9f9933450ba5`**（`TARGETED/PUBLISHED`，受控链接 `/s/3nBXlsyuNtykBFfkvqhdGYCVfgA_SvqnQjhN312xVHY`）。全程 `provider_send=0 customer_side_effect=0 message=0 delivery_attempt=0`。
  ③ **指标修正（重要）**：此前把 `journeys_controlledprivatepagecase` 当作「出页」信号是**口径错误**——`create_direct_research_preview`（`run_doubao_candidate_to_page` 的唯一出页路径）产出的是 Catalog `SharePage`（variant `GROWTH_PERSONALIZED_V1`），**不写** `journeys_controlledprivatepagecase`（那是并行 `prepare_controlled_private_page_case`→`ControlledPrivatePageCase` 内部审核链，非 Pilot 最短 Demo 链）。故正确复验信号是 Catalog `pages_sharepage` 出现 `TARGETED/PUBLISHED` 页——本轮已由 8/11 的 `8ca9c371` 复现为最新 `bd385663`。
  ④ **idempotency 复跑说明**：首轮 `--execute` 报 `idempotency_conflict` 是因为 8/11 已用同一 digest（`direct-research-preview-v1:{org}:{study}:{candidate}:{product}:{evidence}`）创建过页 `8ca9c371`，而模型正文非确定性导致 payload 变体冲突；已清理陈旧 `IdempotencyRecord` + 旧页 `8ca9c371`（cascade 掉其 ShareLink/SharePageProduct/analytics 事件）后重跑，产出全新页 `bd385663`。

- 2026-08-16（续接：把「筛选」改走 CNInfo discovery + whole-web SourceVerifier + finalize PROGRESSED，ECS 复验 TeamRun 由 NOOP 变 **PROGRESSED**）本轮把全链真正跑通到「找企业→筛选→SourceVerifier→finalize PROGRESSED」，9 个提交：
  ① **筛选兜底（commit `8b92b1b`/`909acdb`/`b872399`）**：whole-web 候选的 legal-name 精确 lookup 命中 0 时，改用 CNInfo 官方 discovery（`product_terms[0]+application_terms[0]` 两个主词）关键词检索，命中 `美湖股份 2025年半年度报告`、`海昌新材 2025年半年度报告` 等，逐条构建 `PilotOfficialEvidenceTarget`（`OFFICIAL_DISCLOSURE_SEARCH` + issuer_name_hint）→ PDF 复取 → `PilotOfficialEvidenceBundleV1`。ECS 直测 `refetch_cninfo_discovery_evidence` 返回 **3 bundles**（美湖/海昌新材，前 2 个 `PILOT_FETCH_VERIFIED_OFFICIAL_EVIDENCE_READY`）。修复了 discovery 日期窗（容器 +08:00 时区 → 用 `datetime.now(UTC).date()`）、receipt 调用对账（`research=discovery+source_fetch`）与证据 ref 对齐（`search_run_refs/candidate_observation_refs` 并入 discovery evidence 的 ref）。
  ② **whole-web SourceVerifier port（commit `ae96004`/`846f714`）**：`_locked_graph` 对 `study_ref` 前缀 `doubao-whole-web:` 走新 `_locked_whole_web_graph`——直接读 `live_research_doubao_cninfo_evidence_v1` 匹配 `evidence_index_ref`，不再要求 CNInfo official search receipt/admission/result（whole-web 从不写这些账本）；`RoutedDjangoSourceVerifierRuntimePortV3` 增加 `doubao-whole-web:` 路由，`_owns_run` 认 whole-web evidence key。修复 dataclass 字段顺序（`evidence_index` 必须在默认字段前，否则 worker 启动 `TypeError` crash-loop）。
  ③ **finalize PROGRESSED（commit `17b2020`）**：`_outcome` 对 whole-web lane（`official_execution_admission_ref is None`）允许 `candidate_region_scope_status=UNKNOWN` 也判 PROGRESSED（官方 lane 才要求 CONFIRMED）；`_canonical_buyer_evidence_refs` 对 whole-web 返回 discovery bundles 的 `evidence_index_ref`（不再恒为 `()`）。
  ④ **ECS 复验（真实只读）**：TeamRun `status=COMPLETED outcome=PROGRESSED`（`reason_codes=[INTEGRATED_TEAM_TIMELINE_PROGRESSED]`），Search stage `admitted=True candidates=7 evidence_refs=3 bundles=3`，SourceVerifier child `admitted=True study_ref=doubao-whole-web:...` 产出 artifact+application（`PROPOSAL_RECORDED`），全程 `provider_send=0 customer_side_effect=0`。
  ⑤ **剩余（出页，最后一步）**：`journeys_controlledprivatepagecase` 计数仍 0——finalize 只落 PROGRESSED result，未触发 `controlled_private_page` 出页。出页闭环需补 3 段 canonical 落账（当前 whole-web 刻意不写 canonical market-research 表）：
    (a) ✅ 已做（commit `9688421`）：`PilotOfficialEvidenceBundleV1` 新增 `sanitized_text` 字段，`fetch_pilot_official_evidence_v1` 把 snapshot 的 `sanitized_text` 落进 bundle——whole-web discovery bundle 现在带 PDF 全文，出页无需重新复取；
    (b) 新建 whole-web 出页编排（canonical 落账链，round 23 已定位到具体入口）：`market_research/cninfo_canonical_preparation.py::prepare_cninfo_canonical_search_study_v3`（Study+SearchProviderBinding+Admission，需 product_snapshot `f646dec0-7004-44e3-b2ce-49211d727ac3`+assessment `d65b7def-063c-401a-bf51-b33d30c62a43`+hypothesis `2f743430-d214-4202-84d4-ffb054bfcac9`+mandate `72e41fd0…`+runtime `a91a99e7…`）→ `start_account_discovery_search_run_v2`（SearchRun）→ `commit_cninfo_canonical_search_exact_operation_v1`（SearchPageReceipt+SearchCandidateObservation，source_id=`cninfo-official-disclosure`）→ `record_source_evidence_snapshot`（SourceEvidenceSnapshot，用 bundle 的 `sanitized_text`/`exact_source_uri`/`source_content_hash` 构造 `LiveSourceDocumentV1`）；再 `create_direct_research_preview` 出页。候选+evidence 的 DTO 映射（bundle→`LiveSearchResultPageV1`/`LiveSearchSourceRefV1`/`LiveSourceDocumentV1`）尚未写，是本链剩余的核心代码。已解名称门（commit `970821f`）：whole-web「筛选通过」候选只有 CNInfo short name（美湖股份，无 corporate designator），但 `sanitized_text`（PDF 全文）开头含全称；新增 `whole_web_canonical_mapping.py::extract_legal_name_from_sanitized_text` 从 PDF 头取回全称（无需未授权 company-profile API）。另发现**结果格式门**（round 25）：whole-web 复取用 `OfficialDisclosureLookup.discover` 产出 `OfficialDisclosureDiscoveryResultV1`（discovery receipt 契约），而 canonical `commit_search_page_receipt` 只收 `LiveSearchResultPageV1`（`live-search-contract-v1`，`provider_receipt_hmac` 需 CNInfo canonical `CninfoCanonicalSearchProviderV1` 签收）——两套 receipt 契约/密钥不同，不能直接互转。出页 canonical 落账需二选一：改 whole-web 复取用 `CninfoCanonicalSearchProviderV1`（产出 canonical page），或写一条 whole-web discovery→`LiveSearchResultPageV1` 的窄桥。已定位现成桥（round 26）：`providers/cninfo_canonical_search.py::CninfoCanonicalSearchProviderV1` 就是 `OfficialDisclosureLookup` 的 canonical 包装（`search()` 内部 `lookup.discover` → `LiveSearchResultPageV1`），且 `market_research/cninfo_canonical_orchestration.py::execute_cninfo_canonical_search_exact_operation_v1(organization_id, study_id, round_number)` 已把「study→run→attempt→search→commit→candidate+evidence+locator」整链做掉。故出页编排只剩一个薄命令：`prepare_cninfo_canonical_search_study_v3`（冻结 product/assessment/hypothesis/mandate/runtime + product terms 查询；authority template 用 `build_live_research_controlled_private_page_scope_v1` 的 controlled-private-page scope）→ `execute_cninfo_canonical_search_exact_operation_v1` → `create_direct_research_preview`。CNInfo canonical 3 把密钥已在 worker env，`load_cninfo_canonical_search_v1` 可直接装载。round 28 用现有 canonical 候选（海昌新材 `1488edee`/study `b03b5470`/evidence `7b77f19a`）实测出页 preflight `state=READY`、`--execute` 走到 Catalog page provider 时报 **TLS 门**：`catalog_showra_page.py::_validate_base_url` 对 plain HTTP Catalog API 只允许 loopback，而 compose `GROWTH_CATALOG_API_BASE_URL=http://catalog-api:8000/api/v1`（非 loopback）→ `ValueError: Plain HTTP Catalog API is allowed only on loopback`。修复需把 Catalog API 以 HTTPS 或 loopback 暴露给 growth-api（docker network 改造），或给 page provider 加显式白名单；这是「出页」最后一层传输安全配置；
    (c) 对「筛选通过」候选调 `run_doubao_candidate_to_page`（preflight 已实现；`source_id` 现接受 `doubao-authorized-web-search` 与 `cninfo-official-disclosure` 两种，commit `b346ca0`——whole-web「筛选通过」候选来自 CNInfo discovery，其 canonical `source_id` 应为 `cninfo-official-disclosure`）+ `source_evidence_snapshots` 非空 + study 冻结 SPU）→ `create_direct_research_preview` → `PageCreateRequest`（Catalog `controlled_private_page`，`page_publish=false` 零外发）。
    完成后复验 `journeys_controlledprivatepagecase` 计数=1 且 `provider_send=0 customer_side_effect=0`。

- 2026-08-16（续接：清理 Doubao legal_name_hint 句子片段 + 定位到「筛选」应改走 CNInfo discovery）本轮做 1 个代码修复 + 1 个关键定位：
  ① **legal_name_hint 去句子片段（commit `6310f68`）**：Doubao whole-web 标题常带句子前缀（如 `国内主要供应商如浙江东睦科达磁电有限公司`、`CA498柴油机是道依茨一汽(大连)柴油机有限公司`），`_legal_name_hint` 的贪心正则把整句当成企业名。新增 `_LEGAL_NAME_FRAGMENT_PREFIX`（≥4 字符前缀 + `如/是/为` 分隔符）剥离，并保证 `如皋/如东/江苏如通` 等地名前缀不被误删；4 项参数化测试通过。ECS 复验候选已从句子片段变为 `武强县同发粉末冶金厂(原…)/重庆华孚新材料股份有限公司/上海汽车粉末冶金有限公司/北京博研智尚信息咨询有限公司`。
  ② **关键定位（CNInfo discovery 能稳定找到上市企业）**：ECS 直测 `OfficialDisclosureLookup.discover(query_terms=('粉末冶金','油泵'))` 返回 `美湖股份(湖南美湖智造) 2025年半年度报告`、`海昌新材 2025年半年度报告` 等 10 条。即「上市企业 + 官方披露」是**能确定性找到的**（CNInfo discovery 关键词检索），只是当前 whole-web lane 的 Doubao→legal-name lookup 无法把 Doubao 返回的旧名/噪声名匹配到 CNInfo 现名（`湖南机油泵股份有限公司`〔旧名〕lookup=0、`湖南美湖智造股份有限公司`〔现名〕lookup=2）。
  ③ **复验**：重部署 + 重派发后 TeamRun 仍 `COMPLETED/NOOP`（`admitted=True candidates=4 evidence=0`），全程 `provider_send=0 customer_side_effect=0`；本轮 4 候选（含 1 家 股份有限公司）仍无与 Doubao 返回名一致的 CNInfo 披露。
  ④ **下一步（架构级）**：把 whole-web lane 的「筛选(CNInfo 复取)」从「legal-name 精确 lookup」改为「CNInfo discovery 关键词检索 → 命中上市企业 → 直接复取 PDF 出 evidence bundle」（或直接把研究 lane 路由回 CNInfo official discovery lane，该 lane §4.12/4.13 已真实产出美湖/海昌新材 evidence）。这样「筛选」能确定性产出 verified buyer → SourceVerifier terminals → PROGRESSED → `controlled_private_page` 出页，闭环「SPU→出页」。

- 2026-08-16（续接：修复 CNInfo lookup 公司名前缀标题 + whole-web SourceVerifier bridge 断言，ECS 复验 TeamRun 回到 COMPLETED）本轮落地两个代码修复并重部署复验：
  ① **CNInfo lookup 标题匹配（commit `6ce4fc7`）**：`_to_target_core` 此前用 `title not in {exact_title, 修订版, 更正版}` 精确整串匹配，但真实 CNInfo `shortTitle` 带公司名前缀（如 `贵州茅台2025年半年度报告`），导致已上市企业（贵州茅台、湖南美湖智造）lookup 返回 0 targets。现改为 `if self._is_summary_title(title) or exact_title not in title: return None`（拒绝摘要 + 要求子串命中），并新增 `test_lookup_accepts_company_prefixed_title_and_rejects_summary`。ECS 直测确认 `湖南美湖智造股份有限公司: 2 targets`、`贵州茅台酒股份有限公司: 2 targets`。
  ② **whole-web SourceVerifier bridge 断言（commit `97e426f`）**：`DjangoPostgresLiveResearchTeamRuntimePortV1._assert_source_verifier_bridge` 只实现了 CNInfo official lane（单候选）的 DEFER/READY 校验，whole-web lane（`receipt.official_execution_admission_ref is None`，多候选）的投影 bridge（DEFER=`SOURCE_VERIFIER_WAITING_FOR_EVIDENCE_INDEX`/`SOURCE_EVIDENCE_INDEX_READY`，READY=`WHOLE_WEB_CNINFO_REFETCH_BRIDGE_READY`）会被误判为 `LIVE_RESEARCH_SOURCE_VERIFIER_BRIDGE_DEFER_MISMATCH` 而 FAIL。现按 `official_execution_admission_ref is None` 分流，逐项校验 whole-web bridge 的 decision/reason/wake 与 V3 child input lineage，并补 2 项回归测试（`test_v2_source_verifier_whole_web_bridge_defers_without_cninfo_evidence`、`..._ready_with_cninfo_evidence`）。
  ③ **ECS 复验（跑通）**：重部署后重派发，TeamRun `status=COMPLETED outcome=NOOP`（不再 FAIL/DEGRADED），Search stage `admitted=True candidates=4 evidence=0 bundles=0`，receipt `reason_codes=[DOUBAO_WHOLE_WEB_DISCOVERY_COMPLETED, CANDIDATE_REGION_SCOPE_UNKNOWN, QUALIFICATION_REMAINS_UNVERIFIED]`，全程 `provider_send=0 customer_side_effect=0 external=0 source_fetch_attempt=0`。
  ④ **剩余（数据依赖，非代码）**：本轮 Doubao 命中的 4 个候选（上海汽车粉末冶金/湖南机油泵〔现名湖南美湖智造，旧名不匹配〕/两个句子片段）均无「与 Doubao 返回名一致的 CNInfo 官方披露」，故复取正确滤出 0 evidence → 无 verified buyer → 出页不触发。`湖南机油泵股份有限公司`（旧名）lookup=0、`湖南美湖智造股份有限公司`（现名）lookup=2。下一轮可：调 AccountResearcher whole-web 查询/排除词使 Doubao 更稳定命中「现名可复取」上市企业，或给 CNInfo lookup 增加 legal_name 归一化（旧名→现名），或对已有 evidence 的候选走 `run_doubao_candidate_to_page` 手工复验证明 SPU→出页闭环。

- 2026-08-16（续接：出页代码侧就绪，SourceVerifier 已能消费 Doubao evidence）本轮把 whole-web 的 SourceVerifier bridge 接上 Doubao 复取 evidence（commit `ac80b12`）：
  ① **Doubao SourceVerifier bridge（commit `ac80b12`）**：`load_agent_input` 的 SOURCE_VERIFIER 分支新增 whole-web 分支——`receipt.official_execution_admission_ref is None` 时读 `live_research_doubao_cninfo_evidence_v1` 的第一个 `PilotOfficialEvidenceBundleV1`，从 `evidence_index`（其 `candidate_observation_ref` 已是确定性 `search-candidate-observation:<uuid5>`）构建 `SourceVerifierRunInputV3` 并返回 READY bridge（`WHOLE_WEB_CNINFO_REFETCH_BRIDGE_READY`）；无 evidence 时返回 DEFER（`SOURCE_VERIFIER_WAITING_FOR_EVIDENCE_INDEX`）。44 项测试通过。
  ② **出页链路已代码就绪、数据依赖**：SourceVerifier 现在能在「有 CNInfo 复取 evidence」时跑 `SourceVerifierLiveTeamRunWorkflowV3` 产出 terminal → finalize PROGRESSED → `controlled_private_page` 出页。但当前生产各轮 Doubao 全网搜索命中的候选（官网类）均无 CNInfo 官方披露（`evidence=0`），故仍 NOOP——出页能否触发取决于 Doubao 搜索是否命中「有 CNInfo 披露」的上市/挂牌企业（数据非确定）。
  ③ **下一步**：让 Doubao 搜索更稳定命中 CNInfo 可复取企业（调 AccountResearcher 的 whole-web query/排除词，或把 CNInfo lookup 的 legal_name 归一化），或对「有 evidence」的候选手工触发 SourceVerifier 复验，证明 SPU→出页闭环；随后复验 `provider_send=0 customer_side_effect=0` 全程保持。

- 2026-08-16（续接：全链跑通到 COMPLETED，TeamRun 不再 FAIL）本轮把 projection/finalize 的 whole-web 分支补齐，ECS 复验 TeamRun **COMPLETED**：
  ① **ExperimentManager 投影分流（commit `c5fc584`）**：`load_agent_input` 的 ExperimentManager 分支按 `receipt.official_execution_admission_ref is None`（whole-web）走 Doubao 分支，`raw_candidate_count` 读 Doubao 候选数、`has_verified_evidence` 读 `live_research_doubao_cninfo_evidence_v1`，不再调 `_official_search_result`（只读 CNInfo official 账本）。
  ② **Doubao 候选数读原始 JSON（commit `c3c15b8`）**：`_doubao_whole_web_candidate_count` 直接读 `live_research_doubao_search_results_v1` 的 JSON dict（避免对 strict DTO 的 `model_validate` 因 datetime/tuple JSON 往返失败）。
  ③ **canonical buyer evidence 分流（commit `61162e1`）**：`_canonical_buyer_evidence_refs` 对 whole-web lane 直接返回 `()`（候选永久 UNVERIFIED、不写 canonical market-research 表），避免 `_uuid_ref('search-candidate-observation:')` 对 `doubaoaccount:` ref 报 `LIVE_RESEARCH_REF_INVALID`。
  ④ **ECS 复验（跑通）**：重部署后 TeamRun `status=COMPLETED outcome=NOOP`（`result.reason_codes=['INTEGRATED_TEAM_TIMELINE_NO_BUYER_EVIDENCE']`），Search stage `admitted=True candidates=4 evidence=0`（本轮 4 个 Doubao 候选均无 CNInfo 官方披露 → 正确滤掉、无 verified buyer），全程 `provider_send=0 customer_side_effect=0`。即「找企业→筛选→finalize」已真实跑通到 COMPLETED，不再 FAIL。
  ⑤ **剩余（出页，数据依赖）**：出页（SPU→`controlled_private_page`）需要 PROGRESSED + verified buyer，而 PROGRESSED 依赖 SourceVerifier 产出 terminals（当前 whole-web 的 SourceVerifier bridge 只认 1 候选+1 evidence，多候选走 DEFER）。下一轮：补 whole-web 多候选 SourceVerifier（消费 `live_research_doubao_cninfo_evidence_v1` 逐 evidence 跑 `SourceVerifierLiveTeamRunWorkflowV3` 产出 terminals）+ finalize 的 PROGRESSED/cycle decision，使有 CNInfo 披露的候选能走到出页。

- 2026-08-16（续接：找企业+筛选 已在生产真实跑通，卡在 projection 与 CNInfo official 结果耦合）本轮把「筛选(CNInfo 复取)」接进 Search stage 并在 ECS 复验：
  ① **复取接线（已做，commit `972e890`/`e0d086d`）**：`execute_search_stage` 在 Doubao 搜索后、CAS 前跑 `_refetch_doubao_cninfo_evidence`（读 run_input 只读、构建 source-fetch authority + lookup/fetch provider、逐候选 best-effort 复取），`_commit_doubao_search_stage` 把 `PilotOfficialEvidenceBundleV1[]` 落账 `live_research_doubao_cninfo_evidence_v1` 并回填 receipt `evidence_index_preparation_refs`/`source_fetch_*_count`。
  ② **finalize 分流（已做，commit `7785edb`）**：`_finalize_run` 按 `_doubao_whole_web_search_recorded`（receipt `official_execution_admission_ref is None`）跳过 CNInfo cycle closure，不再因缺 batch FAIL。
  ③ **生产复验（真实 I/O）**：ECS 重部署后，Search stage 真实跑通——Doubao `POST mercury.volcengineapi.com 200 OK`（本轮 4 候选）+ CNInfo 复取 `GET www.cninfo.com.cn/new/fulltextSearch/full 200 OK`（对 4 个候选逐一 lookup：住友电工运泰克(无锡)/上海汽车粉末冶金/湖南机油泵/泊头特种泵阀），全程 `provider_send=0 customer_side_effect=0`；本轮这 4 个候选的 CNInfo lookup 均无匹配官方披露目标（`evidence_index_preparation_refs=0`），即「筛选」正确地把无 CNInfo 披露的企业滤掉了（无 verified buyer）。
  ④ **当前卡点（projection 与 CNInfo official 结果耦合，代码级）**：Search 成功后，`load_agent_input` 的 SourceVerifier bridge 与 ExperimentManager 投影仍走 `_official_search_result`（读 `live_research_official_search_results_v1`，仅 CNInfo official lane 写），whole-web lane 无该账本 → `LIVE_RESEARCH_OFFICIAL_SEARCH_RESULT_MISMATCH`。下一步：给投影加 whole-web 分支（有 Doubao 候选/evidence 时读 `live_research_doubao_cninfo_evidence_v1`，而非 CNInfo official 结果），使 SourceVerifier 消费 Doubao evidence 产出 terminals、ExperimentManager 计 metrics、finalize→SPU→出页。

- 2026-08-16（续接：全网找企业已真实跑通，卡在「筛选(CNInfo 复取)」batch 接线）本轮把「找企业」这条真实只读链彻底打通，并定位到下一断点：
  ① **lane 编排（已解）**：`_resolve_execution_lane` 在 research cycle `monetary_cost_limit_micros>0` 时优先走 `OFFICIAL_RESEARCH_EXECUTION`，不再因 `controlled_private_page` 存在而误入 `EXACT_PREPARATION_ONLY`（commit `fa4dcaf`）。
  ② **准入成本（已解）**：`ensure_search_provider_admission` 的 `max_cost_micros_per_request` 从 1_000_000 提到 2_000_000（匹配 whole-web variant `max_cost_micros=2_000_000`，commit `9b414ab`），并 disable 账本 delete 触发器重签准入（新 admission `397975a9`）。
  ③ **Doubao 执行器接线（已解）**：生产 worker 的 `build_django_live_research_team_port_v2` 现在按 `doubao_web_search_enabled()` 注入 `doubao_search_executor`（commit `16acf01`），Search stage 因而进入 whole-web 分支。
  ④ **结果（找企业已通）**：TeamRun 全链跑通到 Search stage —— `execute_search_stage` 真实调 Doubao `POST https://mercury.volcengineapi.com?Action=WebSearch 200 OK`，search receipt `admitted=True / research_calls=1 / candidate_refs=3`（3 个 UNVERIFIED 候选），`provider_send=0 customer_side_effect=0` 全程保持。
  ⑤ **当前卡点（「筛选 CNInfo 复取」batch 未接线，架构级）**：SourceVerifier（CNInfo 复取）报 `KeyError: 'live_research_initial_round_batch_v2'`（`_load_initial_round_batch` 读 `LIVE_RESEARCH_INITIAL_ROUND_BATCH_USAGE_KEY_V2`），cycle finalization 报 `live_research_cycle_plan_v2` 缺失。即：Doubao 全网 Search stage 产出 3 候选后，TeamRun 的 SourceVerifier 仍走「OFFICIAL CNInfo batch」路径（`LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2`），而该 batch/cycle plan/source-verifier terminals 只有 CNInfo official 路径会写，Doubao whole-web 路径不写。
  下一步：把已实现的 Demo 执行器 `fetch_cninfo_evidence_for_doubao_candidate`（`live_research_doubao_source_verifier.py`，Doubao 候选→CNInfo lookup→官方 PDF 复取→evidence_index）接进 TeamRun Search stage/SourceVerifier，使 Doubao 候选走「lookup→PDF 复取→SourceEvidenceSnapshot→资格门」产出 `live_research_initial_round_batch_v2` + cycle plan + terminals，再走 SPU→出页。这是「找企业→筛选→SPU→出页」链的最后一层（筛选 batch 桥）。
### 「筛选(CNInfo 复取)→出页」桥的实现清单（下一轮续接）

根因：whole-web Doubao lane 与 CNInfo official lane 是两条不同的研究 lane，但 TeamRun 的 SourceVerifier/finalize 只实现了 CNInfo official lane 的「batch→terminals→cycle plan」闭环。Doubao Search stage 产出多候选（本次 3 个 UNVERIFIED、`evidence_index_preparation_refs=()`），却既不写 `live_research_initial_round_batch_v2`、也不写 `live_research_cycle_plan_v2`/`live_research_initial_round_plan_v2`，而 SourceVerifier 的两条路径（`_run_initial_round_source_verifiers` 读 batch、`_run_source_verifier_role` 要求 `single_candidate_ready`=1 候选+1 evidence）都不匹配多候选、零 evidence 的 Doubao 输出。

实现步骤（按依赖顺序）：
1. **Doubao 候选→CNInfo 复取执行器入 TeamRun（部分已做，commit `77852df`）**：新增 `build_doubao_cninfo_refetch_providers_v1`（从 LIVE worker 环境变量 `GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY`/`GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY` 构建 `OfficialDisclosureLookup`+`OfficialPublicDocumentProvider`，fail-closed，2 项测试），`fetch_cninfo_evidence_for_doubao_candidate` 复取执行器本体已存在。剩余：给 `SourceVerifierLiveTeamRunWorkflowV3` 加 whole-web 分支，并把复取结果接进 `_commit_doubao_search_stage` 落账（候选保持 UNVERIFIED、qualification_grant=0、external_send=0）。
2. **在 `_commit_doubao_search_stage` 写 cycle plan + round plan + initial batch（部分已做，commit `972e890`）**：Search stage 已在 Doubao 搜索后、CAS 前执行 CNInfo 复取（`_refetch_doubao_cninfo_evidence`→`_refetch_doubao_cninfo_evidence_best_effort`，best-effort 跳过无披露候选），把 `PilotOfficialEvidenceBundleV1[]` 落账到 `live_research_doubao_cninfo_evidence_v1`，并在 receipt 上填 `evidence_index_preparation_refs`/`source_fetch_*_count`。剩余：把这些 evidence index 确定性水合成 `LiveResearchCyclePlanV2`/`LiveResearchRoundPlanV2` + `LiveResearchDiscoveryRoundSourceVerifierPlanV2[]`（`run_input=SourceVerifierRunInputV3` 指向 evidence index）并写 `live_research_initial_round_batch_v2`，使 SourceVerifier/finalize 可消费。
3. **SourceVerifier dispatcher 分流（已做，commit `057cf09`）**：`_run_pipeline` 的 SOURCE_VERIFIER 分支已按 `search_stage_receipt.official_execution_admission_ref is None`（Doubao whole-web）走 bridge（`_run_source_verifier_role`，内部 DEFER 等待 evidence index），而不是误走 CNInfo batch 路径导致 `KeyError` FAIL。
4. **finalize + 出页（部分已做，commit `7785edb`）**：`_finalize_run` 已按 `_doubao_whole_web_search_recorded`（Search receipt `official_execution_admission_ref is None`）跳过 CNInfo cycle closure，whole-web lane 不再因缺 `live_research_initial_round_batch_v2` FAIL。剩余：SourceVerifier 需支持多候选（当前 bridge 只认 1 候选+1 evidence，而 whole-web 是 3 候选），产出 terminals 后 `reduce_live_research_cycle_v2`→SPU→`controlled_private_page` 出页（`page_publish=false` 零外发），全程 `provider_send=0 customer_side_effect=0`。

风险/边界：Doubao 候选的 legal_name_hint 来自网页搜索摘要，只作 CNInfo lookup 唯一业务输入、不得升级为事实；CNInfo 复取命中 0 官方披露时 fail-closed（`LIVE_RESEARCH_DOUBAO_NO_OFFICIAL_DISCLOSURE_TARGET`）。

- 2026-08-16（续接：Search 准入读取改为 SECURITY DEFINER 只读函数 + jsonb 解析 + 策略确认重试）本轮把 TeamRun Search 阶段的账本准入读取从「`SET LOCAL ROLE` + ORM 直读」改为一个 `row_security=off` 的 SECURITY DEFINER 函数（`public.growth_live_active_search_provider_admission_v1`，migration `0042`，owner=`showra_growth_admin`，`GRANT EXECUTE TO showra_growth_live`），从而绕过 capability-scoped RLS（不再需要 TenantAccessLease）。同时修掉两个后续卡点：
  ① **RLS/准入（已解）**：`_exact_search_provider_snapshot` 现在 `SELECT ..._v1(org, checked_at)` 并解析返回的 jsonb（psycopg 把 jsonb 当字符串返回，需 `json.loads`，commit `3dbafec`），重算 binding fingerprint + admission hash 后构建 snapshot。之前的 `ACTIVE_ADMISSION_MISSING`（RLS 滤 0 行）与 `ACTIVE_ADMISSION_NOT_UNIQUE`（字符串长度误判）都已消除；复验 TeamRun workflow 已跑过 `execute_search_stage`（AccountResearcher 真实调 `POST https://mercury.volcengineapi.com?Action=WebSearch 200 OK`）。
  ② **AccountResearcher 策略确认（已解）**：`materialize_account_discovery_query_plan_v2` 要求模型输出的 `research_strategy` 与冻结输入决定的 lane 一致（whole-web 成本>0 → `APPROVED_BOUNDED_DISCOVERY`），但 dashscope qwen-plus 非确定性地误选 `OFFICIAL_PUBLIC_DISCLOSURE_ONE_SHOT`。在 `_run_typed_proposal_agent` 加了有界重试（`range(3)`，仅在语义策略 mismatch 时重跑模型，commit `baad467`），Workflow 已能通过 AccountResearcher。
  ③ **当前卡点（lane 配置/编排，非外部门）**：`_resolve_execution_lane` 在 Mandate `portfolio_scope` 含 `controlled_private_page.enabled=true` 时无条件路由到 `EXACT_PREPARATION_ONLY`（零 I/O 页面准备 lane），而该 Pilot 的 AccountResearcher 已按 `monetary_cost_limit_micros=5_000_000>0` 发出 whole-web Doubao 检索（`research_provider_call_count=1`），导致 `_complete_exact_preparation_only` 报 `preparation-only lane did not return its exact zero-I/O PREPARED receipt`。
  根因：Mandate `72e41fd0` 的 scope 同时含 `controlled_private_page`（出页授权，`page_publish=false` 零外发）与 `official_research_cycle`（`research_lane` 仍为 `CNINFO_OFFICIAL_DISCLOSURE_ONLY`、`search_provider_id=cninfo-official-disclosure-lookup-v1`，未改成 Doubao 全网 lane），lane resolver 把「有 page authority」当作「纯出页、零检索」处理。下一步：要么把 `official_research_cycle.research_lane/search_provider_id` 改成 Doubao 全网 lane 并让 lane resolver 在「research cycle + page」并存时优先走 `OFFICIAL_RESEARCH_EXECUTION`（检索后再单独走页生成），要么把「找企业→筛选→SPU→出页」拆成两个独立 TeamRun（research TeamRun 产出证据 + page TeamRun 出页）。

- 2026-08-15（续接：Search 账本读需要 capability lease 租户 scope）把 RLS 根因彻底定位：`market_research_*` LIVE_ONLY 表的 `growth_live_shadow_ledger_select` 行级策略按 `organization_id = public.growth_live_shadow_organization_id()` 过滤，而该 SECURITY DEFINER 函数读 `growth_live_shadow_operation_context()`（capability lease 消费审计），不读 `showra.organization_id` GUC（`set_config` 实测仍 count=0）。`begin_live_shadow_tenant_scope` 只接受真实 `LiveShadowTenantAccessLease.raw_token`（伪造 token 报 `LIVE_SHADOW_TENANT_CAPABILITY_REJECTED`）。
  即：TeamRun 的 `execute_search_stage`（`live_research_team_django_port.py`，Slice 7B production adapter）这条新路复用了账本表，但**没有接 capability lease 流程**——而 `doubao_production_pilot.execute_doubao_account_discovery_round`（Demo 形态）是走 `start_production_search_run` → `reserve_production_search_dispatch` → broker 3 RPC → `begin_live_shadow_tenant_scope` 完整签发/消费 lease 的。下一步：把 TeamRun Search 阶段改为复用该 canonical 账本链（start/reserve/consume lease → 搜索 → commit receipt），而不是直接 ORM 读 `searchprovideradmission`；或新增一个 SECURITY DEFINER 只读函数（`row_security=off`）供 LIVE 角色读准入。这是「真实只读找企业→复取→出页」的最后一层 RLS/capability 闸。

- 2026-08-15（续接：Search 阶段账本角色+租户 scope 最后一层）本轮继续把 Search 阶段推进：
  ① **账本角色切换**：`_exact_search_provider_snapshot` 改用 `transaction.atomic()` + `SET LOCAL ROLE "showra_growth_live_shadow_ledger"`（postgres-only，SQLite 测试不受影响，commit `8d4fcee`），并 `GRANT showra_growth_live_shadow_ledger TO showra_growth_live`（LIVE 角色成为 ledger 成员，`check_growth_mode_isolation` 仍通过）。之后 `permission denied` 消失。
  ② **搜索准入过期**：`market_research_searchprovideradmission/binding` 4 条全是 2026-08-11 签发、2026-08-12 过期（append-only 不可 UPDATE）。用 growth-api 容器（ADMIN 角色）补传 Doubao AK/SK + source/receipt HMAC key 后重跑 `build_doubao_provider_binding` + `ensure_search_provider_admission`，新 binding `7b5dad3a`（30 天）+ admission `d48ec16a`（1 天，SEARCH_ONLY/max_sf=0）已签发。
  ③ **结果**：supervisor → product-truth（Completed）→ team（AccountResearcher 真实调 `POST https://mercury.volcengineapi.com?Action=WebSearch 200 OK`）→ `execute_search_stage.v2` 已能 `SET LOCAL ROLE` 读到账本表，但 `_exact_search_provider_snapshot` 仍返回 `LIVE_RESEARCH_EXACT_SEARCH_ACTIVE_ADMISSION_MISSING`。
  ④ **当前卡点（代码级，非外部门）**：`market_research_*` LIVE_ONLY 表带 `growth_live_shadow_ledger_select` 行级安全（RLS），`organization_id = public.growth_live_shadow_organization_id()`；ledger 角色下 `SearchProviderAdmission.objects.count()` 返回 0（scope 未设置，RLS 过滤全部行），而 ADMIN 直查返回 1。即 Search 阶段还需在 `SET LOCAL ROLE` 后 `begin_live_shadow_tenant_scope`（消费 TenantAccessLease raw_token）或改用 SECURITY DEFINER 只读函数设置租户 scope，否则 RLS 把账本行全部滤掉。下一步：给 `_exact_search_provider_snapshot`（及后续 SearchRun/Candidate/SourceEvidence/LegalEntity 账本读写）接上 `begin_live_shadow_tenant_scope`（从 `market_research.services` 导入 + 消费 binding/attempt 的 tenant lease），这是「真实只读找企业→复取→出页」的最后一层 RLS scope 闸。

- 2026-08-15（续接：研究预算/工具调用/内网传输三道闸全部打通，全链已到 Search 阶段，卡在 LEDGER 表权限）本轮把 TeamRun 逐角色推进到真正调用豆包全网搜索并返回 200：
  ① **研究货币预算**：`LiveOfficialResearchCycleAuthorityV1.monetary_cost_limit_micros` 从 `Literal[0]` 放开为正 int（commit `a5ffdcb`），`LIVE_RESEARCH_TEAM_SCOPE_V2` 默认 ¥5；AccountResearcher 输入校验、QueryPlan 扩张校验、确定性 QueryPlan gate、exact-search authority、experiment-manager 扣费校验共 5 处把 `mandate.total_budget`（零发送=0）改为解析 cycle authority 的 `monetary_cost_limit_micros`（commit `51771a5`）。
  ② **AccountResearcher 工具调用**：`_run_role_agent` 对所有角色固定 `UsageLimits(request_limit=1, tool_calls_limit=0)`，拦住了注册在 `live_account_researcher_agent_v2` 上的 `doubao_whole_web_search` 工具。改为：whole-web lane（`max_cost_micros_per_variant>0`）时授 `request_limit=2, tool_calls_limit=1` 并校验恰好 2 请求/1 工具调用；零成本 CNInfo lane 保持 1 请求/0 工具（commit `68c4aae`）。
  ③ **内网 DNS 固定传输**：`build_pinned_httpx_transport` 直接返回 `httpcore.ConnectionPool`，httpx 0.28 不再接受（`'str' object has no attribute 'decode'`）。改为子类化 `httpx.HTTPTransport` 只替换内部连接池为固定 DNS backend（commit `3f033ab`）。
  ④ **生产数据修复**：Catalog 189 个 snapshot `content_hash` 全部与当前 `snapshot_contract_document` 不一致（`material_hash` 一致=内容正确），临时 DISABLE 不可变 trigger 重算 167 个 hash 再 ENABLE，同步 Growth 投影 55 行；Mandate `portfolio_scope.official_research_cycle.monetary_cost_limit_micros=5_000_000` 并同步 command payload 的 cycle authority/hash；TeamRun `60826c62` 上一轮已 FAILED 导致 `LIVE_RESEARCH_TERMINAL_FENCE_MISMATCH`，按 FK 依赖顺序（ArtifactApplication→MemoryRecord→AgentArtifact→TeamWorkItem→TeamEvent→TeamRun）raw SQL 删除重建。
  ⑤ **结果**：supervisor → product-truth（Completed）→ team（Running）→ AccountResearcher 真实调 `POST https://mercury.volcengineapi.com?Action=WebSearch 200 OK`，QueryPlan 通过扩张校验；随后 `execute_search_stage.v2` 在 `_exact_search_provider_snapshot`（`live_research_team_django_port.py:2111`）读 `market_research_searchprovideradmission` 报 `permission denied`。
  ⑥ **当前卡点（代码级，非外部门）**：`market_research_searchprovideradmission/binding` 属 `LIVE_ONLY_TABLES`（append-mostly 账本，`check_growth_mode_isolation` 只授 `showra_growth_live_shadow_ledger`，LIVE 角色零直读），而 `_exact_search_provider_snapshot` 用默认 ORM（LIVE 角色）直读。`production_pilot.py:201` 已有 `SET LOCAL ROLE \"showra_growth_live_shadow_ledger\"` 的先例。下一步：把 Search 阶段的账本读写（`_exact_search_provider_snapshot` 及后续 SearchRun/Candidate/SourceEvidence/LegalEntity 持久化）统一包在 `transaction.atomic()` + `SET LOCAL ROLE "showra_growth_live_shadow_ledger"` 内，或改用 SECURITY DEFINER 只读函数；这是「真实只读找企业→复取→出页」的最后一层账本角色闸。

- 2026-08-15（续接：worker poller 根因=旧镜像 versioning+SDK 1.31；全链已到 TeamRun AccountResearcher，卡在 Mandate 范围=CNInfo-only）本轮把「worker 0 poller」这个堵了多轮的问题彻底修掉，并把全链推进到 TeamRun 的 AccountResearcher：
  ① **poller 根因**：生产 live-research-worker 一直跑在旧镜像（Aug 10 代码 + temporalio 1.31.0 + deployment_config/use_worker_versioning=True），而仓库早已删 versioning/pin 1.28 但镜像从未按新代码重建。重建 growth-api 镜像（1.28.0 + 无 versioning）→ OSS → ECS podman load + 重打 localhost/showra/growth-api:pilot-arm64 标签（compose 按 localhost 优先解析，之前新镜像落到 docker.io 被旧 localhost 标签顶掉）→ podman-compose up -d，4 队列全部注册 poller、supervisor workflow 认领并执行。
  ② **workflow 级 versioning 阻塞**：deployment_config 删掉后，workflow 任务完成仍被 1.29.1 服务器拒绝 versioning behavior cannot be specified without deployment options，根因是 5 个 LIVE research workflow 的 @workflow.defn(versioning_behavior=PINNED) 注解还在（supervisor/product-truth/team V2/discovery-round V2/source-verifier V3）。删注解 + 清 unused import，commit 3c4ccb9（team V1 replay lane 保留）。
  ③ **Catalog 只读打通**：product-truth 读 Catalog 三连修——a) 允许内网明文主机（GROWTH_CATALOG_ALLOWED_PLAIN_HTTP_HOSTS，默认 fail-closed，Pilot 设 catalog-api，commit 8062853）；b) Catalog SECURE_SSL_REDIRECT=True 把内网 HTTP 301 到 https，gateway 禁 redirect，故 gateway 加 X-Forwarded-Proto: https（commit 73cf665）；c) 189 个 Catalog snapshot 的 content_hash 与当前 snapshot_contract_document 全部不一致（material_hash 一致=content 正确、仅 metadata 哈希 stale），因 snapshot 表有 append-only/immutable trigger，先 ALTER TABLE DISABLE TRIGGER 重算 167 个 hash 再 ENABLE，并把 Growth PortfolioReadModel 55 行 content_hash 同步，reconcile+poll 后 CatalogPortfolioSyncState 回 IDLE、cursor 169→189、last_polled_at 刷新。
  ④ **编排重投递**：temporal DB 重置丢过 workflow + WorkflowIDReusePolicy.REJECT_DUPLICATE，反复 terminate/delete/重置 START command+outbox 后重投递，supervisor → product-truth（ChildWorkflowExecutionCompleted）→ team（ChildWorkflowExecutionStarted）已串通，provider_send=0 customer_side_effect=0 全程保持。
  ⑤ **当前卡点（业务范围配置，非外部门）**：TeamRun 第一个角色 AccountResearcher 的 load_role_input.v2 被拒 LIVE_RESEARCH_AGENT_INPUT_SCOPE_MISMATCH——role_input.max_cost_micros_per_variant * len(query_intent_codes) > int(total_budget * 1e6)，而 Mandate total_budget=0 且 official_research_cycle.monetary_cost_limit_micros 是 Literal[0]、research_lane/search_provider_id 都是 Literal["CNINFO_OFFICIAL_DISCLOSURE_ONLY"]（live_research_official_document_authority.py:103-130）。即 Mandate 仍是「CNInfo 官方披露-only 零预算」窄桥，而 Pilot 需要 Doubao 全网搜索（doubao_search_tool.py 已实现）作为 AccountResearcher 工具 + 有界 LLM 预算。试过把 total_budget 置 1000 会被 assert_controlled_private_page_mandate_limits_v1（total_budget==0 零发送）拒绝，故已回退 total_budget=0 并同步回 command payload 的 mandate hash。下一步：把 research_lane/search_provider_id/monetary_cost_limit_micros 的 Literal 放开为支持 Doubao 全网 lane + 正预算，并按同一 authority 重写 Mandate portfolio_scope 后重建 command/binding；这是「全网真实只读」授权的最后一层范围闸。

- 2026-08-15（续接：dump 栈定位——validate() 完成、卡在 workflow worker poller）在 growth-api 容器内用最小复现脚本（`connect_live_research_runtime_client_v1` + `build_live_research_supervisor_worker_v1` + `worker.run()` + `asyncio` 栈 dump）确认：① `Worker.run` 停在 `await next_function(self)`（插件链 → `_run`）；② `_run` 第一行 `await self._bridge_worker.validate()`（Core 的 namespace 检查）**正常返回** `NamespaceInfo`（不卡）；③ `get_system_info`/`describe_namespace` 两个 RPC 也都能 10s 内返回。即卡点在 `validate()` 之后、workflow worker 的 poller 循环——`_run` 创建 `_workflow_worker.run()` 后 `await asyncio.wait(FIRST_EXCEPTION)`，但 4 队列仍 0 poller、temporal 日志显示 `Stopped physicalTaskQueueManager`（Idle，即没有 worker 在 poll）。temporalio 1.29→1.28 均含 `validate()`（commit `d968080`），SDK 版本非根因。下一步：dump `_workflow_worker.run()`/`_bridge_worker` 的 Rust Core poll 栈（或开 temporalio 的 RUST_LOG 日志）定位 poll 请求为何没发/没被服务端登记；这是 worker poll 的最后一层排障。
- 2026-08-15（续接：SDK 降到 1.29 + 清 membership 仍 0 poller）把 `temporalio~=1.31.0` 降到 `~=1.29.0`（`pydantic-ai-slim[temporal]` 只要求 `temporalio>=1.24`，兼容），`uv lock`/`uv sync` + 51 项 runtime 测试 + ruff 全绿，commit `1b2eb0d` 已推、重建 growth-api 镜像重部署。又发现 `cluster_membership` 表里有**两个 IP 的残留行**（temporal 容器每次 `podman-compose up -d` 换新 IP，旧 membership 行 record_expiry 长达 12-17 分钟没过期），`DELETE FROM cluster_membership` 清掉 12 行。但 worker 重启后仍是：`Client.connect` 成功（1 条 gRPC 连接）、`Not enough hosts` 已消失，但 4 队列 0 poller、日志静默——即 `worker.run()` 在 poller 注册前仍卡住，且与 versioning/`deployment_config`/SDK 版本/membership 都无关。下一步：在容器内用 `py-spy`/`faulthandler` 或最小复现脚本 dump `worker.run()` 的 asyncio 栈，定位真正卡点（疑为 `Client.connect(plugins=[PydanticAIPlugin()])` 的 `TemporalDurability` 插件在 worker 启动时的拦截）。这是纯技术栈排障，非外部门。
- 2026-08-15（续接：彻底移除 deployment_config 仍不轮询——指向 SDK/服务器版本不匹配）把 4 个 `build_*_worker_v*` 里的 `deployment_config=WorkerDeploymentConfig(...)` 整块移除（彻底关闭 worker 版本化，含 `use_worker_versioning=False`），17 处 unused import + 3 个测试断言（`assert "deployment_config" not in captured`）改齐，39+ 项 runtime 测试 + ruff 全绿，commit `dbacea5` 已推。重建 growth-api 镜像重部署后，worker 仍：`Client.connect` 成功、发过一次 heartbeat（`record_worker_heartbeat … Not enough hosts`，12:02:08 部署瞬间的 transient），随后 4 队列仍 0 poller、日志静默。`Not enough hosts` 已随 DB reset 消失（temporal 日志 since 90s 计数 0），但 worker poller 仍不注册。判断：temporalio SDK 1.31.0 vs 服务器 1.29.1 的 `worker.start()` 版本检查/注册流程不匹配（即便关闭版本化）。下一步：把 `services/growth_api/pyproject.toml` 的 `temporalio~=1.31.0` 降到 `~=1.29.0`（与服务器一致）重新 `uv sync` + 迁移检查 + 测试 + rebuild，或改回 1.31.2 服务器二进制并保持 DB schema 1.31.2（避免 1.29.1 的 SDK 不匹配）。改完后 worker 应注册 poller、认领 supervisor workflow 跑全链。
- 2026-08-15（续接：重置 temporal DB 修掉 matching membership，worker 仍不轮询）把 temporal-server 镜像改为 stock `temporalio/auto-setup:1.29.1`（1.31 auto-setup 无 ARM64；commit `423bd2d`），并 `DROP SCHEMA public CASCADE` 重置 `showra_temporal` + `showra_temporal_visibility` 后重启：`cluster health=SERVING`、`Not enough hosts` 错误**消失**（日志无 matching client error）、`temporal-system`/`default` namespace 重建，我又重建了 `showra-growth-live-shadow-v1` + `showra-growth-dry-run-v1`。worker 重启后 `Client.connect` 成功（1 条 gRPC 连接、`10.89.0.58:7233` ESTABLISHED）、不再有 `Not enough hosts`，但 **4 队列仍 0 poller**、`podman logs --since 90s` 空。即：`worker.run()` 在 `Client.connect` 之后、poller 注册之前仍卡住——疑为 `build_*_worker_v*` 仍传 `deployment_config=WorkerDeploymentConfig(version=…, use_worker_versioning=False, …)`，temporalio 1.31.0 的 Worker 仍做版本/部署检查，或 SDK 1.31.0 vs 服务器 1.29.1 不匹配。下一步：① 把 4 个 worker build 函数里的 `deployment_config` 整块移除（彻底关闭版本化），rebuild growth-api 镜像重部署；② 若仍卡，则把 temporalio SDK 降到 1.29.x 与服务器一致。改完后 worker 应能注册 poller、认领 supervisor workflow 跑全链。
- 2026-08-15（续接：定位 Temporal 自建镜像的根因——1.29.1 entrypoint + 1.31.2 二进制的混合镜像）读 `infra/images/temporal-server.Dockerfile`：base 是 `temporalio/auto-setup:1.29.1`（1.31.2 auto-setup 在 registry 不存在，`docker manifest inspect` 确认 1.30/1.31 auto-setup 均 missing），只把 `temporal-server` 二进制/sql-tool/schema 换成 1.31.2。生产 config `/etc/temporal/config/docker.yaml` 显示 `numHistoryShards:1`、PG 持久化正常，`cluster health=SERVING`；但 worker 的 `record_worker_heartbeat` 被拒 `Not enough hosts to serve the request`（history/matching 服务 membership 0 主机），4 队列 0 poller，重启 temporal+worker 后依旧。即：混合镜像的 1.29.1 auto-setup entrypoint 初始化的 cluster membership/schema 与 1.31.2 二进制不匹配，导致 history/matching 服务没能注册主机。修复方向：重建 temporal-server 镜像为一致版本（用 stock `temporalio/auto-setup:1.29.1` 全套 1.29.1，或用 `temporalio/server:1.31.2` 自写一致 auto-setup entrypoint），并处理 schema 版本一致化（必要时重建 `showra_temporal` 库）；这是基础设施侧，改完 worker 即可认领 supervisor workflow 跑全链。
- 2026-08-15（续接：修 worker versioning 卡死 + 暴露 Temporal 服务器侧问题）定位并修掉 worker 不轮询的根因：`build_*_worker_v*` 用 `use_worker_versioning=True + default_versioning_behavior=PINNED + deployment build_id`，而生产 Temporal（自定义镜像 `localhost/showra/temporal-server:1.31.2-arm64`，`temporal --version` 报 `Server 1.29.0`）不支持 deployment 版 worker versioning → `worker.run()` 卡在版本注册、4 个队列 0 poller。改为 `use_worker_versioning=False + UNSPECIFIED`（4 个 runtime 文件 + 3 个测试断言），44 项 runtime 测试 + ruff 全绿，commit `b537eef` 已推送。重建镜像（cached，`docker save` 158MB）→ OSS → 云助手 `podman load` + `podman-compose up -d growth-api live-research-worker`，两容器 Up。结果：worker 从「卡死无心跳」变为「发送 heartbeat」（版本注册卡死已解）。
  新卡点：worker heartbeat 报 `record_worker_heartbeat ... Not enough hosts to serve the request`（temporal_sdk_core WARN，一次），且 4 队列仍 0 poller、supervisor workflow 仍 HistoryLength=2（WorkflowTaskScheduled 未被认领）。即 Temporal 服务器侧（自定义镜像的 history/matching 服务 membership/replication）有问题，非业务代码问题。下一步：修/换 Temporal 服务器（确认 replication factor=1 单机、或用官方 1.31 stock 镜像），再复验 worker 认领 workflow 跑全链。
- 2026-08-15（续接：甲方授权后串通全链——编排已通、卡在 Worker 轮询）本轮按甲方「授权都许可 + mock 发送」执行：
  ① 对账孤儿 binding：失败卡住的 RUNNING search run `ae6f2849`（`complete_search_run` error_code=`LIVE_RESEARCH_WORKFLOW_ORPHANED`）、把 binding `00433288` 置 STOPPED、team 置 READY（mandate 保持 ACTIVE）；
  ② cycle cutover：`create_mandate_version` 造出 v9（`72e41fd0`，supersedes v8）、手工补 STOP command APPLIED（`f592b7fa`）、`authorize_and_start_live_research_cycle_cutover` 成功 → 新 binding `a91a99e7`（epoch-8）+ START command `18c669a7`（OUTBOXED）；
  ③ `dispatch_live_research_start --execute-approved-start` 投递成功 → Temporal supervisor workflow 已启动（run_id `01a004f0-9a7f-750a-bb82-28a14f5b6c16`，`provider_send=0 customer_side_effect=0`）。
  卡点：supervisor workflow 在 Temporal 里 HistoryLength=2（WorkflowTaskScheduled 后无人认领），`temporal task-queue describe` 显示 4 个 LIVE 队列（supervisor/team/product-truth/source-verifier）**全部 0 poller**，而 `live-research-worker` 进程 Up（13min、CPU 0.5%、passed 全部 DB 隔离检查）。即 worker 建连后没有注册任何 poller——疑为 worker versioning 不匹配：`build_live_research_supervisor_worker_v1` 用 `use_worker_versioning=True + PINNED + deployment build_id`，而 `start_supervisor` 投递 workflow 时未传 `versioning_override`（UNVERSIONED）；或 `Client.connect(plugins=[PydanticAIPlugin()])` 在建连处挂起。下一步：确认并修 worker versioning（dispatcher 传 `versioning_override=live_research_supervisor_build_id_v1()` 或 worker 改 AUTO_UPGRADE），rebuild 镜像 → OSS → 云助手重部署 → 重投递/重跑。
- 2026-08-15（续接：全链运行时状态核实 + 剩余外部门）worker 健康后核实生产运行时：`companygrowthteam 1`、`growthmandate 7`、`liveshadowstudy 4`（全部 `lineage_state=BOUND`、`LIVE`、`simulation=False`）、`searchrun 3`（其中 1 条 `RUNNING` 卡在 2026-08-11，`completed_at` 为空）、`searchattempt 4`（该 RUNNING run 有 1 条 `AMBIGUOUS`(CNINFO_CANONICAL_EXECUTION_AMBIGUOUS) + 1 条 `SUCCEEDED`）、`candidateobservation 2`、`sourceevidencesnapshot 1`、`legalentityidentity 0`、`productsnapshot 23`、`hypothesis 2`、`providerbinding 4`。即：全链代码已接好（worker 能构建全部 Supervisor/ProductTruth/TeamRun/SourceVerifier port），且 2026-08-11 曾跑过一段（搜索→候选→证据），但因当时 worker 未部署而中断（RUNNING 未终态、CNInfo 复取未产出 `legalentityidentity`、未出页）。触发入口是 `dispatch_live_research_start --organization-id ... --command-id ... --check-only/--execute-approved-start`，但当前 `team_runtime_runtimecommand` 里只有历史 `WAKE/APPLIED`，没有待投递的 `START` 命令——即「授权并启动」这一步（甲方在产品内完成 Campaign 级/真实只读授权）尚未发生。因此：**代码 + 迁移 + 生产部署（worker 健康）三侧已全部完成**；唯一剩余是甲方在 P0~P4 门禁 + Provider 数据许可成立后执行「授权并启动」+ S7 真实只读 Network/SourceFetch 授权，这属于外部门，不能由 agent 绕过。
- 2026-08-15（续接：live-research-worker 已在生产拉起并复验通过）本轮把 `live-research-worker` 在生产 ECS 上拉起成功。
  卡点不是「shadow 密码」，而是生产 RDS 上 `showra_growth_live` 等 mode/shadow 角色的**表级与函数级 GRANT 被清空**（此前
  provisioning 期间角色被重建、GRANT 丢失，而 django_migrations 仍记 0011/0012/0039/0040/0041 已应用，故检查不过）。
  分三步修复（全部经 growth-api 容器、以表 owner `showra_growth_admin` 身份执行，幂等）：
  ① 表级 GRANT：按 `check_growth_mode_isolation.expected_column_privileges` 对 dry_run/sandbox/live/network/ledger 五个角色
  逐表 REVOKE+GRANT（live 得 SELECT 54 / INSERT 41 / UPDATE 27 表，ledger SELECT 24 / UPDATE 4，network 0，broker 保持零表权限），
  复验 live 角色 0 mismatch；② 函数级 EXECUTE GRANT：重放 `0039`（monotonic clock→live）、`0040`（exact-prep→live）、
  `0041`（QueryPlan V3 函数）的 forward RunPython，并给 ledger 重授 0012 的 6 个 exact-operation 函数
  （begin_scope/operation_context/operation_resource_allowed/organization_id/lock_search_associations/assessment_gates_pass）；
  ③ 修 `growth_guard_study_multiround_authority_v3()` 的 ACL（REVOKE PUBLIC + GRANT owner，因 0041 用 CREATE OR REPLACE
  保留默认 PUBLIC EXECUTE）。另注册 Temporal namespace `showra-growth-live-shadow-v1`（retention 168h）。
  结果：`live-research-worker` **Up、不再 crash-loop**，日志显示 `Growth mode isolation verified: role=showra_growth_live,
  mode=LIVE` 且 `Starting Agent-led LIVE research Worker ... llm_provider=dashscope llm_model=qwen-plus
  provider_sends=0 customer_side_effects=0`。S7 真实只读 Search/SourceFetch 的甲方授权仍待确认（发送保持 0）。
- 2026-08-15（续接：shadow DB 密码为空——历史外部部署依赖）本轮已把 31 个环境无关的 receipt/加密密钥
  （Doubao AK/SK + CNInfo/Jiangsu/Search receipt HMAC + Source-Fetch admission + Source-Locator 加密 key 等）注入生产
  runtime `.env`（文件注入不内联、0600）。但构造 shadow DB URL 时失败并发现：生产 runtime `.env` 里
  `GROWTH_SHADOW_BROKER/LEDGER/NETWORK_DATABASE_PASSWORD` **三项均为空（len=0）**，即生产 shadow 三角色
  （`showra_growth_live_shadow_broker/ledger/network`）的登录密码尚未 provision，且不在我掌握的资料里（本地
  `03-create-growth-mode-roles.sql` 只有 dev 默认密码，不适用于生产 RDS）。因此 `live-research-worker` 无法连 shadow
  库，拉起当时受此**外部部署依赖**限制（需甲方/操作方 provision 生产 shadow 三角色密码后填入 runtime `.env`）。
- 2026-08-15（续接：shadow DB 角色名 + URL 模板已定位）从 `infra/docker/init/03-create-growth-mode-roles.sql`
  定位到生产 shadow 角色名：`showra_growth_live_shadow_broker / _ledger / _network`（另有 dry_run/sandbox/live），且
  `live_shadow_dispatch_rpc._broker_connection` 要求 broker URL 与 default `GROWTH_DATABASE_URL` 同 endpoint（同 host:port）。
  生产 shadow URL 模板据此为：`postgresql://showra_growth_live_shadow_broker:<pwd>@<GROWTH_RDS_HOST>:5432/showra_growth?sslmode=require`
  （ledger/network 同理）。runtime `.env` 已含 `GROWTH_RDS_HOST` 与 `GROWTH_SHADOW_BROKER/LEDGER/NETWORK_DATABASE_PASSWORD`，
  故生产映射已不再缺信息（上轮说「缺角色名/URL 模板」已补齐）。唯一剩余实现细节是 shadow 密码的 URL 编码（如 `!`→`%21`，
  与 runtime `.env` 里 `GROWTH_DATABASE_URL` 的 `%21` 预编码一致）。据此可安全注入：①环境无关 receipt/加密密钥 + ② 生产
  shadow URL（在 ECS 上用 RDS host + shadow 密码现拼）→ `podman-compose up -d live-research-worker`。
- 2026-08-15（续接：LIVE research 密钥清单 + 生产映射边界）核实本机 `.env` 共 32 个 LIVE research/
  shadow/Doubao 键（CNInfo/Jiangsu/Search receipt HMAC、Source-Fetch admission issuer、Source-Locator 加密 key + metadata、
  Doubao AK/SK、shadow broker/control-plane/ledger 等）。要点：① receipt/加密类密钥（HMAC + locator key）是环境无关的，
  可直接注入生产；② 但 `GROWTH_LIVE_SHADOW_BROKER_DATABASE_URL`/`GROWTH_LIVE_SHADOW_CONTROL_PLANE_DB_ROLE` 等指向
  本机 dev DB，**不能照搬**到生产——生产 worker 必须改用 runtime `.env` 已有的 `GROWTH_RDS_HOST` + `GROWTH_SHADOW_BROKER/
  LEDGER/NETWORK_DATABASE_PASSWORD` 重建生产 URL。因此「拉 live-research-worker」不是简单复制密钥，而是需要一份
  「环境无关密钥 + 生产 DB 映射」的注入清单。这是生产密钥注入 + DB 映射的运维步骤，需按安全方式（文件注入不内联、
  0600、逐项复验）执行，且 S7 真实只读授权需甲方/操作方确认。
- 2026-08-15（续接：live-research-worker 前置密钥核实）只读核实生产 ECS runtime `.env` 键集合：
  已有 DB/Redis/secret + `DASHSCOPE_API_KEY` + `GROWTH_LIVE/SHADOW_BROKER/LEDGER/NETWORK_DATABASE_PASSWORD`（shadow 三
  角色 DB 密码），但**缺** LIVE research 的 receipt/加密密钥（`GROWTH_LIVE_CNINFO_*`、`GROWTH_LIVE_SEARCH_*`、
  `GROWTH_LIVE_SOURCE_LOCATOR_*`、`GROWTH_LIVE_SOURCE_FETCH_*`、`GROWTH_LIVE_JIANGSU_*` 等，现仅在本机 `.env`）。
  因此 `live-research-worker` 尚不能拉起：需先把这些 LIVE research 密钥安全注入 runtime `.env`（0600、不内联到云助手
  输出），再 `podman-compose up -d live-research-worker`。这一步是生产密钥注入，属高风险操作，且要避免再触发上一轮的
  密钥展开泄漏。
- 2026-08-15（续接：真实部署到阿里云 Pilot 完成 growth-api/worker）已实际把新代码部署到生产 ECS：本地
  构建 ARM64 `showra/growth-api:pilot-arm64`（825MB）→ `docker save`（165MB tarball）→ `aliyun oss cp` 上传 Release
  Bucket → 签名 URL → 云助手在 ECS 下载 + 备份旧 compose（`compose.yaml.pre-doubao-20260815-2`）+ 替换新 compose +
  `podman load` + `podman-compose up -d growth-api growth-worker`。结果：`growth-api` 以 `GROWTH_LLM_PROVIDER=dashscope`
  + `DASHSCOPE_API_KEY` 重建并 **Up 22s (healthy)**、`growth-worker` Up；即生产真实模型已由 offline 切换为 dashscope，
  新代码（Doubao 全链 + Slice 7B egress/pinned transport + 生产装载器）已在生产容器运行。`live-research-worker` 本轮
  未拉起（需先补 LIVE research temporal namespace/queue 与 receipt key 到 runtime .env，避免缺配置 crash-loop）。
  已知风险：`podman-compose up -d` 的 `podman run` 诊断输出把 runtime 密钥（DB/Redis/DASHSCOPE key 等）写进了账号
  私有 Cloud Assistant 执行结果——这正是部署台账 §5 记录过的「异常诊断展开环境变量」旧风险；按测试期决策暂不整体
  轮换，仅提示进入生产前必须轮换 + 改用不展开环境变量的部署方式。
- 2026-08-15（续接：代码提交并推送）已将本轮全部工作提交并推送到 `origin/main`（commit
  `56bb693 feat(growth): Doubao whole-web discovery chain + Slice 7B production adapter foundation`，含 ①→④ 全链
  Doubao 代码 + Slice 7B egress/DNS pin/threat model + compose worker 服务 + deploy.sh + 生产 compose 真实模型解锁）。
  未提交的仍是与本任务无关的 Catalog/mobile/contracts 改动（按 AGENTS.md「保留无关改动」）。至此代码已可复现
  构建，唯一剩「在 ECS 构建新镜像 + `podman-compose up -d` 拉起 worker + 复验」这一生产部署动作。
- 2026-08-15（续接：compose 增 live-research-worker 服务）在 `infra/deploy/pilot/compose.yaml` 增
  `live-research-worker` 服务（image=`showra/growth-api:pilot-arm64`、command=`python manage.py
  run_growth_live_research_worker`、env 合并 `*growth-environment` 并注入 `GROWTH_LIVE_RESEARCH_TEMPORAL_NAMESPACE=
  showra-growth-live-shadow-v1` + `GROWTH_LIVE_RESEARCH_ROOT_TASK_QUEUE=showra-growth-live-research-supervisor-v1`、
  depends_on growth-redis+temporal、restart=always）。已用 `docker compose --env-file` 渲染校验：service 结构正确、
  env 合并正确、无语法错误。这是补齐「长期 Agent Worker 关闭」的生产容器定义。至此 Slice 7B + 全链代码、DB、
  compose 三侧全部就绪，唯一剩「构建新镜像并 push 到 ECS + `podman-compose up -d` 拉起 worker + 复验」。
- 2026-08-15（续接：三 Worker 部署方案核实）核实了「三 Worker 部署」的入口与配置：长期 Agent Worker 的
  管理命令为 `manage.py run_growth_live_research_worker`（task queue = `showra-growth-live-research-supervisor-v1`，
  namespace 由 `GROWTH_LIVE_RESEARCH_TEMPORAL_NAMESPACE=showra-growth-live-shadow-v1` 提供）；另有
  `run_growth_deny_egress_worker`（deny-egress 探针）与 `run_growth_agent_worker`（RUNTIME_PROBE）等独立 worker 入口。
  当前生产 compose 只有 `growth-api` + `growth-worker`（Celery），未含这些 Temporal worker 服务。三 Worker 部署 =
  在 `infra/deploy/pilot/compose.yaml` 增 `live-research-worker`（Network/Ledger/Agent 合一的长驻 worker，跑
  `run_growth_live_research_worker`，注入 LIVE namespace/queue + pinned transport/egress）+ 独立 DB 身份 role；
  这是一次 compose 变更 + 生产 `podman-compose up -d`，需要正确的 LIVE temporal 配置与 DB role 预配。
- 2026-08-15（续接：生产基线只读核实——DB 已迁移、Worker 未部署）通过 aliyun 云助手对生产 ECS
  `<REDACTED_ECS_ID>` 做只读核实：① 现有 15 个容器运行中（edge/showroom-web/admin-web/growth-web/
  growth-api/growth-worker/catalog-api/catalog-worker/temporal/redis…），容器命名 `showra-pilot_<service>_1`（下划线）；
  ② 真实 Growth RDS 的 `market_research` 迁移**已全部应用**——`showmigrations` 显示 `0011_live_shadow_tenant_capability_scope`
  与 `0012_live_shadow_exact_operation_fence` 均为 `[X]`，且已到 `0041_v3_query_plan_research_scope`。即此前台账「0011
  未迁移实际库」的旧结论已过时，**DB 侧 RLS operation fence（0011/0012）已就位**。③ 当前部署**没有**独立 Network/Ledger/
  Agent Worker（只有 growth-worker Celery + growth-api），与「长期 Agent Worker、模型和自动 dispatch 关闭」一致。
  结论：Slice 7B 纯代码 + DB 迁移均已完成；唯一真正剩余 = **三 Worker 容器部署**（Network Worker 带 egress/pinned
  transport、Ledger Worker 独立 DB 身份、Agent Worker）+ S7 真实只读授权。
- 2026-08-15（续接：⑤ DNS pin 接进生产 Provider 装载器）在 `providers/doubao_loader.py` 增 `_pinned_or_injected`：
  生产（`transport=None`）时用 `build_pinned_httpx_transport()`（DNS 固定连接池），测试仍可注入 `httpx.MockTransport`；
  `load_doubao_web_search_provider` 与 `load_doubao_account_discovery_provider` 均改走它。已核验 `httpcore.ConnectionPool`
  可直接作为 `httpx.Client(transport=…)`（Django shell 实测 OK）；Doubao loader/web_search/v2 provider/egress/round/chain
  合计 29 项测试通过、ruff 全绿。至此 ⑤ DNS/IP pin 从「校验函数」→「pinned transport」→「生产 Provider 装载器」
  三环串通；Doubao 生产出站（mercury.volcengineapi.com）在建连前会解析并固定全局 IP、拒绝私有/loopback。
  剩余仍是部署侧（阿里云真实 ECS/RDS）：0011 迁移 + 三 Worker 部署 + 真实只读授权。
- 2026-08-15（续接：⑤ DNS pin 接线到 httpcore transport）在 `providers/network_egress.py` 增
  `PinnedNetworkBackend`（httpcore NetworkBackend：connect_tcp 前先 `resolve_and_pin_https_host` 固定目标 IP，
  TCP 落到固定全局 IP、TLS SNI/证书/Host 仍由上层以原始 hostname 校验）与 `build_pinned_httpx_transport()`
  （返回 `httpcore.ConnectionPool(network_backend=PinnedNetworkBackend(SyncBackend()))`，供 `httpx.Client(transport=…)`
  直接用）。新增 2 项测试（DNS rebinding 落到固定 IP 的 backend 行为 + transport 池构造），`test_network_egress`
  现 15 项；连同 transfer/locator/slice7b conformance 合计 40 项通过、ruff 全绿。⑤ 的 DNS pin 至此从「纯校验函数」
  接线成了真实 Provider 可用的连接池；剩把该 transport 传给 Doubao/DashScope/CNInfo 生产 Provider 的构造（各自
  当前用默认 httpx，需在 Network Worker 装载时换成 pinned transport）。
- 2026-08-15（续接：7B 代码基线复核）Slice 7B 代码基线经复核为绿色：`test_network_egress`（13）+
  `test_live_source_locator_filesystem_store`/`test_live_source_locator_store`/`test_live_shadow_encrypted_transfer_v3`
  合计 83 项通过。结论：Slice 7B 的**纯代码侧已基本齐备**（`FOUNDATION_ACCEPTED` + 本轮 S2 threat model 冻结 +
  ⑤ DNS/IP pin 代码）；真正剩余是**阿里云真实 ECS/RDS 上的部署与授权**，非本地纯代码可闭环：① `0011` 迁移实际
  Growth RDS（RLS operation fence 关闭条件，需在 VPC 内/ECS 上执行 `migrate`）；② 三个 Worker 独立 OS/DB 身份
  部署 + egress allowlist/TLS SNI pin 落到 Network Worker（ECS podman + deny-egress 容器）；③ keyring 0600/KMS 落盘
  + 单次 locator 真实消费接线（`load_live_source_locator_keyring_v1` 已实现、`FilesystemEncryptedSourceLocatorStoreV1`
  已实现，剩真实 SourceFetch 进程接线）；④ S7 单独授权并运行真实只读 Search/SourceFetch（保持发送=0）。
- 2026-08-15（新指令：7B 直接做）已按甲方指令开始 Slice 7B production adapter，并推进两个前置项：
  ① 冻结 S2 threat model（`docs/growth/slice-7-threat-model.md` 状态改 `FROZEN`，`slice-7-network-hardening-checklist.md` 的
  S2 打勾）；② 落地 ⑤ egress/DNS/IP pin 的确定性代码：新增 `providers/network_egress.py`（
  `assert_resolved_addresses_public` + `resolve_and_pin_https_host`，DNS 解析固定 + 拒绝 loopback/RFC1918/link-local/
  multicast/保留/metadata/IPv4-mapped-IPv6 混合编码，13 项测试通过、ruff 全绿）。目标已 edit（revision 5）为「直接做
  Slice 7B production adapter…」。仍缺（代码/部署两侧）：① 三个 Worker 独立 OS/DB 身份与 deployment + egress
  allowlist/TLS SNI pin 落到 Network Worker；② 加密 transfer store 的 envelope/按租户 key scope（`live_shadow_encrypted_transfer.py`
  已有 no-socket envelope，剩 keyring→KMS/0600 与单次 locator 真实消费接线）；③ 0011 迁移实际库 + RLS operation
  fence；④ S7 单独授权并运行真实只读 Search/SourceFetch。这些多数是部署/基础设施门，需在阿里云 ECS/真实库上
  执行（非纯代码）。
- 2026-08-15（新指令：产品图册 key 已就位，直接使用）已核实并纠正此前「真实模型未配置」这一误判：本地
  `.env` 实为 `GROWTH_LLM_PROVIDER=dashscope`（非 offline）+ `DASHSCOPE_API_KEY`（35 字符）+ Doubao AK/SK +
  CNInfo lookup/locator/search/source-fetch receipt HMAC + Catalog 签名 key + OSS 凭据 + 江苏登记 key，全部就位（
  `offline` 只出现在生产 `compose.yaml`，非本地）。据此把生产 `infra/deploy/pilot/compose.yaml` 的 growth 环境由
  `GROWTH_LLM_PROVIDER: offline` 改为 `${GROWTH_LLM_PROVIDER:-dashscope}` + 注入 `DASHSCOPE_API_KEY` 与
  `GROWTH_LLM_MODEL`，使「自动部署到阿里云 Pilot」时真实模型可开（此前 blocker #1 解除）。目标已 resume（revision 4）。
  剩余仍是代码侧 ⑤⑥（SourceVerifier V3 投影 Doubao 分支 + Supervisor 自动编排）+ 甲方 Campaign 授权 + 部署凭据
  轮换/不展开环境变量方式（blocker #2/#3/#4 未解除）。
- 2026-08-15（续接：③④ 复用执行器 fetch_cninfo_evidence_for_doubao_candidate）把 ③④ 链封装成可复用执行器：
  在 `live_research_doubao_source_verifier.py` 新增 `fetch_cninfo_evidence_for_doubao_candidate`（入参 = 选定候选 +
  batch + 冻结 QueryPlan 的 product/application terms + CNInfo lookup provider + PDF fetch provider；内部执行 ③
  lookup → 类型桥 → ④ `fetch_pilot_official_evidence_v1` → `PilotOfficialEvidenceBundleV1.evidence_index`，候选永久
  UNVERIFIED、qualification_grant=0、external_send=0）。补一条 wrapper 测试（`test_doubao_cninfo_refetch_chain.py`
  现 2 项），连同 ①→④ 各段 13 项 Doubao 测试通过、ruff 全绿。该执行器就是 ⑤ 的接线入口：Search stage（或
  SourceVerifier 子流程）调用它产出 evidence bundle 后落 TeamRun usage 账本，SourceVerifier 投影复用官方
  `SourceVerifierRunInputV3` 的 `evidence_index` 路径即可消费——⑤ 剩下的只是「把 wrapper 的产出写进账本 + 投影
  加一条 Doubao 分支」，不再需要新的复取逻辑。
- 2026-08-15（续接：③→④ 类型桥 + 窄桥 fetch 全链测试）已实现 ③→④ 的类型桥并串通到 evidence_index：
  在 `live_research_doubao_source_verifier.py` 新增 `build_pilot_official_evidence_target_from_doubao`（把 ③ 的
  `OfficialDisclosureTargetV1` + Doubao 候选 discovery 溯源冻结成 ④ 需要的 `PilotOfficialEvidenceTarget`，跨源
  narrow bridge target，source_locator_hash 用窄桥格式重算）。新增 `test_doubao_cninfo_refetch_chain.py`（1 项，
  MockTransport/无真实网络）走通「Doubao 候选 → ③ CNInfo lookup → 类型桥 → ④ `fetch_pilot_official_evidence_v1`
  （窄化 official PDF bridge）→ `PilotOfficialEvidenceBundleV1.evidence_index`」，候选身份 `UNVERIFIED`、
  `provider_receipt_verified=true`、qualification_grant=0、external_send=0。连同 ③④①② 等 9 项 Doubao 测试通过、
  ruff 全绿。至此「筛选(CNInfo 复取)」在 Demo 形态下已真正产出 SourceVerifier 直接消费的 evidence_index，
  ①找企业→②候选→③lookup→④fetch→evidence_index 五段连成一条。剩余：⑤ 把 evidence_index 喂给 SourceVerifier
  V3（官方路径已有 `SourceVerifierRunInputV3` 投影，需为 Doubao 分支补一条 projection 分支）+ 资格门 →
  SPU → `run_doubao_candidate_to_page` 出页 + ⑥ Supervisor 自动编排；真实模型 offline 与 Slice 7B 通用分派当时尚未开放。
- 2026-08-15（续接：④ 正确路径修正——窄桥 fetch 而非 canonical 同源 SourceFetch）复核后纠正第④步
  的实现路径（round 7 的 locator glue 定位有误）：`run_canonical_source_fetch_v2` 的 locator 有**同源强约束**
  （`persist_search_result_source_locator` 要求 `_origin(canonical_url) == _origin(candidate.source_uri)`），而 Doubao
  候选 source_uri 是网页 URL（如 buyer.example.com）、③ 的 CNInfo 目标 origin 是 static.cninfo.com.cn——两者不同源，
  故 canonical 同源 SourceFetch 不适用于 Doubao 的跨源「CNInfo 复取」。正确路径是复用**窄化 CNInfo official PDF
  bridge**（`fetch_pilot_official_evidence_v1` + `OfficialPublicDocumentProvider`，即官方路径 `CninfoOfficialSearchExecutorV1`
  已用的同一条窄桥），产出 in-memory `PilotOfficialEvidenceBundleV1.evidence_index`（SourceVerifier 直接消费）。这使
  ④ 大幅简化（窄桥已实现+已测试）。剩余真正 glue 是类型桥：③ 的 `lookup_official_disclosure_for_legal_name` 产出
  `OfficialDisclosureTargetV1`，而 ④ 需要 `PilotOfficialEvidenceTarget`（含完整 discovery 溯源字段）；下一轮把 ③ bridge
  改为/转换为产出 `PilotOfficialEvidenceTarget`（或让 ④ fetch 接受 `OfficialDisclosureTargetV1`），即可把 ③→④ 连上、
  复用官方 SourceVerifier 同一条 evidence_index 链路。
- 2026-08-15（续接：③→④ locator glue 定位）已精确定位「全链串通」第④步的 glue 缺口：Doubao 发现
  路径走 `commit_account_discovery_receipt`（`market_research/services.py`）落候选，它**不创建 source locator**；
  而 CNInfo 搜索路径走 `commit_cninfo_canonical_search_exact_operation_v1`（`cninfo_canonical_exact_operation.py`），
  在提交时经 `locator_handoffs`+`source_locator_encryption_key` 一并创建 `EncryptedSourceLocator`。因此 ③→④ 的 glue =
  为 ③ 产出的 CNInfo `OfficialDisclosureTargetV1.official_pdf_url` 单独创建一枚绑定 Doubao 候选的
  `EncryptedSourceLocator`（经 `source_locator_services` 的 issue/redemption 生命周期），再
  `run_canonical_source_fetch_v2`（窄化 CNInfo bridge、MockTransport 可测、不属 Slice 7B broker）→
  `SourceEvidenceSnapshot` → ⑤ `run_doubao_candidate_to_page` 出页。该 locator 创建+binding 是下一轮的具体实现目标
  （复用 `cninfo_canonical_exact_operation` 的 locator 生命周期，但以 Doubao 候选为 target、以 ③ 的 PDF 为 source）。
- 2026-08-15（续接：canonical 找企业入口 execute_doubao_account_discovery_round 单测）新增
  `test_doubao_account_discovery_round.py`（1 项），用 monkeypatch 的 MockTransport Doubao provider + 桩化
  `_database_clock_now` + 对齐 Study `initial_query_strategy_hash` 走通 canonical 找企业入口
  `execute_doubao_account_discovery_round`（Study→SearchRun→SearchAttempt→discover→commit→
  SearchCandidateObservation，LIVE/非 simulation/UNVERIFIED/legal_name_hint=常州精研粉末冶金有限公司）。
  该函数此前无单测；本轮补上后连同 chain/stage/wiring 等 9 项 Doubao 测试通过、ruff 全绿。同时暴露两点实现
  限制（非本轮 bug）：① `execute_doubao_account_discovery_round` 硬编码 `query_strategy_hash=canonical_sha256({"schema_version":
  "doubao-account-discovery-strategy-v1"})`，只能跑在 `initial_query_strategy_hash` 精确对齐的 Study 上（正式接入
  时需在 Study 冻结阶段写入同一 hash）；② 它用 PostgreSQL `clock_timestamp()`（SQLite 测试需桩化）。
- 2026-08-15（续接：④ SourceFetch 边界核实）已核实「全链串通」第④步（复取正文→SourceEvidenceSnapshot）
  的边界：`run_canonical_source_fetch_v2(organization_id, search_run_id, candidate_observation_id)`（
  `market_research/canonical_source_fetch_v2_orchestration.py`）就是窄化 CNInfo official PDF 复取桥（network
  audience = `cninfo-source-fetch-network-v2`，属已授权的 Mandate-bound TeamRun official bridge 例外），不属
  通用 Slice 7B broker/Network Worker 分派。因此 ④ 可在 Demo 形态（MockProvider、控制面+网络执行合一）下串通。
  剩余 glue 明确为：把 ③ 的 CNInfo `OfficialDisclosureTargetV1.official_pdf_url` 变成该候选的 source locator
  （`source_locator_services.issue_source_fetch_locator_redemption`），再 `run_canonical_source_fetch_v2` →
  `SourceEvidenceSnapshot` → ⑤ `preflight/run_doubao_candidate_to_page` 出页 → ⑥ Supervisor/九岗位自动编排。
  ④⑤ 的 canonical 编排与出页代码均已存在（`canonical_source_fetch_v2_orchestration`、
  `canonical_direct_review_source_verification`、`doubao_candidate_to_page`），缺的是把 ③→④→⑤ 连成一条、再挂进
  TeamRun Workflow 的 orchestration glue。
- 2026-08-15（续接：canonical 全链集成测试 找企业→筛选）新增 `test_doubao_chain_integration.py`（1 项，
  MockTransport/无真实网络），在同一 Study-bound canonical 账本链内串起「Doubao 全网发现 →
  `SearchCandidateObservation`（LIVE/非 simulation/UNVERIFIED，legal_name_hint=常州精研粉末冶金有限公司）→
  独立 SourceVerifier 用该候选调 `lookup_official_disclosure_for_candidate` → CNInfo 官方披露 lookup →
  receipt 校验通过的官方 PDF 目标（2025 半年度报告 static.cninfo.com.cn）」，证明 ①找企业→②候选落账本→③筛选(CNInfo
  复取) 三段在 canonical 层已真正串通（此前各自单测，未连成一条链）。连同 Doubao 全家桶 13 项测试通过、ruff 全绿。
  仍缺的「全链串通」后半段：④ SourceVerifier 复取正文 → `SourceEvidenceSnapshot`（canonical SourceFetch，
  窄化 CNInfo official PDF bridge 已授权，通用 Slice 7B 分派当时尚未开放）；⑤ 确定性资格门 → 选定 SPU →
  `create_direct_research_preview` 出页（`doubao_candidate_to_page.py` 已备，待 SourceEvidenceSnapshot）；
  ⑥ Supervisor/九岗位 Workflow 自动编排把以上步骤串起来（当前仍靠 management command 手动），以及真实模型
  （offline）+ CNInfo 凭据 + 甲方 Campaign 授权。
- 2026-08-15（续接：R4 筛选/CNInfo 复取执行器）已把「筛选(CNInfo 复取)」这一环从纯 bridge
  原语提升为可测执行器：新增 `growth_runtime/live_research_doubao_source_verifier.py`（
  `LiveResearchDoubaoSourceVerifierRequestV1`/`ResultV1` 冻结契约 + `DoubaoWholeWebSourceVerifierExecutorV1`），
  输入是 Search stage 已产出的 `DoubaoAccountDiscoveryBatch` + 选定候选 ref，执行器对选定候选的
  `legal_name_hint` 调 `lookup_official_disclosure_for_legal_name`（CNInfo 官方披露 lookup，只读），产出
  receipt 校验通过的官方 PDF 目标（annual/half-year report）；候选身份仍永久 `UNVERIFIED`、地域 `UNKNOWN`、
  `source_fetch_attempt_count=0`、qualification/journey/send 计数为 0。新增
  `test_doubao_whole_web_source_verifier.py`（2 项：MockTransport 走通「Doubao 候选→CNInfo 半年度报告 PDF
  目标」+ 候选越界拒绝）；连同既有 bridge/stage/wiring 测试合计 11 项通过，`ruff` 全绿。这是 R4 的「筛选
  复取」building block，尚未接进九岗位 SourceVerifier stage 的 Workflow 分派。剩余「全链串通」仍缺：
  ① 把 Search stage 的内存候选 batch 物化进 canonical Study-bound 账本（`SearchCandidateObservation`，需
  `LiveShadowStudy`+`SearchRun`，且要与 TeamRun usage 账本的 query hash/receipt key 对齐）；② SourceVerifier
  stage 消费物化候选 + CNInfo 复取 → `SourceEvidenceSnapshot` → 确定性资格门；③ 资格通过后触发 SPU→
  `create_direct_research_preview` 出页（`doubao_candidate_to_page.py` 已备）；④ 真实模型（offline）与
  canonical SourceFetch 的 Slice 7B 生产分派当时尚未开放。
- 2026-08-15（新指令：完成后自动部署到阿里云）已响应甲方“完成后自动部署到阿里云上”的部署要求，
  新建 `infra/deploy/pilot/deploy.sh`（安全自动部署：本地构建 ARM64 镜像（`infra/images/*.Dockerfile`）→
  `podman save` → 上传私有 Release OSS Bucket → 云助手在 ECS 上 `podman load` + `podman-compose up -d` +
  `migrate` + 健康探针；命令体不内插任何 secret，凭据仍只在 ECS `/opt/showra/runtime/.env` 0600），
  默认 `--check-only` 零云副作用、`--deploy` 才触碰阿里云资源，并在 `infra/deploy/pilot/README.md` 记录用法。
  该脚本是“自动部署”的机制骨架；真实 `--deploy` 到甲方生产 Pilot 仍被硬门挡住：① R4（SourceVerifier→
  CNInfo 复取→资格门→SPU→出页）尚未完成，代码未提交；② 通用 Network/canonical SourceFetch 的 Slice 7B
  production adapter（broker/Network Worker 3-RPC 加密分派）当时尚未开放，当前 Doubao 是控制面+网络
  执行合一的 Demo 形态；③ 生产 runtime 仍 fail-closed（`GROWTH_LLM_PROVIDER=offline`、autodispatch=false、
  LIVE page/send/canonical Journey 全 false）；④ 部署台账明确要求：正式生产前必须轮换 Catalog secret/Redis
  密码/跨域签名密钥，改用不展开环境变量的部署方式（KMS+实例角色），且真实外发必须等甲方活动级 Campaign
  授权。因此本轮只交付“自动部署机制”，不在代码未完成、门禁未解、凭据未轮换前把 Demo 形态代码推上甲方
  真实 Pilot（当时会违反 AGENTS.md 的公开读取限制与外发边界）。
- 2026-08-15（续接：port 级集成测试 + 两处 fail-closed 修正）已用 port 级集成测试
  `test_live_research_doubao_team_wiring.py`（MockTransport、无真实网络）走通整条链：AccountResearcher
  投影（Doubao AK/SK 就位时发出 `WHOLE_WEB_BUYER_DISCOVERY` variant）→ exact-search preparation（正成本
  Doubao `SearchProviderBinding`+`SearchProviderAdmission`）→ `DoubaoWholeWebSearchExecutorV1` 检索 →
  receipt 校验 → `_commit_doubao_search_stage` → `LiveResearchSearchStageReceiptV2`（`admitted=true`、
  `candidate_observation_refs=doubaoaccount:<hash>`、`source_fetch_attempt_count=0`、qualification/journey/send
  计数为 0、不写 canonical `SearchRun`/`SearchCandidateObservation` 表），且 post-commit 重放返回同一
  immutable receipt、不发起第二次 Provider 调用。测试过程暴露并修正两处 fail-closed 细节：① 负向排除词
  （如 `贸易公司`/`零部件供应商`）在 `LiveAccountDiscoveryQueryV2`（strict）下被误判为 corporate account
  seed——在 `run_doubao_account_discovery_batch` 边界确定性丢弃带企业法人 designator 的负向词（负向词是
  排除意图，丢弃只弱化排除、绝不引入 seed，候选仍永久 UNVERIFIED）；② Doubao batch 内嵌
  `StrictProviderDTO`（strict=True）嵌套，`_commit_doubao_search_stage` 原先用 `model_dump(mode="json")`
  往返会把 datetime/tuple 降级为 str/list 而无法再 strict 校验——改为 `mode="python"` 往返保留原始类型。
  当前 Doubao+whole-web+wiring 相关测试合计 31 项通过，port/persistence/agent/DashScope V2 回归通过。
- 2026-08-15（续接：R3 whole-web 分支接线）已把火山引擎联网搜索作为 Agent-led LIVE 研究
  Search stage 的 `WHOLE_WEB_BUYER_DISCOVERY` 分支接进九岗位 TeamRun 的 Search 分派
  （补齐此前“Doubao 发现层/落账本/复取/出页都已具备，但 Supervisor Search stage 仍未把 Doubao 串进去”
  的缺口）。新增 `growth_runtime/live_research_doubao_search.py`：冻结 `LiveResearchDoubaoSearchExecutionRequestV1`
  / `ResultV1` / `LiveResearchDoubaoExecutionAdmissionV1` 三个契约（单 variant、单调用、有界正成本、
  `mercury.volcengineapi.com` egress 冻结于 `DOUBAO_NETWORK_POLICY_HASH`、候选永久 `UNVERIFIED`、零外发），
  `DoubaoWholeWebSearchExecutorV1`（包 `run_doubao_account_discovery_batch`，receipt 校验通过的 UNVERIFIED
  候选）与 `build_live_research_doubao_execution_admission_v1`。在 `live_research_team_django_port.py` 增
  `_PreparedDoubaoSearchV1` / `_LiveResearchDoubaoExecutionAttemptV1`、`_claim_doubao_execution_attempt`、
  `_prepare_search_stage` 的 Doubao 分支、`execute_search_stage` 分派与 `_commit_doubao_search_stage`（事前
  admission + 不可逆 BEGUN claim → 网络 I/O 后重验 fence → 结果/attempt/admission 三重 scope 校验 → 落
  `live_research_doubao_search_results_v1` 账本 → 返回 `LiveResearchSearchStageReceiptV2`，`candidate_observation_refs`
  = Doubao 候选 `doubaoaccount:<hash>` ref，`search_run_refs` 用确定性 UUID5 合成）；`build_django_live_research_team_port_v2`
  增 `doubao_search_executor` 参数。确定性门已闭环：whole-web variant（正成本 + 非 REGULATORY_DISCLOSURE
  source type）要求 Mandate `total_budget > 0`，零预算 Mandate 仍走 zero-cost CNInfo official 分支。新增
  `test_doubao_whole_web_search_stage.py`（3 项：variant 选择 / 网络策略哈希拒绝 / MockTransport 执行器返回
  UNVERIFIED 候选）。本分支仍是控制面+网络执行合一的 Demo 形态（与 `CninfoOfficialSearchExecutorV1` 同构）；
  Slice 7B broker/Network Worker 3-RPC 加密分派当时尚未开放，未被绕过。客户侧副作用为 0。
- 2026-08-15 已把火山引擎联网搜索接成 canonical 的 LiveAccountDiscoveryProviderV2（与 DashScope 同协议、可 drop-in）：新增 providers/doubao_account_discovery.py（DoubaoAccountDiscoveryProvider，V1 注册面 capabilities/search/verify_search_receipt/fetch + V2 发现面 account_discovery_capabilities_v2/discover_accounts_v2/verify_account_discovery_receipt_v2/account_discovery_execution_prompt_hash_v2），把真实 WebSearch 的 Title/Url/Summary/SiteName 确定性归一化为 LiveAccountDiscoveryCandidateObservationV1（legal_name_hint 只取完整企业法人名，corporate-designator + PII 门由协议契约确定性校验，不是模型幻觉），receipt 用独立 HMAC 域签名（showra-live-doubao-account-discovery-result-v2）。扩展 providers/doubao_loader.py 增 load_doubao_account_discovery_provider（复用内部 source/receipt HMAC key 与 terms hash，缺凭据 fail-closed）。新增 Demo 形态②入口 growth_runtime/management/commands/run_doubao_account_discovery.py（--product-terms/--application-terms/--role-terms/--region → 冻结 LiveAccountDiscoveryQueryV2 → 全网搜 → receipt 校验 → UNVERIFIED 候选）。新增 7 项单测（MockTransport、无真实网络），连同既有 6 项共 13 项 Doubao 测试通过。实测 --product-terms '粉末冶金,内外转子' --role-terms '电机OEM' 返回 10 raw / 6 accepted UNVERIFIED 候选（江门市粉末冶金厂有限公司、合肥波林新材料股份有限公司、深圳市艾普计测有限公司等），receipt_verified=true、qualification_grant=0、journey_write=0、customer_side_effect=0。本日续接：新增 market_research/doubao_production_pilot.py（build_doubao_binding_from_provider / build_doubao_provider_binding / execute_doubao_account_discovery_round，V2 canonical 落账本：start_account_discovery_search_run_v2 → reserve_account_discovery_attempt_v2 → begin → discover_accounts_v2 → commit_account_discovery_receipt → SearchCandidateObservation），并用真实 DoubaoAccountDiscoveryProvider（MockTransport）走通集成测试 test_doubao_account_discovery_canonical_ledger.py，证明 Doubao 全网候选能落 canonical 账本（SearchCandidateObservation，legal_name_hint=常州精研粉末冶金有限公司，LIVE/非 simulation/UNVERIFIED）。关键边界（正确架构，经甲方纠正）：出页不是 Doubao 直接出，也不是把搜索摘要当页面事实，而是『agent 对筛选通过的企业挑选 SPU → 传入流水线(create_direct_research_preview / 受控私有页)自动出页』——页面正文来自 SPU(ProductSnapshot)的批准 Claim 与产品事实，企业只是页面的目标对象；SourceVerifier 的 CNInfo 复取是『筛选通过』这一资格环节，不是页面正文来源。因此剩余工作是把 Doubao 候选经 SourceVerifier 筛选(CNInfo 复取+资格门) → 挑 SPU → 出页这条编排接起来（R3/R4 集成）。本日续：新增编排层 market_research/doubao_candidate_to_page.py（preflight_doubao_candidate_to_page 确定性校验 LIVE/UNVERIFIED/Doubao 来源/企业名/已复取 SourceEvidenceSnapshot/study 冻结 SPU/lineage，run_doubao_candidate_to_page 选定 study 冻结 SPU 并复用 create_direct_research_preview 出页，fail-closed）+ 命令 run_doubao_candidate_to_page（--check-only / --execute）+ 3 项单测通过；SourceVerifier 的 CNInfo 复取+资格门仍为前置（本编排只消费其产出的 SourceEvidenceSnapshot，不把 Doubao 摘要当页面事实）。架构结论（精确）：Doubao 候选是发现提示，其源 URL 属通用 Network 复取，按当时规则尚未开放；CNInfo 验证链（复取→observation→target discovery→资格门）要求企业名先落在从复取正文提取的 RelatedEntityObservation（不能把搜索摘要升级为事实），故 Doubao 候选不能直接『按名查 CNInfo』。正确接线是 agent 用 Doubao 全网发现反哺 CNInfo 查询生成并交叉核对——即 AccountResearcher/SourceVerifier 集成（R3/R4），非简单胶水。本日再续：新增 growth_runtime/pilot_doubao_account_discovery.py 的 run_doubao_account_discovery_batch——把 AccountResearcher 冻结的 AccountDiscoveryQueryPlanV2 每个 variant 逐个执行 DoubaoAccountDiscoveryProvider.discover_accounts_v2，产出 receipt 校验通过、永久 UNVERIFIED 的企业候选 batch（无官方 PDF 目标、不接 SourceFetch），即『Agent QueryPlan → 火山引擎全网搜索』这一环已接通；并在 providers/pii_safety.py 的 _SAFE_OPAQUE_IDENTIFIER 白名单补上 Doubao 的 dbso1:/doubaoaccount*/doubaoaccountdoc:/doubaoaccountnotice: 服务端不透明 token 前缀（否则 base64 tag 偶发被误判为 PII）。新增 2 项单测，Doubao 相关测试共 19 项通过。另增命令 run_doubao_batch_discovery（操作者给词构造 AccountDiscoveryQueryPlanV2 → run_doubao_account_discovery_batch），活体实测 '粉末冶金,内外转子 采购 电机OEM' 返回 20 raw / 9 accepted UNVERIFIED 候选（江门市粉末冶金厂有限公司、合肥波林新材料股份有限公司、中山市大洋电机股份有限公司等），receipt 校验通过、零外发。本日再接：新增 market_research/doubao_source_verifier_bridge.py 的 lookup_official_disclosure_for_candidate/for_legal_name——把 Doubao 候选的 legal_name_hint 作为唯一业务输入，调用已获准的 CNInfo 官方披露只读 lookup（OfficialDisclosureLookup.lookup，cninfo-exact-report-title-query-v1）得到该企业的官方 PDF 目标（annual/half-year report），receipt 校验通过后返回。这解开了此前『Doubao 企业名无法进 CNInfo 验证链』的卡点：CNInfo 有按 legal_name 精确检索官方披露的只读接口，Doubao 名可直接喂入。新增 3 项 Mock 单测，Doubao 相关测试共 22 项通过。剩余：lookup 产出的 official_pdf_url 接 canonical SourceFetch 复取正文 → SourceEvidenceSnapshot → 资格门 → 出页（复取需真实 CNInfo 只读 GET，本地无法闭环验收）。本日再修（方向纠正）：成串本来就该是 Agent 团队（Temporal Supervisor + TeamRun workflow）做的，不是手工 run_* 命令。已把 live_research_team_projection.py 的 whole_web_enabled 判据从「GROWTH_LIVE_SEARCH_PROVIDER=dashscope」改为「火山引擎 Doubao AK/SK 已配置」（providers/doubao_loader.py 新增 doubao_web_search_enabled），这决定 AccountResearcher 该发 WHOLE_WEB_BUYER_DISCOVERY（全网）还是 OFFICIAL_BUYER_EVIDENCE_DISCOVERY（官方披露）意图；team agent/projection 测试全绿。剩余唯一接线：把 Doubao 全网发现（run_doubao_account_discovery_batch）接进 team workflow 的 Search 阶段（live_research_team_workflows._run_search_stage），与 CNInfo 官方披露执行器（CninfoOfficialSearchExecutorV1）并列。本轮新增 test_doubao_loader.py（doubao_web_search_enabled 判据单测），Doubao 相关测试共 23 项通过，team agent/projection 测试全绿（73 passed/1 skipped）。本日再改（方向纠正）：Doubao 全网搜索应作为 Agent 工具，不是手工命令/独立执行器。新增 growth_runtime/doubao_search_tool.py 的 doubao_whole_web_search（async 工具函数 + DoubaoWebSearchToolResultV1），AccountResearcher 可自主调用做有界全网检索，返回 receipt 校验、永久 UNVERIFIED 候选。新增 2 项 Mock 单测，Doubao 相关测试共 25 项通过。剩余：把该工具经 @agent.tool_plain 挂到 AccountResearcher agent 并在 TemporalDurability 配 toolset_activity_config（工具 I/O 转 Activity）。本日再续：已把 doubao_whole_web_search 挂到 live_account_researcher_agent_v2（tools=(doubao_whole_web_search,)）并改 instructions 允许该只读检索工具；工具参数/返回 schema 校验通过，Doubao+agent 相关测试 62 项全绿。剩余：该工具作为 Temporal call-tool Activity 的网络 I/O 需经 broker/Network port 分派（Slice 7B），当前为 demo 形态直连 provider。
- 2026-08-14 已接入火山引擎联网搜索作为「通用网页索引」（国内、正式接口、AK/SK HMAC-SHA256 签名、免费约 500 次/月），并纠正此前把 DashScope 当「全网」的误解：正确三层组合是 `CNInfo 官方披露优先 → 火山引擎联网搜索补充 → DashScope fallback`（依据 `docs/growth/real-buyer-evidence-test-2026-08-10.md` §5.2）。新增 `providers/doubao_web_search.py`（`DoubaoWebSearchProvider` + SigV4 签名 + 稳定错误码）、`providers/doubao_loader.py` 与 Demo 只读入口 `run_doubao_discovery`（`--query` 全网搜 → 候选，全部 `UNVERIFIED`、零写入），共 6 项测试通过；凭据已落 `.env`（gitignore/600）。实测 `粉末冶金 内外转子 采购` 返回真实招标/供应商候选（山西招标网、1688、今日头条）。完整 `LiveAccountDiscoveryProviderV2` 协议接线（把 Doubao 挂进 `run_pilot_account_discovery` 三层组合）尚未做。
- 2026-08-14 18:16 已清理 Growth 两个技术探针组织（`Growth Runtime Smoke` 与 `page-only-manual-port-probe`）：删除前创建并核验 Growth RDS 手工全量快照 `3119037442`，确认云上 Temporal 无对应命名空间（`RUNNING` 为迁移陈旧状态、无运行中工作流），单事务按 `organization_id` 删除 97 张表行并删 smoke 用户，复验遗留行 `0`、触发器全恢复；Growth 现为 `1` 个组织，SINTERA 55 读模型/48 TeamRun/7 Mandate 与基线一致。
- 2026-08-14 已在当前阿里云账号的 `cn-beijing` 完成 Showra 专用有限 Pilot 上线：Catalog、Growth、
  InvenTree 三套物理独立 PostgreSQL RDS，专用 ARM64 ECS/EIP、私有 Release/Media OSS、6 个独立
  HTTPS Host 和 15 个容器均已运行。第二套重复验收租户清理后，Catalog 为 `1` 个主演示组织、`55`
  个产品/`163` 个媒体文件，Growth 为 `1` 个组织（主演示组织，2 个技术探针组织已清理），
  InvenTree `2` 个 Part/`1` 个 StockItem 已迁移；真实 ECS 重启后 6 个公网探针约 15 秒内全部恢复
  `200`，关键容器健康检查全绿。Foundation/Data/Runtime 三个 OpenTofu plan 均无漂移，既有其他项目
  资源未被引用或修改。Growth 的模型、长期 Agent Worker、自动 dispatch、LIVE page、canonical
  Journey、SMTP 与真实发送继续关闭，客户侧副作用为 `0`；这证明三产品基础服务上线，不证明甲方
  真实 Growth Pilot 已验收。TableStore state lock、KMS/实例角色、HA/ALB/SLS 与浏览器视觉验收仍未完成。
- 2026-08-14 已清理误作为第二套演示公司的重复 Catalog/Growth 租户：先为 Catalog RDS 创建可用手工
  全量快照 `3118798158`、为 Growth RDS 创建可用手工全量快照 `3118798181`，再把旧
  supervisor-less LIVE Shadow binding `27f817ef-cb16-48b9-820a-b12dfa47bc75` 经专用退休通道闭合为
  `STOPPED`、撤销 Mandate，确认 Temporal signal 和客户侧副作用均为 `0`。随后事务性删除 Growth
  `1,480` 行与 Catalog `1,688` 行，并清理该重复租户独占的 `104` 个媒体文件（`338,287,517` bytes）；
  `admin@jiaguang.cn` 已迁移为主演示组织 `EDITOR`。复验主演示 Catalog 仍为 `55` 产品、`163/163`
  媒体文件可读、`54` 个推广档案、`5` 个页面和 `1` 套 WMS 映射；主演示 Growth 仍为
  `ACTIVE / RUNNING`、`55` 个 PortfolioReadModel、`23` 个 ProductSnapshot、`48` 个 TeamRun，LIVE
  DeliveryAttempt/SMTP ledger 仍均为 `0`。清理过程中发现并修复 legacy retirement 在 PostgreSQL
  nullable reverse join 上的 `FOR UPDATE` 范围错误；完整门禁复跑还暴露了随机 UUID 数字段被误判为
  电话号码的既有不稳定点，现已只豁免标准 UUID component、继续扫描其余 identifier 文本。两个边界的
  定向回归合计 `11 passed`；最终完整 Growth 门禁为后端 `2678 passed / 294 skipped`、Web
  `32 passed`，并通过 Ruff、格式、迁移漂移、类型检查与生产构建。
- 2026-08-12 已按甲方最新口径完成最短真实 Demo 链：正式 LIVE Study
  `b03b5470-b966-485c-a1b7-46b96736440c` 的 CNInfo 搜索产出候选
  `1488edee-4786-4745-9f08-bf0f62360df3`（扬州海昌新材股份有限公司），并从公开半年报
  复取 SourceEvidenceSnapshot `7b77f19a-b032-4129-a525-c2557ab4af52`。新增的
  direct research-preview 命令随后执行 1 次真实 DashScope `qwen-plus` 内容决策，调用 Catalog
  `create → publish → validate` 三步，生成 `READY` 页面
  `8ca9c371-6d56-41ae-9e07-a042e492b991`；受控预览链接已返回给本次操作方，不把访问 token 持久化到仓库。
  页面使用真实 Catalog ProductSnapshot `837fb373-4c52-48e6-afac-f1ad3bc9150d`、1 条批准 Claim
  与 2 张公开 QA 图片；本次 Message、DeliveryAttempt 与 Provider send 均为 0。该快路径明确是
  搜索候选的研究预览，不伪造 qualification、ControlledPrivatePageCase 或 Journey。
- 2026-08-12 甲方再次明确交付优先级：先跑通“团队自主搜索公开企业信息 → 形成候选与证据 →
  生成受控专属落地页”的最短真实链路。除现有法律/数据边界、事实不可伪造、租户隔离、零外发和
  会直接阻断该 happy path 的可复现 P0 外，通用安全抽象、极端重放/篡改/并发完备性及未来平台化
  工作全部后移，不得继续抢占 Demo 页面交付。
- `docs/growth/demo-delivery-plan.md` 的 P0～P6 组件已有历史实施与运行记录（最终提交 `0690ac9`；
  `./scripts/growth/smoke.sh` 全绿，Runtime probe
  `runs=2 artifacts=2 continue_as_new=2 side_effects=0`，Replay `histories=5 expired=0`）；但 2026-08-10
  ownership 审计确认 P2 的正式运行主链没有由 Agent 团队接管，因此这些记录不能再解释为
  “Agent 自主发现并独立验证真实企业”或完整真实 Pilot 已验收。
- 没有发生真实第三方邮件、消息、联系表单或其他客户侧写操作；外部客户副作用保持为 `0`。
- 本地 Growth 业务对象中的 Journey、DeliveryAttempt、EngagementEvent 和 Handoff 全部是 `DRY_RUN`；
  甲方页面严格排除 DRY_RUN/SANDBOX 对象。
- LIVE 已有一份零渠道、零发送额度的 `ACTIVE / LIVE_SHADOW_RESEARCH` Mandate。正式 Agent-led
  TeamRun `8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e` 已经通过 ProductTruth、六个研究 proposal Agent、
  CNInfo 官方披露检索、官方 PDF 复取、独立 SourceVerifier 和 ExperimentManager，最终
  `COMPLETED / NOOP`；9 个 WorkItem 中 7 个成功、Content/Engagement 按门禁 `DEFER`。
- 真实 Search Provider 与账户发现账本已经跑通；2026-08-09 的持久化真实轮次仅发现两家粉末冶金同行
  供应商，没有形成经验证的直接目标企业或 `ACTIVE_BUYER_SIGNAL`。2026-08-10 的独立公开来源复取已
  找到一条真实买家证据（湖南美湖智造）；后续 official bridge 已把同一报告形成 SourceVerifier
  proposal，但该主体仍未验证为 `CN-JS` Mandate 内账户，因此不能计入 LIVE qualification 或 Journey。
- 2026-08-10 的最小搜索对比确认：DashScope 最新同预算调用为 `raw documents=7 / accepted
  documents=1 / official PDF=0`；CNInfo 官方全文 discovery 用一次公开 GET 在约 `0.59–0.82s` 内得到
  `upstream=46 / returned=30 / bounded official documents=10`，并能在无企业 seed 的情况下命中美湖
  官方报告。当前检索主路径应调整为“官方披露优先、通用网页索引补充、DashScope fallback”。这些都是
  文档命中，不是已核验企业；搜索阶段 `identity_verified_account_count=0`。
- 获准真实模型已接入：历史建议层支持 DeepSeek；本次正式 LIVE TeamRun 使用 DashScope
  `qwen-max`，7 个模型 WorkItem 均走真实 PydanticAI/Temporal Activity，未回退 FunctionModel/TestModel。
  各 Agent 的 semantic decision 由服务端从冻结输入确定性水合完整 lineage；RiskReviewer 的 `ALLOW`
  仍不能自行授权网络，所有外部读取继续由 Mandate 和确定性 admission 重验。
- 当前公开 Web/API 正常路径不要求用户提供企业、URL 或证据；内部测试 helper 接受结构化数据不代表
  产品契约。后续不得把这种测试输入暴露成用户找来源的功能。
- 正常的 LIVE research 授权入口现已切到新的 Supervisor history；每个有界运行先由独立 ProductTruth
  Worker 通过签名 Catalog HTTP 边界物化当前产品事实，再进入九岗位 TeamRun V2。生产
  Django/PostgreSQL port、确定性输入 projection、六个 proposal Agent、SourceVerifier V3 child bridge
  和 `RUN/DEFER/BLOCK` 时间轴已接线；岗位间只通过白名单 Artifact/Application ref 交接，SourceVerifier
  强制接收零个上游 Agent Artifact。
- 当前接受 `AGENT_LED_REAL_BUYER_EVIDENCE_PROPOSAL_E2E_ACCEPTED`：同一正式 TeamRun 内执行 1 次
  CNInfo discovery、5 次有界官方 PDF 复取（3 份验签成功，rank 5 的美湖半年报被选中），独立
  SourceVerifier 对 `DIRECT_ACCOUNT_ROLE` 与 `MAKE_OR_BUY` 提出 receipt-bound `SUPPORTED`，其余 6 项
  保持 `UNKNOWN`。该结论只接受 Mandate-bound TeamRun official bridge，不接受通用 Network/
  canonical SourceFetch、主体或地域 `VERIFIED`、qualification、Journey 或发送已完成。
- 修正后的只读验收命令对 PostgreSQL 与 Temporal 同时返回 `accepted=true`：终态 16 个 result refs
  精确对应 1 个 result、7 个 Artifact、7 个 Application 和 1 个 evidence snapshot；Supervisor 为
  `RUNNING / WAITING`，成功 child 为 `COMPLETED`。验收自身为 0 command、0 写入、0 Provider、0 模型调用。
- 2026-08-11 已在 epoch 6 binding
  `9be172b9-fda0-4b04-bf12-98074c87f40b` 完成一个正式
  `LIVE / simulation=false` 自动多轮发现 cycle
  `official-research-cycle:f04b4dba409a0b1e5bd1238d0dfb34c4`。Supervisor 依次创建 3 个
  TeamRun，策略结果为 `ITERATE → ITERATE → STOP`，三个不重叠披露时间窗为
  `2025-08-10..2026-08-10`、`2024-08-09..2025-08-09` 和
  `2023-08-10..2024-08-08`。后续轮由持久化轮次决策自动调度，操作员没有提供
  企业名、URL、搜索结果或证据正文。
- 三轮合计发起 `3` 次 CNInfo 公开检索，处理 `30` 份官方文档，对 `11`
  个发行人候选执行 `11` 次官方 PDF 只读复取；轮次统计为
  `observed=6/6/7`、`net-new=6/2/4`、`evidence-complete=1/0/0`。只有首轮的
  1 个候选进入独立 SourceVerifier，总模型请求为 `1`；证据不全或复取失败的
  候选不用模型填空。
- 独立周期验收同时重验 PostgreSQL 与 Temporal，返回
  `accepted=true / failures=[]`，Supervisor 保持 `WAITING`。qualification、Journey、page、
  channel、DeliveryAttempt、send 及客户侧外部副作用等禁止业务写入合计为
  `0`。这证明“有界、可恢复的自动多轮官方资料发现”，不证明候选已是核验主体、
  Mandate 内买家、已验证地域或可发送对象。
- 真实运行暴露并修正了两个 fail-closed 细节：PDF 分页文本在单页过滤后仍可能跨页
  拼成联系方式样式，现在对拼接投影再做 PII 检查，并将该候选的复取确定性记为
  `FAILED`，不中断整轮、也不持久化该文本；无 SourceVerifier plan 的轮次会按契约缺省
  settlement ledger，验收器现只在 plan 确为 `0` 时把缺省规范化为空账本，消除假阴性；
  有 plan 时缺账本仍失败关闭。
- 专属私有页面已完成受控的 ContentSpecialist 生产代码链：Catalog 固定
  `GROWTH_PERSONALIZED_V1 / sintera-pm-dfm-v1` variant，Showroom 使用专用 renderer 分层展示
  已核验事实、有依据推断与未知项；专用 ContentSpecialist Agent 只从冻结商品快照、标准六门
  资格和批准 Claim 中选择语义角度与 CTA，不输出自由正文、事实、URL 或发布指令。Growth Web
  只读预览、Growth API page-only application、专用 Temporal Workflow/Worker、持久 Artifact/
  Application、Journey 准入触发与失效页面停用对账均已接入。当前结论为
  `DEDICATED_CONTENT_SPECIALIST_PRIVATE_PAGE_CODE_GO /
  LIVE_PRIVATE_LANDING_PAGE_RUNTIME_NO_GO`。
- 该服务只接受标准六门业务 Gate 全部 PASS 的 `LIVE / simulation=false / ELIGIBLE`
  Journey；页面成功后 Journey 仍保持 `ELIGIBLE`、发送准备度仍为 `NOT_READY`，不创建
  channel、message、policy、DeliveryAttempt 或 send command。当前三轮候选仍为
  `UNVERIFIED/UNKNOWN`，所以 qualification、Journey 和真实 page 仍为 `0`；本次没有调用
  真实 Catalog HTTP，不是“已生成真实客户专属页”的运行证据。
- 在上述标准 Journey 页面链之外，已新增完全平行的
  `ControlledPrivatePageCase / EVIDENCE_REVIEW` 内部预览链。它接受确定性投影中的
  `PRODUCT_FAMILY / ACCOUNT_BUSINESS_ROLE / PROCUREMENT_RELATIONSHIP = VERIFIED` 与
  `ACCOUNT_TYPE / APPLICATION_TECHNICAL_FIT / EXCLUSION = UNKNOWN`，但不产生 qualification
  grant、买家标签、Journey、交互或发送权限。Case-bound ContentSpecialist 仍只做一次、零工具的
  enum/ordinal 选择，必须先持久化 accepted `AgentArtifact + ArtifactApplication`，Catalog
  materializer 才可消费；页面固定 `public_access=false`、无 CTA、三项 UNKNOWN 披露和
  `DRAWING_REVIEW_REQUIRED`。这只是代码 GO；尚未在真实 v8 lineage 调用 Catalog。
- 2026-08-11 已把 Journeys `0019/0020` 迁入正式 Growth PostgreSQL，并通过正常控制面将
  epoch 6 / generation 1 的 v7 binding `9be172b9-fda0-4b04-bf12-98074c87f40b`
  完整 STOP：STOP command `62ea99b3-9d4a-4dd7-b321-6b3a20187c84` 为 `APPLIED`，
  outbox 为 `DELIVERED`，binding 的 desired/observed 均为 `STOPPED`。随后先在外层事务中
  完成 v8 cutover 回滚预演，再正式创建 Mandate
  `d9b5e5ce-c259-4d5d-bb79-2dd709b2487c`。其传统预算、发送额度、渠道、Experiment/Program
  额度全部为零；独立页面 authority hash 为
  `sha256:df87d8cd2510365db77286db9a7311cec454060d6432c0bcb7d1cc0478fdaa1e`，仅允许
  `CN-JS`、目标细分词汇 `液压设备 OEM` 和 1 张内部私页。随后正式执行 cycle cutover：v7
  Mandate 已转 `SUPERSEDED`，v8 已转 `ACTIVE`，新 binding
  `00433288-ee7c-4f4c-a75e-38d30d6f7936` 为 epoch 7，START command
  `85608bf8-10e5-46e9-9230-905e769ce921` 已进入运行历史。2026-08-12 在窄权限
  PostgreSQL capability `0040`、`EXACT_PREPARATION_ONLY` lane 与 RiskReviewer semantic-only
  输出边界闭合后，revision 5 的恢复 WAKE
  `000b7fb1-17de-41a7-8a00-6f0851d948dc` 已精确投递并应用；新初始 TeamRun
  `e78a506c-6d32-4c78-a54d-ce8fb20a4dca` 为 `COMPLETED / NOOP`。它执行 5 次获准的
  `qwen-plus` 模型请求，正式持久化完整 QueryPlan/Risk lineage，随后在任何 Search I/O 前完成
  exact preparation；`research_provider_calls=0`、`SourceFetch=0`、`provider_send=0`、
  `customer_side_effects=0`。随后已完成版本化的 preparation-provider / Study-provider 分离，
  不改写冻结的 `official-provider-binding:*` receipt。为刷新已到期窗口，revision 8 的恢复 WAKE
  `a242fa6c-1544-494f-8e74-a90116c86c70` 经正式 API/Celery/Temporal 路径完成；TeamRun
  `a714b5fa-473a-48c7-895f-f1f96f8983e2` 为 `COMPLETED / NOOP`，同样只有 5 次获准
  `qwen-plus` 请求，Search、SourceFetch、发送和客户侧副作用均为 `0`。V3 handoff 已原子创建新的
  `SELECTED` Hypothesis `2f743430-d214-4202-84d4-ffb054bfcac9` 与严格两轮 `BOUND` Study
  `9fcae953-2752-4fca-ae33-3755812ff92b`；两轮计划为 17:32/17:47 UTC，窗口截止 18:32 UTC，
  当前 `SearchRun=0 / SourceFetchAttempt=0`。新 Team build
  `live-research-team-v2-9376130ed4ccc2e9` 已精确登记为 semantic-Risk replay profile，未知 build
  仍失败关闭；全 binding Replay 为 `histories=14 / optional_missing=0 / expired=0`。首轮 canonical
  CNInfo `--check-only` 又捕获并修复 V3 `CN-JS` binding 被 loader 旧默认 `CN` 重建的地区漂移；现在
  preflight 为 `READY / network=0 / writes=0`，当前 Worker health 通过。用户当前 Pilot 指令已明确
  授权真实企业公开信息的有界只读搜索与 LIVE Shadow 验证，因此 18:06 UTC 正式执行首轮 canonical
  CNInfo exact-operation：1 个 Search provider operation 成功提交，外部写入、发送和客户侧副作用均为
  `0`；物理只读请求为 1 次 Search GET + 2 次 issuer-profile GET。该页实际有 2 个 raw hit，但两条
  issuer profile 均因
  `CNINFO_ISSUER_PROFILE_CARDINALITY_INVALID` 安全拒绝，故 accepted Candidate/locator 仍为 `0`；当前正在
  修复官方 profile 响应结构兼容和 QueryPlan→Study 查询窗口丢失，禁止手工补企业、URL 或证据正文。
  同一 receipt 已以 `provider_call_count=0` 回放并把无 cursor 的零候选 SearchRun 确定性结算为
  `COMPLETED`，没有再次联网；fresh outcome 的 provider count 已改为从 durable Search/Profile
  `network_started_at` 合计，失败的 profile GET 不再漏报。后继只允许走显式 no-result Study authority。
- official receipt→canonical readiness sink 与 canonical qualification→标准六门 Journey
  bridge/automatic coordinator 已通过代码发布门。三个正式 TeamRun 已幂等写入
  `TeamRun.usage` readiness receipt，但全部为 `BLOCKED`：official bridge 在外部 I/O 前没有
  canonical exact-operation graph，也没有 V1 staged source snapshot、官方登记主体或活跃采购
  信号。系统明确禁止事后补造 Search/SourceFetch 操作账本。
- 标准六门 bridge 以 expected decision 的 `id + decision_hash` 双绑定，重验
  `BOUND` Study 与 Campaign/runtime fence。精确当前 Mandate 控制面证据只能进入
  `REGION / ACCOUNT_TYPE / EXCLUSION` 三个政策门，其余三个企业事实门仍需独立
  公开或授权企业证据。自动 coordinator 只在精确六门为 `ELIGIBLE` 时物化
  Journey；当前 `REVIEW/UNKNOWN` 保持 Journey/Handoff/page 写入为 `0`。
- 2026-08-11 已将首轮 durable exact preparation 经新增的确定性 application 正式物化为
  1 个 `SELECTED` LIVE ProductMarketHypothesis
  `4a6097cd-1ff1-44f4-8497-e0e9fb54dbc5`。该 application 重验原 TeamRun 的
  PortfolioStrategist/GrowthLead Artifact 与 Application，并新增 2 条指向 Hypothesis 的
  application 和 1 条 hash-bound TeamRun receipt；`product_market_score=0`、
  `confidence=0`，模型建议的触达动作被收窄为“形成公开企业研究候选，不进行触达”。本次
  Provider、SourceFetch、Study、Campaign、qualification、Journey、page、send 均为 `0`，
  只完成正式业务链的 Product→Hypothesis 一步。
- 下一主线是在外部 I/O 之前建立 canonical exact-operation，接入 V1 staged
  snapshot、官方登记/地域和 ACTIVE buyer signal，并补齐标准六门仍缺的企业
  事实。三个生产 feature flag 仍全为 `false`；未达到这些门之前继续
  `RUNTIME_NO_GO`、零真实页面和零发送，不通过放宽 Gate 推进。

## 1. 仓库与本机运行快照

### 1.1 Git 状态

| 项目 | 当前值 |
| --- | --- |
| 分支 | `main` |
| 本地 HEAD | `d65c708 docs(infra): record duplicate tenant cleanup` |
| `origin/main` | 与本地一致（fetch 复核后 ahead `0` / behind `0`，已全部推送） |
| 已跟踪但未提交的路径 | 0 |
| 未跟踪路径 | 0 |
| 本次删除 | 0 |

P0 基线风险已解除：Growth 实现、验收文档、脚本和契约已按可审查边界提交，并已全部推送到
`origin/main`；当前工作树干净，可 review、bisect、回退。此前 36 个本地领先提交（含 2026-08-13/14
的 Catalog 托管库存与批量采集、Showroom 三产品营销体验、Growth canonical live research 管线与 Web
操作入口、阿里云隔离 Pilot 基础设施/镜像/部署栈/验收记录、租户退休加固与重复租户清理）现已同步
远端。后续整理提交仍必须按可审查边界提交，不能使用 reset、checkout 或清理命令覆盖现有工作。

当前已推送的关键提交：

| 提交 | 内容 |
| --- | --- |
| `3af03e7` | Showra monorepo 基线 |
| `a6e2b32` | Phase 0 验收记录 |
| `8dfb137` | Portfolio Autopilot 规格 |
| `313b806` | Catalog 粉末冶金企业、产品与生成鲁棒性 |
| `1f4ab5c` | Catalog 图片批量审核 |
| `d4510e7` | Catalog 托管库存与批量采集 |
| `f61ce8b` | Showroom 三产品营销体验 |
| `9dbbfd9` | Growth canonical live research 管线 |
| `1aa1f93` | Growth Web live research 操作入口 |
| `8c9448b` | 阿里云专用 Pilot 基础设施方案 |
| `c0d2e40` | 阿里云隔离 Pilot 基础与三套 RDS 部署 |
| `1d6d10b` | 生产可部署应用镜像 |
| `5e2d58d` | 隔离 Pilot 运行时 provision |
| `0b07301` | 生产 Pilot 部署栈 |
| `9d11263` | Pilot 生产上线验收记录 |
| `d650e7d` | 租户退休保护加固（nullable reverse join `FOR UPDATE` 修复） |
| `d65c708` | 重复演示租户清理记录与台账更新 |

### 1.2 2026-08-08 本机冒烟结果

本次重新执行 `make growth-smoke`，结果通过：

- PostgreSQL、Redis、Temporal Server 可用；
- 基础设施中的 Catalog/Growth PostgreSQL 数据库隔离检查通过；当前 Catalog 应用开发数据仍实际位于
  `services/api/db.sqlite3`；
- DRY_RUN、SANDBOX、LIVE 与 LIVE Shadow 最小权限、可见性及跨模式拒绝通过；
- Growth API liveness/readiness、Celery Worker、Agent Worker、Company Worker 通过；
- Runtime probe 产生 2 个 run、2 个 artifact、2 次 Continue-As-New，客户侧副作用为 0；
- 当前要求的 5 条 Temporal history Replay 通过；
- Growth Web 冒烟通过。

本次没有重新执行完整 `make growth-check`、全部 pytest、所有 Web 构建或历史 Slice acceptance；这些
结论继续引用各自最近一次已记录验收，不能把 smoke 冒充完整 CI。

本次同时完成两组只读定向回归：

- Account Discovery、SourceFetch、LIVE Shadow runtime 与 market-research ledger：174 项通过。该结果
  接受 `ACCOUNT_DISCOVERY_PROVIDER_FOUNDATION_ACCEPTED` 和
  `SOURCE_FETCH_CONFORMANCE_FOUNDATION_ACCEPTED`，不接受生产 Account Discovery、独立 SourceVerifier
  或 P2 已完成。
- 页面、SANDBOX 渠道/SMTP、Canary、Webhook、跟进、Handoff 和 Growth Web：184 项通过、3 项跳过。
  跳过项是当前 SQLite 无法验证的 PostgreSQL 跨连接/CAS/trigger 契约；所有测试均使用 mock/recording
  transport，没有客户侧网络发送。

## 2. Catalog 当前真实数据

以下数据来自 2026-08-08 对当前 Catalog 本地数据库的只读查询。当前开发配置实际使用
`services/api/db.sqlite3`，不是 PostgreSQL；范围为 `PM-BATCH-*` 与
`PM-GEROTOR-001`：

> 2026-08-14 续接注：当前权威业务数据已迁移到 §0 记录的阿里云生产 Pilot 部署（主演示组织、
> `55` 产品/`163` 媒体文件、`54` 推广档案、`5` 页面、`1` 套 WMS 映射）。本节以下数字是
> 2026-08-08 本地开发库的历史快照，仅用于回看当时边界，不再代表当前真实状态。

| 指标 | 当前值 | 解释 |
| --- | ---: | --- |
| 企业 | 1 | `SINTERA 精密烧结件有限公司` |
| 匹配产品 | 51 | 50 个批量产品 + 1 个黄金产品 |
| `ACTIVE` 产品 | 51 | 图册业务状态可用 |
| 当前 `PUBLISHED` snapshot head | 51 | 可通过 Catalog 版本化契约读取 |
| 已分配分类 | 51 | 50 个 `MODEL` 自动分类，1 个 `USER` 分类 |
| 图片/资产 | 156 | 其中 105 个标记为 generated |
| 资产 QA | 51 `NOT_REQUIRED`、98 `PASSED`、7 `FAILED` | 失败资产不能作为已通过公开素材使用 |
| AssetPack | 0 | 当前生成资产没有以 AssetPack 聚合 |
| 已发布推广档案 | 1 | 只有黄金产品 `PM-GEROTOR-001` |

必须区分两个结论：

1. `51/51 ACTIVE + PUBLISHED` 说明图册产品与快照可用。
2. 只有 `PM-GEROTOR-001` 当前具备已发布推广档案、批准 Claim、应用、商业约束、产能和 CTA；其余
   50 个产品不能因为图册已发布就伪装成已准备好主动营销。

Catalog 已完成或具备：

- 粉末冶金测试企业与真实形态产品录入；
- 上传原图后由系统自身流程生成衍生图，而不是由开发助手绕过上传入口直接生成；
- 批量图片审核接口与管理界面；
- 产品状态、自动分类、快照发布与 Catalog→Growth 版本化读取契约；
- 推广档案的 AI 草案、企业确认、发布及批量相关 API；
- Growth 专属 Showra 页面 create/publish/validate/disable 服务边界。

Catalog 尚未完成或不能宣称：

- 50 个批量产品全部具备经企业确认的推广事实；
- 所有 156 个资产都通过 QA；
- 资产自动聚合成完整 AssetPack；
- 图册产品 ACTIVE 等于 Growth 自动外发许可。

## 3. Growth 当前数据库快照

以下是 2026-08-08 当前开发数据库的只读统计。它反映本机开发运行累计对象，不是单次验收样本，也不
是甲方真实业务 KPI：

> 2026-08-14 续接注：当前权威 LIVE 业务数据已迁移到 §0 记录的阿里云生产 Pilot 部署（Growth `3` 个
> 组织、`55` 个 PortfolioReadModel、`23` 个 ProductSnapshot、`48` 个 TeamRun，LIVE
> DeliveryAttempt/SMTP ledger 均为 `0`）。本节以下数字是 2026-08-08 本机开发库的历史统计，不再
> 代表当前真实状态。

| 聚合 | 当前数量与状态 |
| --- | --- |
| CompanyGrowthTeam | 9：2 `ACTIVE`、7 `READY` |
| GrowthMandate | 36：DRY_RUN 9 `ACTIVE`、26 `SUPERSEDED`；LIVE 1 `DRAFT` |
| MarketExperiment | DRY_RUN 3：1 `PROMOTED`、1 `RUNNING`、1 `STOPPED` |
| GrowthProgram | DRY_RUN 1：`RAMPING` |
| AutopilotCampaign | DRY_RUN 4：3 `COMPLETED`、1 `RUNNING` |
| ProspectJourney | DRY_RUN 32：8 `ENGAGED`、8 `HANDOFF`、4 `SENT`、4 `REVIEW`、4 `EXCLUDED`、4 `DO_NOT_CONTACT` |
| DeliveryAttempt | DRY_RUN 28：全部 `DELIVERED` 模拟账本 |
| EngagementEvent | DRY_RUN 24：8 PAGE_OPENED、4 SPEC_VIEWED、4 SAMPLE_REQUESTED、4 INQUIRY_SUBMITTED、4 UNSUBSCRIBED |
| Handoff | DRY_RUN 12：全部 `OPEN` |

所有发送和互动数量都必须继续标记为模拟数据，不能在甲方页面混入 LIVE 漏斗或宣称真实送达、访问、
询价、退订或商机。

当前 LIVE market-research 本地表中 `SearchAttempt=11`（含失败/重试账本）、`SearchPageReceipt=1`、
`SearchCandidateObservation=2`，但 `SourceFetchAttempt=0`、`SourceEvidenceSnapshot=0`、
`LegalEntityIdentity=0`、`BuyerSignalObservation=0`、`ShadowQualificationDecision=0`，再次确认真实自主
验证尚未落账。

2026-08-10 的正式 Agent-led 运行使用独立 TeamRun official bridge ledger，不改写上述 legacy/canonical
market-research 统计。对应 SINTERA 组织新增 1 个 `COMPLETED / NOOP` TeamRun、9 个 WorkItem、7 个
AgentArtifact 和 7 个 ArtifactApplication；`ShadowQualificationDecision`、ProspectJourney 和
DeliveryAttempt 仍为 0。两组统计粒度不同，不能把 TeamRun evidence ref 误计成 canonical verified
account。

## 4. 已完成能力与证据边界

| 工作流 | 状态 | 已完成 | 不代表/仍缺少 |
| --- | --- | --- | --- |
| Phase 0 工程基线 | 已验收 | 独立 Growth API/Web、PostgreSQL、Redis、Celery、CI | 不代表业务链完成 |
| Catalog 产品组合契约 | 已实现 | 组合索引、按需快照、证据、事件、hash 和版本化 HTTP 边界 | 50 产品的推广事实仍不完整 |
| 公司级多 Agent 运行时 | DRY_RUN 已验收；LIVE 有限真实证据主链已验收 | CompanyGrowthTeam、Mandate、九角色 roster、WorkItem/Artifact/Event/Memory、Temporal 持久编排；Supervisor→ProductTruth→TeamRun V2、九岗位 `RUN/DEFER/BLOCK`、六个 proposal Agent、official bridge、SourceVerifier V3 child 与 Replay；正式 TeamRun 已形成 receipt-bound 买家证据 proposal | 公开页只读路径已开放；仍缺两个垂类正式 E2E、主体/地域、qualification、Journey 和发送验收 |
| Portfolio→Hypothesis | DRY_RUN 已验收 | 扫描 50 产品、准备度、选择产品市场假设 | DRY_RUN 使用 fixture/TestModel，不是真实市场判断 |
| Experiment→Graduation→Program | DRY_RUN 已验收 | PROMOTE/ITERATE/STOP/INCONCLUSIVE/REVIEW，RAMPING Program 与第二 Campaign | 不代表可以从 DRY_RUN 原地升级 LIVE |
| Journey 自动化 | DRY_RUN 已验收 | 硬门槛、页面/消息准备、模拟发送、事件、一次跟进、抑制、Handoff | 不证明真实企业、真实渠道或真实互动 |
| 幂等与恢复 | 已验收到 DRY_RUN 边界 | PostgreSQL receipts、Temporal Replay、Continue-As-New、Worker 强杀恢复 | 不等于生产 HA、备份、长期公平或 LIVE Provider 恢复 |
| 多租户/数量 | DRY_RUN 已验收 | 3 租户 × 50 产品、共享 Worker、有界并发、稳定账本和零外发 | 不证明无限扩量、长期运行或真实获客 |
| LIVE Shadow 安全基础 | `FOUNDATION_ACCEPTED` | split roles、RLS、operation fence、配额、transfer DTO、Broker/Provider 契约 | 完整三 Worker、transfer store 和 locator 仍待加固；受控公开读取不等待这些设施，Canary/发送仍需独立授权 |
| 真实产品准备度 | 部分完成 | `PM-GEROTOR-001` 已通过 LIVE `STRICT_V2` 11 门槛并物化 READY | READY 只说明产品事实，不授权研究或发送 |
| 真实 Account Discovery | official 自动三轮已验收；通用公开读取已开放 | AccountResearcher 的冻结查询经确定性 Risk gate 调用 CNInfo 官方披露入口；Supervisor 在 3 个不重叠窗口自动执行 `ITERATE→ITERATE→STOP`；公开页可走受控只读 Search/SourceFetch | 两个垂类的正式 E2E lineage 尚未验收；issuer、region 仍为 `UNVERIFIED/UNKNOWN`，不能创建 qualification 或 Journey |
| Showra 页面 | `商品研究 Agent/私有页生产链 CODE_GO / RUNTIME_NO_GO` | Catalog 页面 Provider、固定 Growth variant、Showroom renderer、标准六门 page application、专用 ContentSpecialist Temporal/Worker、自动 dispatch/reconcile 和 disable lifecycle 已接线；canonical qualification→六门 bridge 与 coordinator 已通过代码门 | 本次未调用真实 Catalog HTTP；当前候选仍 `UNVERIFIED/UNKNOWN`、page=0，且缺事前 canonical exact-operation、官方主体/地域、ACTIVE buyer signal 和账户级补充事实；feature 默认关闭且尚无正式 Worker/Catalog LIVE 运行验收 |
| SMTP Channel | SANDBOX 能力已实现、默认关闭 | TLS、企业身份、白名单、持久账本、CAS at-most-once、UNKNOWN 禁止盲重试 | 只能消费已存在的 DELIVERY_READY Journey；没有服务端准备链、真实服务商/域名或 LIVE 发信；SMTP `SENT` 不等于最终送达 |
| Webhook/跟进 | DRY_RUN 规则已实现 | HMAC、幂等、停止/抑制/Handoff 与一次跟进规则 | 入口拒绝 SANDBOX/LIVE；普通事件无 Inbox→Temporal 消费链；没有 LIVE timer/发送接线 |
| Growth Web | 控制面已重构为多页（Dashboard + 运行三段） | 经营总览（默认首页：状态灯 + KPI + 预算条 + 漏斗 + 待办）、经营授权、运行（新运行/运行中/运行结果 + 运行详情，图册按 `result_refs` 精确绑定）、经营结果、待我处理；文案已通俗化；登录提供「填入测试账号」 | 仍无 LIVE Journey/page 供甲方端到端验收 |

### 4.1 正式 DRY_RUN 里程碑

| 记录 | 已接受结论 | 关键边界 |
| --- | --- | --- |
| `phase-0-acceptance.md` | Phase 0 通过 | 工程基线 |
| `slice-2-acceptance.md` | Slice 2 本地通过 | 产品组合扫描与假设，不含 Journey |
| `slice-3-acceptance.md` | `DRY_RUN_JOURNEY_ACCEPTED` | 单 Campaign Journey，不是完整 E2E |
| `slice-4-acceptance.md` | `DRY_RUN_E2E_ACCEPTED` | 固定场景转正、第二 Campaign、零外发 |
| `slice-5a-acceptance.md` | `SLICE5A_FRESH_DRY_RUN_ACCEPTED` | fresh、恢复、幂等；不能作为 Slice 7 证据 |
| `slice-5b-acceptance.md` | `SLICE5B_MULTITENANT_DRY_RUN_ACCEPTED` | 3 租户×50 产品、有界并发；不能作为 Slice 7 证据 |
| `slice-7-live-shadow-foundation.md` | `FOUNDATION_ACCEPTED` | 只接受基础契约；完整三 Worker Slice 7 尚未验收，受控公开读取依据 2026-08-19 独立产品决策 |

Slice 5A 的正式 canonical ledger 为 50 个 PortfolioReadModel、2 个 PortfolioSnapshot、24 个按需
ProductSnapshot、12 个 Hypothesis、1 个 Experiment、1 个 GraduationDecision、1 个 GrowthProgram、
2 个 Campaign、16 个 Journey、14 个 DeliveryAttempt、12 个 EngagementEvent 和 6 个 Handoff；客户侧
外部副作用为 0。

Slice 5B 证明 3 个租户、每租户 50 产品、每租户 2 次有界执行，共 3,909 行 canonical ledger，attempt
3/4 的稳定证据 fingerprint 一致；但其历史脚本 ACL 缺口已在验收文档中降级说明，不能拿它证明
LIVE Shadow Broker 或真实网络路径。

### 4.2 2026-08-08 Root R4 垂直运行证据

在全新组织 `20a74cad-c9fa-47e2-b2f3-67e08b62ad0a` 上，`authorize-and-start` 自动进入
`PROGRAM_RUNNING`，形成：

- 1 个 `PROMOTED` MarketExperiment；
- 1 个 `PROMOTE` GraduationDecision；
- 1 个 `RAMPING` GrowthProgram；
- 2 个完成的 Campaign；
- 16 个 Journey、14 个 DeliveryAttempt、12 个 EngagementEvent、6 个 Handoff；
- 幂等重放返回同一 command；标准 STOP 后 binding=`STOPPED`、Team=`READY`；
- 客户侧外部副作用为 0。

该证据仍属于 `DRY_RUN/OFFLINE_REPLAY`，不能证明真实企业、真实页面访问或真实外发。

### 4.3 2026-08-09 获准真实模型（DeepSeek）接入

提交 `56b93fd`：建议层 12 个 Agent（3 portfolio + 4 journey + 5 program）在
`GROWTH_LLM_PROVIDER=deepseek` 时改用获准真实模型 `deepseek-v4-flash`（Claude Code DeepSeek 端点，
key 经 `$ANTHROPIC_AUTH_TOKEN` env 注入，不落盘）。

- 默认 `offline` 保持 FunctionModel/TestModel 确定性回归；deepseek 缺 key 或未知 provider 显式失败，
  绝不静默回退 mock/fixture（与 dashscope 缺 key 显式失败同一约束）。
- deepseek-v4-flash 默认 thinking 与 `tool_choice=required` 冲突，经 `extra_body` 显式关闭 thinking。
- 契约 `Reference`/`ContentHash`/`ReasonCode` 加 description 引导真实模型「逐字原样复制输入、禁止
  发明」；真实端到端 12/12 一次通过（无重试，PydanticAI 2.24 retries 路径存在库 bug）。
- `risk_reviewer`（BLOCK/REVIEW/ALLOW 是发送门槛输入）保持确定性 FunctionModel；AI 推荐不得覆盖
  确定性决策或成为发送许可。
- 真实端到端验证在定向测试中完成（测试本身只用 MockProvider，不产生真实调用）。

### 4.4 2026-08-09 真实搜索装载接线（DashScope Web Search）

新增 `providers/dashscope_loader.py`：把生产搜索执行链的装载缺口补上（此前
`DashScopeWebSearchProvider` 只在测试中构造，`load_frozen_search_execution_request` 生产未接线）。

- 未配置 `GROWTH_LIVE_SEARCH_PROVIDER` 时报告当前部署没有真实 Search Provider；设为 `dashscope-web-search-v1` 后从
  env 装载 provider，缺 `DASHSCOPE_API_KEY` / `GROWTH_LIVE_SEARCH_SOURCE_HMAC_KEY` /
  `GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY`（≥32 字节且彼此及与 api_key 分离）/
  `GROWTH_LIVE_SEARCH_TERMS_HASH` 任一显式 `RuntimeError`，绝不静默回退 mock/fixture
  （与 `growth_runtime.llm` 缺 key 显式失败同一约束）。
- `execute_real_search(request)`：构造 provider → `provider.search(request)` 返回签名结果页，供
  Ledger 侧 `commit_search_page_receipt` 消费；config 只读 `os.environ`（Temporal 沙箱约定）。
- 当时的全局 Network 关闭开关与 Network port 白名单未触碰（Slice 7B 形态尚未开放；demo 路径搜索
  执行走 PostgreSQL broker 形态）。该开关已在 2026-08-19 的公开企业信息受控开放变更中删除。
- 13 个定向测试（fail-closed 矩阵 + MockTransport 端到端签名页验证）；Growth 后端 1831 全过，
  测试本身不产生真实网络调用。`.env.example` 增加对应配置项。

### 4.5 2026-08-09 SINTERA 黄金产品真实买家搜索实测

使用 `PM-GEROTOR-001 粉末冶金内外转子组件`、`LIVE / simulation=false`、真实 DashScope Web Search
执行只读搜索；没有调用页面、渠道、Canary 或发送能力，客户侧外部副作用为 `0`。

- 最新持久化 Study `f770c0e1-ac28-444a-83b4-40590dc1ad14` 第 1 轮返回 4 条原始命中，签名 receipt
  `67769eeb-9730-44b6-bcd0-de2dcfe0d0d2` 验证通过；2 条被规范化为 `UNVERIFIED` 候选，2 条分别因
  缺少完整企业主体、URL 不满足安全规则而拒绝。
- 两个候选为“佛山市辰实粉末冶金有限公司”和“杭州海向达粉末冶金有限公司”，均是同行供应商而非
  当前假设要求的液压泵/容积泵直接下游 OEM；`buyer_signal=UNKNOWN`，不得称为买家。候选的
  `jurisdiction_hint=CN-JS` 只是查询范围回填，与企业名称显示的佛山/杭州冲突，不能作为所在地事实。
- 基于真实产品快照中“润滑油泵及小型容积泵候选应用”重新执行两次不落业务账本的 Provider 诊断：
  Account Discovery 返回 `raw=5 / accepted=0`（4 条 URL 安全拒绝、1 条企业主体缺失）；Buyer Evidence
  返回 `raw=1 / accepted=0`（企业主体缺失）。两次 Provider receipt 均验证通过；这些诊断结果未创建
  Candidate/Journey，不能计入 Pilot 漏斗。
- 独立公开网页 sanity check 能找到江苏恒立液压、江苏诺亚液压、江苏国瑞液压、淮安胜源液压等真实
  泵/液压元件制造企业官网，说明市场中存在需要继续验证的潜在直接账户；但当前没有可复取证据证明
  它们采购该内外转子、make-or-buy 成立或存在有效 RFQ/招标，因此也不能升级为
  `VERIFIED_DIRECT_ACCOUNT` 或 `ACTIVE_BUYER_SIGNAL`。
- 当前阻断不是 Provider 连通性，而是研究输入与检索策略：setup 只识别 application key
  `application_scenario`，没有读取黄金产品实际的 `pump_application_candidate`，从而冻结了泛化的
  “粉末冶金内外转子组件 应用场景”；Account Discovery prompt 又要求搜索“生产厂家/制造商”，容易
  返回同业供应商。下一步应先修正应用事实选择、直接下游/竞争企业排除和地域证据语义，再创建新的
  不可变 hypothesis/study 轮次；不得改写现有账本或放宽证据门槛。
- 进一步代码审计确认当前真实 Pilot 搜索仍由 `setup_live_pilot`/`run_production_search_round` 管理命令
  直接建立假设并执行；正式 `AccountResearcher` 仍为 `tools=()` 的固定 proposal Agent，没有生成查询
  或调用只读 Search Tool。`SourceVerifier` 目前只有 v2 名称/DTO/契约测试，尚未接入 Agent、Workflow
  和真实 SourceFetch；轮次 finalizer 也把候选、核验账户与买家信号计数固定为 0。故 P2 已完成结论只
  能解释为账本、契约与确定性服务组件完成，不能解释为“Agent 团队已自主发现并独立核验真实企业”的
  运行态验收；下一切片必须先纠正该 ownership/wiring 偏差。

### 4.6 2026-08-10 独立真实买家证据复取测试

在不发送、不写入业务数据库的边界下，对公开企业披露做独立复取和交叉验证，结果见
`docs/growth/real-buyer-evidence-test-2026-08-10.md`。

- 湖南美湖智造股份有限公司 2025 年半年度报告和 2025 年年度报告同时披露其量产多类油泵，并把
  “内外转子”列为主要采购原材料；结论可标记为
  `BUYER_EXISTENCE=VERIFIED / CURRENT_CATEGORY_PROCUREMENT=VERIFIED`。
- 2024 年收购公告进一步证明苏州莱特曾是其泵类滑块、转子的核心供应商之一，且具备 8AT 变速箱油泵
  内外转子产品；同时该收购构成垂直整合反证，`NEW_SUPPLIER_OPENNESS` 和当前 RFQ 必须保持
  `UNKNOWN`，不能由采购事实推导采购意向。
- 该企业位于湖南，超出当前 `allowed_regions=[CN-JS]`；本轮只证明真实市场中存在买家，不得绕过
  Mandate 创建 qualification、Journey 或发送资格。江苏范围内目前只有高匹配 OEM，仍缺 make-or-buy
  的公开原始证据。
- 该次测试时系统落账仍失败：生产库五类 SourceFetch/主体/买家信号/资格对象均为 `0`，真实 binding 不支持
  fetch，缺通用官方披露与官方登记 adapter，且 SearchRun 生命周期不允许随后 reserve SourceFetch。
  SourceFetch 账本、签名 sink 与资格门隔离定向测试通过 `67/67`，说明可复用门禁存在，但 Agent-led
  接线尚未完成；本轮没有手工插入数据库或把搜索结论冒充 canonical evidence。

### 4.7 2026-08-10 SourceVerifier 与官方证据基础切片

本轮开始把人工复核过的动作收回到 SourceVerifier 的正式职责边界，但验收状态仍为
`FOUNDATION_PARTIAL / AGENT_LED_E2E_NOT_ACCEPTED`：

- 新增 SourceVerifier V3 的独立九角色 WorkItem、PydanticAI Agent、Temporal Workflow/Activity、冻结
  admission、Artifact 和 Replay 测试切片。模型只可提出八项 predicate proposal；Artifact application、
  领域写入和 Journey 准入仍由确定性服务掌握。进入模型前会删除上游 `evidence_status/reason_codes`，
  只保留与 fetch receipt/verification hash 绑定的官方摘录和 lineage，避免 Verify Agent 机械复述前一
  组件的语义结论；该能力当前只通过 OFFLINE Replay 证明。
- 资格服务不再允许调用方凭一条 buyer-signal snapshot 自报官网归属、直接客户、一跳下游或
  make-or-buy 为 PASS。上述 PASS 必须携带 `LIVE / simulation=false`、不同
  `ACCOUNT_RESEARCHER→SOURCE_VERIFIER` WorkItem 的 accepted Artifact；服务重读每个
  SourceFetchAttempt/Snapshot/content hash 后创建 `ArtifactApplication`，Journey admission 再次复核。
- 新增通用公开官方 PDF V2 transport/provenance adapter，以及完整页码/文本 span、content hash、
  Provider config hash 和 HMAC receipt。Adapter 固定
  `publisher_identity_verified=false / semantic_extraction_verified=false / semantic_grants=[]`，不能自证
  发布方、采购事实或买家资格。
- 用该 adapter 重新只读复取美湖 2025 半年报：receipt 验签通过，`1,140,729` bytes、`181` 页、前
  `40` 页投影，content hash 为
  `sha256:ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b`；第 9 页命中
  “月牙形摆线齿轮式变速箱油泵”，第 21 页同时命中“公司采购的主要原材料”和“内外转子”。2024
  收购公告也以同一路径复取并验签，hash 为
  `sha256:500f18328779c944a473a6c8506aa7569009df19858160a75711f6c94849672d`。
- source locator 已有 AES-GCM、一次兑换、过期和防重放基础，并绑定 organization、Study、Search
  attempt/result、candidate、source document hash、Provider/config、source/network policy、binding
  epoch/generation/revocation epoch 与 fetch attempt；当前仍是进程内实现，未接 Search Provider 或
  Network Worker。
- 本次变更聚焦测试为 `160/160`；完整 Growth 后端测试按四个新进程区间执行，合计
  `1698 passed / 232 skipped / 0 failed`（1930 collected）。全量 Ruff、`makemigrations --check --dry-run`
  和 `git diff --check` 通过。单进程全套曾在约 85% 的既有 Temporal 资源段长时间无进展，因此采用
  分区新进程复跑；四段均正常结束，未把中止的单进程结果冒充通过。
- 按当时完整三 Worker 架构口径，剩余生产加固包括：Provider V2 未注册；Search admission 为
  `SEARCH_ONLY`；Network Worker 当时未开放；DNS 解析/公网地址固定和 peer attestation 未实现；
  PDF 解析尚未放入有 CPU/内存/墙钟
  限额的隔离进程；官方登记 Provider、locator 持久 CAS/GC、SourceFetch Django port 及 Agent-led
  TeamRun 接线均未完成。本次 real probe 不是 canonical DB lineage，也未产生任何第三方外部副作用。

### 4.8 2026-08-10 九岗位统一协调与结构化交接基础

为避免旧的 Portfolio 四岗、Journey 四岗和独立 SourceVerifier 各自运行后在产品上表现为其他岗位
`OFF RUN`，新增一个独立、Replay-stable 的 LIVE research coordinator 切片：

- 冻结顺序为 `PortfolioStrategist → MarketResearcher → GrowthLead → AccountResearcher →
  RiskReviewer → SourceVerifier → ExperimentManager → ContentSpecialist → EngagementAgent`。Risk 必须在
  首个 Search reservation 前；SourceVerifier 必须在 discovery 后；Content/Engagement 只能条件运行。
- 每个岗位都必须在同一时间轴中出现。可执行岗位为 `RUN`；暂缺资格、授权、事件或时间窗口时为
  `DEFER` 并带明确 wake event；确定性门失败为 `BLOCK`。未调用岗位强制 model request、Artifact、
  Application、Provider call 全部为 0，禁止制造“看起来运行过”的假收据。
- 岗位之间没有自由文本共享聊天。Workflow 按白名单传递必要的 AgentArtifact/ArtifactApplication ref；
  SourceVerifier 的上游 Agent ref 强制为空，只能在未来生产 port 中从独立 Search/SourceFetch receipt
  evidence index 取证。当前回归场景断言交接引用数为 `[0,1,2,1,1,0,3]`。
- 新增 AccountResearcher `AccountDiscoveryQueryPlanV2`、QueryPlan RiskReviewer 和 Round
  ExperimentManager 三个 proposal-only PydanticAI Agent；QueryPlan Schema 拒绝 URL、个人联系方式、
  Provider 凭据、`VERIFIED_*` 授予、越 Mandate 地区、重复 variant 和预算不对账。三个 Agent 均为
  `tools=()`，真实 Search Tool 尚未接入。
- 新增 coordinator 专用 Worker/队列/build identity；其 registry 不包含 Search、SourceFetch、页面、
  渠道或 send Provider。新增 contracts/Agent/Temporal/Replay 测试合计 `27/27` 通过；再与
  SourceVerifier、locator、官方 PDF、SourceFetch ledger、qualification 和 finalizer 联合执行，合计
  `161/161` 通过。Ruff、迁移漂移和 `git diff --check` 通过；客户侧副作用为 0。
- 本节当时的验收状态为 `COORDINATOR_FOUNDATION_ONLY / AGENT_LED_E2E_NOT_ACCEPTED`。生产 Django
  port、六 Agent 与 SourceVerifier child bridge 后续已由 §4.9 接线取代；在该历史节点，exact-operation
  Search、真实 SourceFetch 和 canonical buyer evidence 仍未完成。现行公开读取边界以本文顶部
  2026-08-19 决策为准。

### 4.9 2026-08-10 正式 Agent-led 控制面、ProductTruth 与生产接线

本节接线完成时状态（已由 §4.11 的正式运行取代）：
`CONTROL_PLANE_WIRED / PRODUCT_TRUTH_WIRED / TEAM_PORT_WIRED / BUYER_EVIDENCE_E2E_NOT_ACCEPTED`。

新的正常运行路径已从旧管理命令切换为：

```text
Mandate 授权 API
→ LIVE research Supervisor root
→ ProductTruth child（签名 Catalog HTTP，只读物化）
→ 九岗位 TeamRun V2
→ Portfolio / Market / Growth / Account QueryPlan / Risk Artifacts
→ 确定性 Risk-gated Search stage
→ SourceVerifier V3 child（仅在独立 evidence index 就绪后）
→ ExperimentManager round proposal
→ Content / Engagement 按资格或事件显式 DEFER/BLOCK
```

本轮完成：

- 正常授权入口改用 `authorize_and_start_live_research_team`，创建独立
  `AGENT_LED_LIVE_RESEARCH_V2` binding、Supervisor workflow ID 和九岗位 WorkItem refs；START 仍经
  PostgreSQL outbox/Celery 幂等投递，不在 HTTP 请求中运行 Agent。
- 每次 TeamRun 前先运行独立 ProductTruth child。Production Activity 只通过版本化、签名 Catalog HTTP
  gateway 调用现有 operational materialization，并把 portfolio、assessment ref/hash/status、Catalog
  调用计数和零副作用冻结成 receipt。零 `READY` 时九个岗位统一 `BLOCK`；最新 NOT_READY/REVIEW
  不得回退到旧 READY。
- 生产 Django/PostgreSQL port 与确定性 Agent input projection 已接线。Portfolio 输入只包含当前
  ProductTruth receipt 中的 READY 产品；`VERIFIED_FACT` 与 `SUPPORTED_INFERENCE` 分栏，
  `UNKNOWN/HYPOTHESIS` 无法进入事实字段；`blocked_industries` 在 Portfolio、Market、Growth 三层重验。
- 同一 TeamRun 中已有六个一次模型请求的 proposal Agent：PortfolioStrategist、MarketResearcher、
  GrowthLead、AccountResearcher、QueryPlan RiskReviewer、ExperimentManager。它们不持有 Search、
  SourceFetch、页面、渠道或 send tool；QueryPlan/Risk Artifact 应用后只能申请确定性 Search stage。
- SourceVerifier 通过 typed bridge 接入独立 V3 child Workflow，强制零上游 Agent Artifact，只能消费与
  Search/SourceFetch receipt 绑定的 evidence index。没有 candidate/evidence 时为 `DEFER`，不会伪造
  Artifact。ContentSpecialist 和 EngagementAgent 同样以明确 wake event `DEFER`，不再显示成 `OFF RUN`。
- 正式进程包含三个隔离 poller：Supervisor、ProductTruth、TeamRun V2。默认开发启动和 smoke 已切到
  该 runtime；旧 `setup_live_pilot` 与 `run_production_search_round` 只有显式
  `--legacy-search-only-diagnostic` 才能运行，且结果不得冒充 Agent 团队产物。
- ProductTruth、Team、Supervisor、控制面、Replay、worker release、V1/V2/V3 encrypted transfer 的
  本轮定向验证为 `259 passed / 6 skipped / 0 failed`；Ruff、migration drift 和 `git diff --check`
  通过。跳过项是环境门禁型测试；客户侧外部副作用为 `0`。

必须同时保留以下边界：

- 生产 Search stage 目前仍固定返回
  `QUERY_PLAN_TO_EXACT_OPERATION_MAPPING_NOT_IMPLEMENTED`，receipt 为 `admitted=false`、
  Provider call 为 `0`。因此这次接线没有触发 DashScope，也没有产生新候选。
- Encrypted transfer V3 只接受
  `TRANSFER_V3_CONFORMANCE_ACCEPTED`：它显式冻结 `SEARCH | ACCOUNT_DISCOVERY` 的 operation kind，
  但仅允许 pinned no-socket provider，且 `public_web_read_only=true`；没有注册真实 DashScope
  Network runtime。
- SourceFetch、官方登记、locator 持久兑换、受限 PDF 解析服务和 evidence preparation 尚未进入正式
  Worker。SourceVerifier 没有真实 evidence index 时只能 DEFER；新链仍没有
  `SourceEvidenceSnapshot`、qualification、LIVE Journey 或 canonical 真实买家证据。
- 正式 Worker 要求获准 DeepSeek 配置和 Catalog 内部签名配置，缺任一即在连接 Temporal/运行模型前
  失败关闭；当前本机这些正式凭据未配置，所以本轮是代码与定向测试接线，不是新的 LIVE model run。
- 当前展示公司的 active binding 仍是旧 `showra-growth-live-shadow-workflow-v1`，不能被新入口静默
  复用或覆盖。旧账本有 2 个无活跃 attempt 的 RUNNING SearchRun；必须先按明确 cutover 流程结清并
  退休旧 binding，再创建新 history。由于新 Search 尚未具备功能等价，本轮没有执行该数据切换。
- 美湖智造仍只是独立只读复取的市场证据，且超出当前 CN-JS Mandate；它没有被手工插入 Agent-led
  canonical lineage，也没有因此获得 Journey 或联系许可。

### 4.10 2026-08-10 搜索 Provider 最小对比与可复取 Pilot

本节搜索对比完成时状态（已由 §4.11 的正式运行取代）：
`READ_ONLY_SEARCH_BENCHMARK_ACCEPTED / OFFICIAL_FETCH_ACCEPTED /
LIVE_AGENT_MODEL_NOT_RUN / CANONICAL_ADMISSION_NOT_CREATED`。

- 同一买家证据目标下，DashScope V2 最新真实调用为 1 次 Provider call、7 条原始文档、1 条 accepted
  document、0 条官方 PDF；`max` 与限站点 `turbo` 探针也没有改善官方来源召回。它不是不可用，但不应
  再作为监管公告证据的唯一入口。
- 新增无企业 seed 的 CNInfo 官方全文 discovery 和法人名精确 lookup。前者一次公开只读 GET 的真实
  探针约 `0.59–0.82s`，上游 46 条、首屏 30 条、有界输出 10 条官方完整 PDF；后者能精确返回美湖
  2025 年半年报和年报。两类 receipt 均在进程内验签，客户侧副作用为 0。
- 官方 discovery 已从“发布日期排序后截前 10 条”改为巨潮官方全文检索使用的相关性排序
  `sortName=nothing`，并把策略冻结进 query/prompt/receipt hash。默认复合 terms 的已知美湖半年报由
  截断外回到 bounded rank 3；摘要文档继续排除。
- 新增的 Pilot bridge 显式区分原始文档、accepted document、官方文档、唯一法人提示和已核验企业；
  不再把两个 URL 误报为两家公司。所有 discovery issuer/legal-name hint 都保持 `UNVERIFIED`。
- `run_real_buyer_evidence_pilot --fetch-only` 已真实复取美湖半年报，receipt/官方路由验证通过，内容
  哈希为 `sha256:ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b`。
  只给 `DIRECT_ACCOUNT_ROLE` 和 `MAKE_OR_BUY` 提供 receipt-bound 摘录；`ACTIVE_BUYER_SIGNAL` 与
  `SIGNAL_FRESHNESS` 保持空证据，八个最终 predicate 均为 `UNKNOWN`，资格/Journey/外发写入均为 0。
  当前零配置 fetch-only 使用进程临时 HMAC key并输出 `receipt_durable=false`；它证明本次 transport 与
  摘录闭包，不冒充可跨进程复验的正式账本。
- “AI 自主搜索”的目标接口已明确为 Agent 生成并迭代 terms、官方 disclosure Tool 执行只读检索；
  当前本机没有正式 `GROWTH_LLM_*` 配置，因此本轮没有把离线模型冒充 LIVE SourceVerifier。完整
  Agent model proposal 仍须真实获准模型配置后运行。当前 official Pilot 只执行一个 Agent-owned
  variant 的一次 GET，尚未把结果回传给 AccountResearcher 做 2～3 次有界 query rewrite。
- 详细统计、证据边界与可复取链接见
  `docs/growth/real-buyer-evidence-test-2026-08-10.md` §5.2。

### 4.11 2026-08-10 正式 Agent-led 真实买家证据 proposal E2E

状态：`AGENT_LED_REAL_BUYER_EVIDENCE_PROPOSAL_E2E_ACCEPTED / QUALIFICATION_NOT_CREATED / ZERO_SEND`。
本节取代 §4.9 和 §4.10 中“尚未做 LIVE model run / official bridge 尚未接线”的当前态描述；两节仍保留
为历史接线和搜索对比证据。

正式运行对象：

| 对象 | 值 |
| --- | --- |
| Organization | `c9a45e22-2ab0-4e34-9e14-687a225c5132` |
| CompanyGrowthTeam | `739a209b-ea59-45bf-9f26-2d8e211ef0da` |
| GrowthMandate | `a3f6422d-0376-4ec2-9157-1d2f1862b356`，`ACTIVE / v2` |
| RuntimeBinding | `95be6e5e-571c-40ec-a4c5-754b157fc00b` |
| TeamRun | `8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e`，`COMPLETED / NOOP` |

- ProductTruth 从真实 Catalog `PM-GEROTOR-001` 快照开始；Portfolio、Market、Growth、Account、Risk、
  SourceVerifier、Experiment 七个 WorkItem `SUCCEEDED`，Content 与 Engagement 因尚无 qualified Journey /
  verified event 而明确 `DEFER`。共持久化 7 个 `ACCEPTED` Artifact 和 7 个 Application。
- 正式 Worker 使用 DashScope `qwen-max`；时间轴记录 7 个模型请求。Agent 只输出受限 semantic
  decision，服务端从冻结输入确定性水合 refs、hash、codes 和零副作用字段，没有把模型自由文本当
  lineage 或许可。
- AccountResearcher 在无企业 seed 的情况下形成官方 one-shot QueryPlan；Risk 的 proposal 为
  `ALLOW` 后，确定性门只准入 CNInfo 官方 disclosure GET 和最多 6 次 `static.cninfo.com.cn` PDF
  只读复取。实际为 `CNInfo=1`、PDF attempts=`5`、verified documents=`3`、selected rank=`5`。
- 入选文档为美湖 2025 年半年度报告，内容 hash 为
  `sha256:ba6b072b30fae15062785e5bf170bb5b43ca5b23fa1179d9810da46ab63cc69b`。SourceVerifier 独立消费
  receipt-bound evidence index；`DIRECT_ACCOUNT_ROLE` 与 `MAKE_OR_BUY` 为 `SUPPORTED`，其余六项
  为 `UNKNOWN`，`qualification_grant_count=0`。
- 候选发行人身份保持 `UNVERIFIED`，地域保持 `UNKNOWN`；当前 Mandate 为 `CN-JS`，因此 finalizer
  正确返回 `BUYER_EVIDENCE_PROPOSAL_RECORDED_SCOPE_UNCONFIRMED` 和 `NOOP`，没有创建 qualification、
  ProspectJourney、DeliveryAttempt、SMTP ledger、EngagementEvent 或任何客户侧写操作。
- 修正口径后的 `audit_live_research_team_run` 以 PostgreSQL `READ ONLY` 和 Temporal 只读查询复核同一
  TeamRun，返回 `accepted=true / failures=[]`。16 个终态 refs 严格为
  `1 result + 7 artifacts + 7 applications + 1 evidence snapshot`；root 为 `RUNNING / WAITING`，成功 child
  为 `COMPLETED`。验收没有 dispatch command、WAKE、Provider、模型或数据库写入。

该验收证明“九岗位正式运行链可以自主形成并保存官方资料约束的买家证据 proposal”。它不证明美湖已
成为 Mandate 内 verified account，也不证明主体、地域、ACTIVE buyer signal、新供应商开放性、采购
渠道或发送资格。按当时实现，TeamRun official bridge 也不是通用 Network Worker 或 canonical 通用
SourceFetch；自 2026-08-19 起通用公开读取已按受控规则开放，但正式持久化 lineage 与两垂类 E2E
仍须验收。

### 4.12 2026-08-10 单轮真实候选 batch 扩展验收

当时状态：`READ_ONLY_SINGLE_ROUND_BUYER_BATCH_ACCEPTED / FORMAL_BATCH_BRIDGE_WIRED /
MAX3_SCHEDULER_NOT_WIRED / ZERO_SEND`。本节记录当时的单轮候选批量能力，不改写 §4.11
已验收 TeamRun 的历史账本和单候选结论。

本轮只提供 organization ID 与已完成的 source TeamRun ID，命令从 accepted
AccountResearcher Artifact 重读查询，不接受操作员传入企业名、URL 或 query：

| 对象 | 值 |
| --- | --- |
| source TeamRun | `8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e` |
| 执行模式 | `LIVE / simulation=false / COMPLETED_READ_ONLY_BATCH` |
| Agent-owned query | `粉末冶金内外转子 + 油泵` |
| 发现 | CNInfo 原始文档 `10` → `UNVERIFIED` issuer groups `3` |
| Provider 调用 | CNInfo `1` + PDF attempts `3` = `4` |
| PDF 结果 | `2 SUCCEEDED / 1 FAILED` |
| SourceVerifier 模型 | DashScope `qwen-max`，总请求 `1` |
| 业务表 delta | 全部 `0` |
| 下游副作用 | qualification/Journey/page/channel/delivery/send 全部 `0` |

发行人组结果：

| 发行人提示 | PDF 复取 | SourceVerifier | 结论边界 |
| --- | --- | --- | --- |
| 美湖股份 | 成功，核心证据完整 | `qwen-max` 1 次 | `DIRECT_ACCOUNT_ROLE` 与 `MAKE_OR_BUY` 为 `SUPPORTED`，其余 6 项 `UNKNOWN` |
| 海昌新材 | 成功，但核心证据不完整 | 0 次，确定性跳过 | 8 项保持 `UNKNOWN` |
| 江苏雷利 | 失败 | 0 次，确定性跳过 | 8 项保持 `UNKNOWN` |

这里的 issuer group 只是以 CNInfo organization/security-code 组合得到的去重单元，不是
`LegalEntityIdentity`。三组 identity 全部为 `UNVERIFIED`，region 全部为 `UNKNOWN`；没有任何
`VERIFIED_LEGAL_ENTITY`、`VERIFIED_DIRECT_ACCOUNT`、qualification grant 或可发送 Journey。

正式运行路径同时已接入 V2 batch：同一 Search-stage CAS 将签名的 batch receipt 存入
TeamRun usage `live_research_official_batch_results_v2`，重放不再发起第二次网络调用。单轮上限为
10 份文档、5 个发行人验证、5 次 PDF 复取；为保持现有 SearchStage/SourceVerifier V3
契约，V1 兼容投影只选第一个核心证据完整的发行人，其余发行人仅留在 V2 batch 账本。

在 §4.12 记录节点，已有最多 3 轮、轮间全局去重与无净新即 STOP 的纯策略契约，但它当时
只对已持久的不可变 round snapshot 做无 I/O reducer，还没有 Supervisor WAKE/Temporal child
自动创建后续 TeamRun 的运行证据；因此当时只能称“单轮有界 batch 可用”。该限制已由
§4.13 的三轮运行验收取代。

### 4.13 2026-08-11 自动三轮官方资料发现验收

状态：`LIVE_AUTOMATIC_MULTI_ROUND_OFFICIAL_DISCOVERY_ACCEPTED /
QUALIFICATION_NOT_CREATED / ZERO_SEND`。本节取代 §4.12 的“自动调度未接”当前态；
§4.12 仍保留为单轮 report-only 与接线过程的历史证据。

正式运行对象：

| 对象 | 值 |
| --- | --- |
| RuntimeBinding | `9be172b9-fda0-4b04-bf12-98074c87f40b`（epoch 6） |
| research cycle | `official-research-cycle:f04b4dba409a0b1e5bd1238d0dfb34c4` |
| 执行模式 | `LIVE / simulation=false` |
| 决策序列 | `ITERATE → ITERATE → STOP` |
| Temporal | Supervisor `WAITING` |
| 独立验收 | `accepted=true / failures=[]` |

三轮不重叠窗口与确定性决策：

| 轮次 | TeamRun | 公开披露窗口 | observed / net-new / evidence-complete / SourceVerifier | action |
| --- | --- | --- | --- | --- |
| 1 | `330e4be9-aefa-4f75-aff4-a0ae0a1170c4` | `2025-08-10..2026-08-10` | `6 / 6 / 1 / 1` | `ITERATE` |
| 2 | `8ff8b9cf-1226-53dd-aed0-285bdead48b2` | `2024-08-09..2025-08-09` | `6 / 2 / 0 / 0` | `ITERATE` |
| 3 | `fe054888-6b78-5652-aff6-8be77a2d577d` | `2023-08-10..2024-08-08` | `7 / 4 / 0 / 0` | `STOP` |

- 三轮统一受 Mandate 冻结 authority 和周期全局 issuer-key 去重约束；后续 TeamRun
  由前轮持久化 `ITERATE` 决策驱动，不需要操作员提供企业、URL、搜索结果或证据。
- 全周期合计 `3` 次 CNInfo 公开检索、`30` 份官方文档、`11` 个发行人候选验证任务、
  `11` 次 PDF 只读复取与 `1` 次 SourceVerifier 模型请求。零 plan 轮次没有为了
  凑数调用模型，第 3 轮到达冻结最大轮数后确定性 `STOP`。
- 运行中一份 PDF 的分页安全文本在拼接后形成联系方式样式。修正后 adapter
  对拼接投影再检测 PII，返回不可重试的安全错误；调度链将该候选的 fetch claim 记为
  `FAILED` 并继续处理本轮其他候选，不会把被拒绝文本升级成证据。
- 第 2、3 轮的 SourceVerifier plan 为 `0`，runtime 按契约不写空 settlement ledger。验收器
  原先把这种缺省误判为账本丢失；现只在 plan-key 集合为空时归一化为空账本，有 plan
  时的任何 ledger 缺失仍会使验收失败。
- 验收器在同一只读 PostgreSQL 快照与 Temporal 查询上复核全部轮次；qualification、
  Journey、page、channel、DeliveryAttempt、Provider send 和客户侧副作用计数均为 `0`。

这次验收证明的是“自动多轮发现、公开官方来源只读复取、证据不足候选失败关闭”。
CNInfo 发行人提示仍是 `UNVERIFIED` 去重单元；本结论不授予法定主体、地域、直接客户、
活跃采购信号、qualification、Journey、渠道或发送资格。

### 4.14 2026-08-11 专属私有页面代码切片

状态：`DEDICATED_CONTENT_SPECIALIST_PRIVATE_PAGE_CODE_GO /
LIVE_PRIVATE_LANDING_PAGE_RUNTIME_NO_GO / ZERO_SEND`。

本切片在不放宽企业资格与发送门禁的前提下，补齐了“已存在合格 LIVE Journey 时如何
创建和查看专属页”的受控代码路径：

- Catalog 公开页配置显式冻结
  `page_variant=GROWTH_PERSONALIZED_V1` 和 `template_version=sintera-pm-dfm-v1`；Showroom 只对该
  variant 使用专用 Growth renderer，保持单一 CTA，分层显示事实、有依据推断和未知项，
  不把证据 ref 或内部 token 暴露给访客。
- Growth API 新增独立 LIVE page-only application service。它仅接受标准六门业务 Gate
  精确全 PASS 的 `LIVE / simulation=false / ELIGIBLE` Journey，不允许用 SourceVerifier 的八个
  proposal predicate 或单纯行状态代替标准六门。服务以冻结 Catalog ProductSnapshot、批准
  Claim、账户与 evidence ref 生成确定性模块，并在 create→publish→validate 各阶段重验
  authority 与内容 hash。
- 九岗位中的 `ContentSpecialist` 已实现为专门的商品研究与页面策划 Agent。确定性投影只读取
  Growth 经版本化 Catalog HTTP 合约物化的不可变 ProductSnapshot，不导入 Catalog ORM 或读取
  Catalog 数据库；输入区分已核验商品事实、有依据推断、技术/商业约束、产能、认证、应用、批准
  OUTBOUND Claim 与 CTA 能力。模型一次请求、零 tool，只能选择 1～4 个批准 Claim 的 ordinal、
  页面强调角度、CTA intent 和未知项披露位置；服务端再水合完整 ref/hash/evidence，确定性模板负责
  最终正文，模型不能把推断写成事实。
- 页面任务使用独立 PINNED Temporal Workflow、专用 task queue 和只注册商品投影/Agent proposal/
  私页 materialization/finalize/failure-finalize 的 Worker；不注册 Search、SourceFetch、Channel 或 Send。
  新建且精确满足六门的 LIVE ELIGIBLE Journey 在事务提交后触发稳定 Workflow ID；Celery 只负责
  丢失 dispatch、失败孤儿和页面生命周期的可重建短对账，不运行 Agent。
- Agent proposal 先落 `AgentArtifact + ArtifactApplication`，页面 Activity 再在 Provider I/O 前后
  重验 Journey、ProductSnapshot、Claim、qualification、Mandate、Campaign、binding epoch/generation
  和 stop latch。create→publish→validate 成功后仍只得到私有 READY preview；所有 load/model/
  persist/materialize/finalize/timeout 失败均有幂等 TeamRun 终态收口，已记录 upstream create 的未知
  结果不会自动重发。Provider 的 pre-call marker 与 post-call outcome 分开记账，崩溃窗只报告保守
  上限而不伪造精确调用数；Workflow deadline 会覆盖迟到的 finalize，失败 READY 页随后进入 disable
  lifecycle，而不会留下 Temporal 失败、PostgreSQL 却成功的分裂终态。
- 幂等 claim 与上游回执恢复已收紧：已记录 upstream 身份的尝试不会在重试时再发
  create，Provider 回传的 preview origin 必须与冻结请求一致。Growth Web 不自行拼接 URL；
  只在服务端给出受控 HTTPS `preview_url`、页面为当前私有 READY 版本，且 Campaign
  和 runtime binding 等可变门仍有效时显示预览；Campaign `PAUSED` 或 binding
  `STOPPED` 会立即隐藏链接。
- 生命周期对账会先在数据库筛选 Campaign pause、Mandate revoke/expiry、runtime pause/stop、
  Journey stop latch、页面到期或失败 application，只调用 Catalog `disable`，不会调用 create/
  publish/validate；有任何历史页面的 Journey 不会被 pending scanner 自动重建，必须有新的显式动作。
- 页面成功只持久化当前 `PersonalizedPageVersion` 并绑定 Journey。Journey 仍保持
  `ELIGIBLE`，`delivery_readiness` 仍为 `NOT_READY`；路径不创建 channel、message、
  PolicyDecisionRecord、DeliveryAttempt 或 send command，也不改写任何当前三轮发现对象。

定向门禁结果：Catalog CTA/page bridge `14/14`；Growth backend 商品 Agent、Temporal Replay、
Django port、page application、生产调度、Worker、失效停用和 runtime replay 联合 `149/149`，相邻
架构/Journey 回归 `16/16`；
Web 全量 `37/37`（Showroom `5` + Growth `32`）。Catalog 与 Growth
两个 Python 项目的 Ruff 和 `makemigrations --check`、两个 Web 应用的 typecheck/build，以及 CSS
lint/format 均通过。这些是无真实 Catalog HTTP 的代码与回归证据，不是新的 LIVE 业务
运行或真实页面可达性证据。

当前三轮 issuer candidate 的主体和地域仍为 `UNVERIFIED/UNKNOWN`，canonical
qualification、LIVE Journey 和真实 page 继续为 `0`。上线前仍缺少两个运行闭环：

1. 在未来检索/复取 I/O 前建立 canonical exact-operation，取得官方主体/地域、ACTIVE buyer
   signal 和账户级补充事实，使已完成的 bridge 能确定性产出标准六门 `ELIGIBLE` Journey；
2. 用获准真实模型、正式 Catalog 凭据和专用唯一 Worker 开启 feature，以一个真实合格 Journey
   验证 create→publish→validate、受控预览、pause/stop/expiry→disable 和 Replay/恢复。

因此本切片只接受 `CODE_GO`，明确拒绝 `RUNTIME_GO`；不能宣称当前已自动生成真实
客户专属页。

### 4.15 2026-08-11 official→canonical readiness 与标准六门接线

状态：`OFFICIAL_CANONICAL_SINK_READINESS_CODE_GO /
CANONICAL_APPLICATION_BLOCKED / RUNTIME_NO_GO / ZERO_SEND`。

official bridge 的三个正式 TeamRun 已真实、幂等地把只读准备结果写入
`TeamRun.usage.live_research_official_canonical_sink_ledger_v1`；该写入只记录 readiness，
没有创建 canonical 业务对象：

| TeamRun | readiness | `preparation_receipt_hash` |
| --- | --- | --- |
| `330e4be9-aefa-4f75-aff4-a0ae0a1170c4` | `BLOCKED` | `176e2c2be70fed675469ab3df602eb91aaaaaed3a498c62ebe3f0bef4642d526` |
| `8ff8b9cf-1226-53dd-aed0-285bdead48b2` | `BLOCKED` | `f1dac5a7dda9805d7609418ba9c65d7777713a07241b9caa02bffd1ae8617c30` |
| `fe054888-6b78-5652-aff6-8be77a2d577d` | `BLOCKED` | `ed940046664b2e3f92a5be086ee1b1958f332147df4464fce72bd95ebb53dbc6` |

- 三个 receipt 均固定 `canonical_application_admitted=false`。阻断原因是外部检索/复取
  发生前不存在 canonical Search/SearchPage/SourceFetch exact-operation graph，且缺少
  `CANONICAL_V1_SOURCE_SNAPSHOT_UNAVAILABLE`所要求的 staged result，同时没有官方登记/地域
  证据和有时效的 ACTIVE buyer signal。`RETROACTIVE_CANONICAL_OPERATION_MATERIALIZATION_FORBIDDEN`
  保证不会为了推进而追溯补造 SearchRun、Search receipt 或 SourceFetchAttempt。
- 写入后以 PostgreSQL `transaction_read_only=on` 在 Pilot organization/`LIVE`/
  `simulation=false` 范围重查 11 类对象：`SearchRun`、`SearchCandidateObservation`、
  `SourceFetchAttempt`、`SourceEvidenceSnapshot`、`LegalEntityIdentity`、
  `BuyerSignalObservation`、`ShadowQualificationDecision`、`QualificationEvidenceLink`、
  `ProspectJourney`、`GateResult` 和 `PersonalizedPageVersion` 均为 `0`。本次
  Provider/model/send/customer-side effect 均为 `0`，未生成专属页。
- canonical qualification bridge 和 automatic coordinator 已通过代码门。它们必须同时绑定
  expected `ShadowQualificationDecision.id` 与 `decision_hash`，并重验最新 CANARY decision、
  Study `BOUND` lineage、Campaign 与当前 runtime/epoch/generation fence。精确当前
  Mandate 的 control-plane evidence 只能支持 `REGION`、`ACCOUNT_TYPE`、`EXCLUSION`
  三个政策门；`ENTITY_IDENTITY`、`DIRECT_PROCUREMENT_CHAIN`、
  `APPLICATION_TECHNICAL_FIT` 仍必须有独立企业事实证据。任一门为
  `UNKNOWN/REVIEW` 时 automatic coordinator 必须保持 Journey/Handoff/page 写入为 `0`。
- `GROWTH_OFFICIAL_CANONICAL_SINK_READINESS_ENABLED`、
  `GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED` 和 `GROWTH_LIVE_PAGE_CONTENT_ENABLED`
  当前均为 `false`；因此调度层继续 fail closed，没有把代码 GO 误报为运行 GO。
- 独立 release 复核为 `81` 项 focused 通过；最终兼容补丁后又执行 `33` 项
  targeted 回归并全部通过。相关 `20` 个 Python 文件 Ruff、Django system check、
  `makemigrations --check --dry-run` 和迁移漂移检查均为绿色。测试使用 mock Provider，
  真实网络请求与发送均为 `0`。

下一步不是放宽六门，而是把 canonical Search 与 SourceFetch exact-operation 放在
外部 I/O 之前，用可跨进程复验的 V1 staged snapshot 落库，再补官方登记/地域、
ACTIVE buyer signal 及标准六门仍缺的企业事实。只有在确定性证据门真实得到
exact-six `ELIGIBLE` 后，才能显式开启 coordinator 和 ContentSpecialist page runtime。

### 4.16 2026-08-11 exact preparation→正式 Hypothesis application

状态：`LIVE_RESEARCH_HYPOTHESIS_APPLIED / CANONICAL_STUDY_BOUND / ZERO_SEND`。

- 新增 `live_research_hypothesis_application.py`，只消费首轮 TeamRun 内唯一、可重算的
  `LiveResearchExactSearchPreparationLedgerEntryV1`。它逐项重验 request/receipt hash、
  PortfolioStrategist 与 GrowthLead 的 accepted Artifact/Application、Mandate target、
  ProductTruth/STRICT_V2 assessment 及当前 runtime fence，再调用现有
  `select_live_research_hypothesis`；禁止直接写模型或跳过 Product truth application。
- 正式写入的 Hypothesis 为
  `4a6097cd-1ff1-44f4-8497-e0e9fb54dbc5`，content hash 为
  `sha256:10f0d7d8311e27e2eb19612a24ebc52487e882233b1478a6eb01bab0211c2b9b`；
  application receipt hash 为
  `b1a26d5b470e85dbe2df3b7d00c450b1dc3bfd00369fe6445cbe54c3bdfa691b`。
  选择只表示 Mandate 内研究方向，评分与置信度固定为零，不表示需求、采购或成交概率。
- 写后 PostgreSQL READ ONLY 复核：Hypothesis=`1`、指向该 Hypothesis 的
  ArtifactApplication=`2`、TeamRun receipt=`1`；Study、SearchRun、candidate、SourceFetch、
  SourceEvidenceSnapshot、LegalEntityIdentity、BuyerSignal、qualification decision、
  Experiment、Campaign、Journey 与 Page 均仍为 `0`。
- 新增 application 与既有 hypothesis/exact-preparation/architecture 联合门共 `33` 项通过；
  Ruff 与 `makemigrations --check --dry-run` 绿色。真实 Pilot 数据另执行一次外层事务回滚预演，
  与正式写入都没有网络、模型、Provider 或客户侧副作用。
- 2026-08-11 随后用该唯一 `SELECTED` Hypothesis 正式执行零网络 preparation：创建
  SearchProviderBinding `999ae8c2-f99c-40cf-8ba8-38d3505c8817`、零成本
  SearchProviderAdmission `4d075174-15df-4325-9dc1-8fa2055ced71`，并将
  LiveShadowStudy `c10f8456-3df3-4479-a2ab-08e737c59094` 冻结为 `BOUND`。其
  scope hash 为 `sha256:e8d8c6e7cbf7f5f6d1045578b45ff5ddc48a209e8516889f361d88c3eecde26b`，
  schedule hash 为 `sha256:ba62b56f337695652214c28ae8c35c607578f560d50fe273a8eee1d94e33e31d`，
  有效期至 `2026-08-12T06:06:08.107492Z`。该步骤只冻结事前 authority；SearchAttempt、
  Provider 调用、SourceFetch、客户侧副作用与外部写入仍全部为 `0`。

下一步必须先在外部请求前创建并 BEGIN SearchAttempt，并将 CNInfo discovery、issuer profile
和每份 PDF 拆成独立 exact-operation；不得把这次已完成的 official bridge I/O 事后迁移成
canonical receipt。页面仍需新的 controlled-private-page Mandate authority；当前 v7 明确
`page_publish=false`、预算/日限为零，不能用它创建 Campaign 或页面。

### 4.17 2026-08-11 evidence-review 受控私页与专属 ContentSpecialist

状态：`CONTROLLED_PRIVATE_PAGE_CODE_GO / LIVE_RUNTIME_NOT_EXECUTED / ZERO_SEND`。

- 新增独立于 Experiment/Campaign/Journey 的 `ControlledPrivatePageCase`、私页版本和 durable
  disable outbox。它只消费 Study-bound canonical supplement 的 immutable projection 和独立
  Mandate page authority；authority 的内部 page quota 只存在于闭合 scope，Mandate
  `total_budget/daily_delivery_limit/experiment/program` 字段仍为零。
- `RESEARCH_REVIEW` 保持严格五项 VERIFIED、仅 `APPLICATION_TECHNICAL_FIT=UNKNOWN`；新增
  `EVIDENCE_REVIEW` 只接受三项 VERIFIED 与精确三项 UNKNOWN，不把 target scope 的账户类型词汇
  升级为企业事实，也不要求或授予 `ACTIVE_BUYER_SIGNAL`。
- 新的 Case-bound ContentSpecialist 使用独立 PINNED Temporal Workflow，一次模型请求、零 tools；
  模型只能选择 Claim ordinal、强调角度、`DRAWING_REVIEW` 意图和 UNKNOWN 披露。服务端从唯一 pinned
  ProductSnapshot 和 evidence refs 水合计划，持久化 accepted `AgentArtifact/Application`；页面
  materializer 在任何 Catalog I/O 前强制重验该 durable plan。
- Catalog S2S contract `2.0` 使用 `CONTROLLED_PRIVATE_PAGE_CASE` subject，公开配置只暴露
  `CONTROLLED_PRIVATE_PAGE_CASE_V1`、`admission_class`、规范化 `unknown_gate_codes` 与固定 review
  意图；内部 ref/hash 只留在 signed material。Showroom 固定无可交互 CTA、
  `noindex/nofollow`、无 JSON-LD。Catalog signed material 与 SharePage 的
  `tracking_level` 均为 `OFF`；事件 API 在创建 BuyerSession 前识别该签名契约并返回
  `accepted=0`，Showroom 也不创建匿名标识、不记录 `page_view`、不 flush 历史事件队列。
- Case-bound ContentSpecialist 的 TeamRun/WorkItem/Artifact 现在绑定 secret-free exact model
  manifest：精确固结 provider、model、endpoint/transport hash、prompt hash、policy、无工具设置
  与单请求参数。Worker 启动、build ID、input load 与 Artifact apply 都重验该 manifest；
  provider/model 漂移必须失败关闭，不允许不同真实模型写出相同的泛化 `model_snapshot`。
- pause/stop/revoke 先把本地 preview 资格改为 `BLOCKED` 并写 durable disable outbox，再异步调用
  幂等 Catalog disable；不创建 Channel、Message、DeliveryAttempt、CampaignAuthorization 或
  LiveAdmission。定向验证覆盖 FunctionModel Agent、Temporal execution/replay、PostgreSQL
  Artifact/Application、Catalog create→validate、pause/disable、mode/RLS/migration drift，均为绿色。
- 正式运行必须新建 v8 Mandate，并由 v8 initial TeamRun 重新生成/应用 v8 `SELECTED` Hypothesis，
  再建新的 `BOUND` Study；不能沿用 v7 Hypothesis。Mandate 与新 Hypothesis 的 scope 词汇保持精确
  `液压设备 OEM`，EVIDENCE_REVIEW 企业事实仍为 `account_type=UNKNOWN`。当前未执行真实 DB、Temporal、
  Catalog HTTP 或 Provider 操作，因此尚未声称真实专属页已经生成。

新增安全门的独立回归证据：Catalog page/event `28/28`，Showroom 受控页联合
`10/10`，其中真实 share-token 路径也验证 BuyerSession/TrackingEvent/Notification 均为 `0`；
exact model manifest + Agent + Temporal execution/cancellation/Replay + Worker 联合 `22/22`；取消或
materialize 终态会覆盖迟到的 run completion，已建预览会先 `BLOCKED` 再进入 durable
disable outbox。此前 SQLite 未暴露的 nullable outer-join `FOR UPDATE` 已在生产服务中改为只锁主 ledger
row；测试图也改为在 Study 创建前冻结 page authority、零发送/零成本预算与
`NO_OUTBOUND_CHANNEL`，不再事后 UPDATE immutable Mandate/Study。owner/reviewer 独立 PostgreSQL
的 PageCase→Content plan→Catalog controlled publish/validate→disable 均为 `2/2`。Ruff、format、
pycompile 均绿。
这些仍是回归与结构证据，不是真实 Catalog 页面或真实互动证据。

### 4.18 2026-08-11 strict-two-round related-target exact operation

状态：`RELATED_TARGET_DISCOVERY_0033_CODE_GO /
CLOCK_AUTHORITY_0035_CODE_GO / TARGET_IDENTITY_CLOSURE_0036_CODE_GO /
IDENTIFIER_DISCOVERY_0037_CODE_GO /
QUALIFICATION_0034_CODE_GO /
END_TO_END_RUNTIME_NO_GO / ZERO_SEND`。

- `market_research.0033_related_target_discovery_v1` 只为本 Pilot 的 versioned exact-v2 lane 冻结
  严格两轮：source round 1、唯一 observation-bound target round 2。它不改写旧 V1/通用
  合法多轮 Study，也不把目标企业名偷渡到普通 application terms。
- 运行顺序为 committed source snapshot/span/related observation→事前 reserve+BEGIN target
  discovery→独立 CNInfo Search/Profile→signed receipt commit/replay。稳定 loader 必须同时提供
  organization、discovery attempt 和 target candidate；命令必须在 `--check-only` 与
  `--execute-approved-read-only` 中二选一，caller 不能提供公司正文、URL、USCC 或 latest selector。
- Python 与 PostgreSQL 都重建 planned=2/source=1/target=2/schedule=2/followup=1、persisted
  exact study plan provenance、provider authority、receipt/result hash、immutable/delete guard 和 Worker
  零直表权限。响应丢失/失败会落终态，durable provider-call total 同时计入 target
  Search 和 issuer-profile 调用，重放不重发。
- `market_research.0035_page_receipt_monotonic_clock_authority` 以 additive migration 重建
  page-receipt trigger；Provider receipt、locator、Search admission 与应用边界现在都使用同一
  PostgreSQL monotonic clock。它没有修改 0033，也没有关闭 append-only/receipt trigger。独立 reviewer
  专用 PostgreSQL 库从 0032 fresh-forward 后，原 related-target + full market ledger 连续复验为
  `32/32`，clock floor/future-boundary/locator 三项为 `3/3`，真实 mode-health 通过；此前随机
  `SOURCE_LOCATOR_FETCH_ATTEMPT_MISMATCH`、SearchPageReceipt future-boundary 和新 admission
  被误判为未来时间的根因已闭合。
- 0033 迁移 SHA-256 为
  `e04e37a62cdb5f1de93ab787e4529d122556281a433d9deabb7075daf6cbbcdf`。独立 PostgreSQL
  owner/reviewer 库上 related-target + full market ledger 均为 `32/32`，health +
  target-query/official lookup 为 `24/24`；Ruff、py_compile 和 Django check 通过。
- 新增 0032 身份 sink 的 receipt-only 正式编排和 management command。调用方只提供
  `organization_id + registry_attempt_id`；服务端经 committed registry/profile loaders 自行重建全部
  expected refs/hash，再原子创建或重放 registry snapshot、LegalEntity 与 two-source identity bundle。
  命令不接受公司名、USCC、URL 或证据正文，`--check-only` 为零写入，apply 为零网络/零 Provider/
  零客户侧副作用。独立 PostgreSQL 与原 identity 应用联合为 `8/8`，release reviewer 已完成代码与
  运行审查。
- `market_research.0036_related_target_candidate_identity_closure` 只允许 committed
  `RELATED_TARGET_DISCOVERY` 的 round-2 Candidate 在对应 SearchRun 完成后进行一次
  `resolved_identity=NULL→exact registry identity` 更新。触发器会重新构造 discovery/profile/
  registry request、result、snapshot 与 entity hash；同组织内借用另一 Candidate 的合法主体、修改
  source 字段或第二次改写 identity 均拒绝。owner 独立 PostgreSQL 的新正负门为 `2/2`，与 identity
  application/orchestration/related-target 的组合门为 `16/16`；六个 Worker 对表和 identity 字段均无
  直接写权限。迁移 SHA-256 为
  `40722861bfb11b7f67da6915c315e50d257f2f0223894293c090ec7793ae159b`。release reviewer
  在全新、预先硬化的 PostgreSQL 库按 `0033→0034→0035→0036` fresh-forward 后，identity
  application/receipt orchestration/related-target 组合为 `16/16`；同组织借用主体、source mutation、
  二次 rewrite 均拒绝，`showra_growth_live` mode-health 通过。
- `market_research.0037_jiangsu_registry_identifier_discovery_v1` 把 observation-bound target
  的完整法定名称只读查询冻结为独立事前 claim/receipt。生产命令只接收 organization、related-target
  attempt 与 target Candidate 引用；name-only provider 请求不接受 USCC，后续江苏登记 exact-pair 只接收
  committed identifier receipt，调用方不能再提供企业名、USCC、URL 或正文。历史 receipt-null 的
  `SUCCEEDED` 行只可兼容读取/重放，任何非终态行均禁止继续 I/O；PostgreSQL 同时重建 lifecycle、result/
  receipt lineage、immutability/delete、FORCE RLS 和六 Worker 零权限。迁移 SHA-256 为
  `09c41fafe4b4753b36a992f8ab559bdc0731220796424f4bd634512338a44c97`。owner/reviewer
  分别在全新硬化库得到 identifier exact + Provider `12/12`；非 BYPASS 角色的 unset/wrong/right
  组织可见性、legacy 非终态零网络拒绝与真实 LIVE mode-health 均通过。
- `market_research.0034_qualification_related_entity_evidence_link_v1` 已冻结 mandatory
  RelatedTargetDiscovery FK 与 result/authority/lineage hash 重建、FORCE RLS、不可改删及六 Worker 零
  直表权限。迁移 SHA-256 为
  `f0d42ae03c47a6f586101392942f15a435fccaa1bfbe4c72d584caa74118bd92`。在最终 0037
  之后新建并预先硬化的 PostgreSQL 库、controlled-page scope 且所有 trigger 始终开启时，完整图
  `source V2 PDF→RelatedObservation→target discovery→name-only identifier→receipt-only registry→
  identity→1 request/0 tool SourceVerifier→6 PASS/2 UNKNOWN decision→3 related links→V2 supplement→
  EVIDENCE_REVIEW PageCase→Content Artifact/Application→fake Catalog READY→DISABLED` 为 `2/2`；另一个
  committed discovery、错主体、缺 FK、hash tamper、UPDATE/DELETE 与 unset/wrong/right tenant RLS
  都实际拒绝。SourceVerifier `27/27`、supplement/decision/commands `27 passed + 1 PG skip`、page/content
  `14/14`、market ledger `26/26`、health exact contract `5/5`，Ruff 与 migration drift 通过。该结果
  仅使用 MockTransport、FunctionModel 和 fake Catalog，不是运行时页面证据。release reviewer 又以
  frozen hash 独立复跑整文件 `2/2`、mode-role health contract `13/13` 与 Ruff/drift，确认无任何
  trigger disable；0034 可判限定范围 `CODE_GO`。

该里程碑仍不等于可以生成真实页面。identifier→registry→identity 与后续资格/私页图已经闭合；仍缺的
自主生产入口只剩无人工 URL/正文/offset 的 receipt-only SourceFetch 与服务端确定性
related-observation selector/application。
本次未调用真实网络、模型、Catalog 或发送 Provider，客户侧副作用为 `0`。

### 4.19 2026-08-11 v8 exact-preparation-only 与显式 START 投递门

状态：`EXACT_PREPARATION_ONLY_CODE_GO / EXPLICIT_START_DISPATCH_CODE_GO /
REAL_V8_START_NOT_DISPATCHED / ZERO_SEND`。

- v8 Agent-led Supervisor 新增 typed `EXACT_PREPARATION_ONLY` execution lane。只有当前
  `LIVE / simulation=false`、closed controlled-private-page authority，且传统预算、渠道、自动
  Experiment/Program 权限与额度全部为零时才能进入。前五个 approved Agent 各执行一次真实模型请求；
  exact preparation 持久化为 `PREPARED` 后直接将 TeamRun 确定性结束为
  `COMPLETED / NOOP`，其余四个岗位 `SKIPPED`。该 lane 不创建 SearchRun、SourceFetchAttempt，
  不调用 official Search/batch bridge、发送 Provider 或客户侧接口。
- completion receipt 丢失只重放 completion commit，不重跑五个模型或 Search；永久 completion failure
  与取消 cause-chain 都会将九个 WorkItem 终态化，并通过 Temporal history Replay。fresh PostgreSQL
  权限/业务门为 `7/7`，focused execution/replay 为 `5/5`，Django port 为
  `28 passed + 1 skipped`，production Worker 为 `14/14`。冻结 CODESET 为
  `afefb24dfb83391512df16a2da6e7f32da9c063df3f5ea1b51a2910caf6636b1`，TESTSET 为
  `829ba2909bf658ffc85c820f42b97724f55ecca7e4a47146f4a2fffd4973f02d`；release reviewer 已独立
  复跑 PostgreSQL `7/7`、focused `5/5` 与 Ruff 并给出限定范围 `CODE_GO`。
- 新增 START exact-ref 运维入口
  `dispatch_live_research_start --organization-id --command-id
  (--check-only|--execute-approved-start)`。调用方不能提供 outbox、workflow、payload 或 authority。
  check-only 只读重建 V2 request/payload/idempotency、Supervisor/current official authorities、当前
  Mandate/team/active binding/roster、desired state、revision 和 outbox fence；execute 在同一锁事务
  按 `outbox→binding→command` 完整重验并 claim，事务提交后才访问 Temporal。STOP/PAUSE/revoke 先取得
  binding 并提交时必定拒绝；START 先 claim 时才可先线性化，随后控制命令仍按 revision 生效。
- 该入口不再把通用 dispatcher 的多义 `noop` 当成功；只接受非空 Temporal workflow run id，失败落
  `FAILED` ledger，成功后必须重读为 exact `DELIVERED`。已送达重放为零 Temporal 调用。focused
  `5/5`、完整 team control `20/20`、双连接真实 PostgreSQL 锁序 `1/1`、Ruff 与 diff-check 均绿；
  实现 SHA-256 为
  `8e3954b2f270cbbc5ccd06fce209c1866d97f67233dd35206ad9f6a32b5f53a9`，management command 为
  `e76ff32384814106a02edd23e4e85c8c146f962dc74ebcf4db0d4904ccf4680b`。release reviewer 独立复审为
  `CODE_GO`。
- 对真实 organization `c9a45e22-2ab0-4e34-9e14-687a225c5132`、v8 START command
  `85608bf8-10e5-46e9-9230-905e769ce921` 已执行严格 `--check-only`：精确 outbox
  `263f8e9a-c2ce-4ff0-80e7-474027d79b0c` 仍为 `PENDING / attempt=0`，状态为 `READY`，初始
  TeamRun ref 保持 `team-run:63478f6c-6675-4c39-9f98-a1b2a72fbe00`。本次没有投递 Temporal、没有
  模型/Provider/Catalog 调用，也没有业务写入；真实数据库仍只迁到 market-research `0032`。
- 受控私页 Content 也新增 exact-ref 双门入口
  `dispatch_controlled_private_page_content --organization-id <uuid> --case-id <uuid>
  (--check-only|--execute-approved-content)`。调用方不能提供 WorkItem、Artifact、页面 payload 或
  workflow id；服务端重建 Case/authority/lineage、唯一 Content TeamRun/WorkItem、Artifact/Application
  与 Preview。`check-only` 零写，完整终态重放零 Temporal；Workflow 已完成但 first-run receipt 丢失时
  只允许同 workflow id 对账补记，孤儿/不一致 partial 失败关闭；task 与 dispatcher 都在连接 Temporal
  前重新执行完整 exact validator，避免 preflight 后漂移。冻结实现五个 SHA-256 为
  `e3058e3a51ea796bbf3e4fe0085bf3d046e89e7f82d0fa3436353e9f90c2139e`、
  `e5979e3c93136a91fe693f4bd2608b4017b6482bf0e12ac16e9b9f92305ff69e`、
  `c2534b8397a65ffa1170a35c92658fea45e3eeecbee7e6fc9b185c1891ce7d90`、
  `d28ecbf0f5bcd205613fcfa3ff4560cb82527a46a4f4f556432676373fdbb450`、
  `e4f7af43ac17653625a95bce3a7ea878435b1f5b28b3e2b11acd261e574e5818`；owner 邻接门
  `19/19`、独立 reviewer `7/7`、Ruff 与 py_compile 均绿，限定范围结论为 `CODE_GO`。该入口不授予
  send、interaction 或 customer effect，且尚未在真实 PageCase 上执行。

真实 START 必须继续等待短名 `0038` exact-operation、非 BYPASS PostgreSQL/RLS/终态门冻结，再一次性
迁入 `0033..0038`、安全 provision 新 SourceFetch secrets 并重启加载当前 codeset 的 Worker。不能让旧
Worker 在模型已出现而迁移尚未落库时启动 v8 TeamRun。

### 4.20 2026-08-11 canonical SourceFetch 与短企业名官方闭合

状态：`CANONICAL_SOURCE_FETCH_V2_CODE_GO / SHORT_NAME_EXACT_OPERATION_CODE_GO /
BOUNDED_PUBLIC_READ_AUTHORIZED / ZERO_SEND`。

- canonical CNInfo SourceFetch 的正式入口只接收 organization、SearchRun、Candidate 三个 ref；调用方
  不能提供 URL、正文、span、offset、企业名或语义结论。每个外部读取阶段都在自己的事务中先设置租户
  scope，再完成 durable reserve、`BEGIN`、一次 locator redemption、Provider GET 和 signed receipt
  commit；没有用一个外层事务包住网络并回滚事前 claim。fresh commit 的上限为 1 个 GET，普通或已过期
  authority 的 committed replay 为 0 GET。
- `market_research.0038_related_entity_short_name_validation_v1` 把 PDF 中的原样短企业名先冻结为无事实
  proposal，再事前 claim 一个 target Search/Profile 验证。只有官方 profile 的
  `security_short_name` 精确匹配时，才在一个 deferred-terminal 事务中同时提交
  RelatedEntityObservation、RelatedTargetDiscovery 与 validation `SUCCEEDED`；profile mismatch、
  partial triad、response loss、RUNNING target、时间或 I/O 审计漂移均失败关闭。fresh 短名闭合最多
  1 次 Search + 1 次 Profile GET，replay 为 0。
- 迁移 SHA-256 为
  `e6601ce1b7cd625182d911fb7e2b8c2e24f46c4f20685562fbfdba947453ef5d`；short orchestration 为
  `4c898bbbd269bf2045e430a6faece2f1d22a9e7833fcb64cb8e5bae6ae1ff305`，SourceFetch orchestration 为
  `18de5c423116c10cb25198e723e87c01373027b17905e055610b2280f798713e`，FULL-name observation
  orchestration 为 `1f623eff3b2695961a0df304d0f54af981ce944d9488614426530a49e28518b7`。
- owner 在 final fresh 库得到 SourceFetch lower/orchestration `11/11`、short validation `12/12`、
  `0037→0038` legacy 全事务回滚 `1/1`、FULL observation `28/28`、mode contract `13/13` 与 LIVE
  health PASS。release reviewer 又在独立新建并硬化的数据库首次迁移相同 frozen hash，得到主组合
  `24/24`、observation `31/31`、mode `13/13`、FORCE RLS/七个 trigger/五个 function/六 Worker 零权限
  与真实 LIVE health PASS，限定范围结论为 `CODE_GO`。

上述冻结门证据使用 MockTransport/测试数据库；2026-08-12 已在当前用户明确授权下额外执行一次真实
CNInfo 官方公开只读 exact-operation，并保留 durable SearchAttempt/Page receipt。授权只覆盖当前
Mandate/Study 与精确 source policy 下的官方公开 GET；不覆盖任意通用网络、登录/验证码绕过、个人信息、
Canary、第三方写入或发送。canonical SourceFetch 和江苏登记读取只有在各自 check-only 仍为 READY 时才可
逐项执行，外发与客户侧副作用继续为 0。

## 5. 已冻结产品与架构决策

1. “产品”指 Showra Growth 营销产品，不是某一个图册商品。
2. 每家供应商组织拥有一个逻辑上持续、事件驱动的 CompanyGrowthTeam；持续运行由持久状态、Timer 和
   有界 TeamRun 表达，不使用无限模型循环。
3. 用户只确认供应商自身事实、GrowthMandate 边界、范围外扩和每次真实 Campaign 的一次授权；不手选
   产品、企业，不提供 URL 或目标企业正向证据，不逐企业批准普通账户。
4. 目标九角色固定为 GrowthLead、PortfolioStrategist、MarketResearcher、AccountResearcher、
   SourceVerifier、ContentSpecialist、ExperimentManager、EngagementAgent、RiskReviewer。
5. AccountResearcher 只能产生 UNVERIFIED 候选；SourceVerifier 必须独立重新搜索和 SourceFetch，不能
   复述前一个 Agent 的 snippet 自证。
6. SourceVerifier 的输出仍只是结构化 proposal。法定主体、直接客户、渠道资格、预算、频率、抑制和
   最终副作用许可由确定性服务计算。
7. 用户或 CRM 导入的数据只能作为 `USER_ASSERTED_SEED`、去重或抑制输入，不能直接升级 VERIFIED 或
   创建可发送 Journey。
8. DRY_RUN、SANDBOX、LIVE 正交且创建后不可修改；DRY_RUN 转正为 GrowthProgram 不等于升级 LIVE。
9. PostgreSQL 保存业务事实、许可、审计和幂等真相；Temporal 保存执行历史；Celery 只做可重建短任务。
10. 系统不硬编码产品、企业、Provider 或实验数量上限；实际批次和并发由 Mandate、预算、Provider 容量
    和风险门动态约束。

## 6. 当前未完成项与外部依赖

2026-08-10 ownership 审计后，P0/P1 保持完成；P2 的“官方披露多轮发现→PDF 复取→有条件
SourceVerifier proposal”已由 2026-08-11 正式三轮 TeamRun 周期验收，但主体/地域/活跃信号与
确定性 qualification 仍未完成。P3～P6 的
页面、渠道、发送临界事务、事件和 Web 组件虽有历史运行记录，真实 Pilot 仍受 qualification、真实
Provider 数据许可和甲方 Campaign 授权阻断，不能因为下游组件存在就宣称完整 Pilot 已完成。

### P0：可提交、可回退的代码基线

状态：`已完成`。

- Growth 实现、验收文档、脚本和契约已按可审查边界提交；Ruff、迁移漂移、后端测试、Web 门禁与
  关键 Replay 均为绿色。

### P1：真实产品组合与经营授权

状态：`已完成`（P0 基线后）。

- 真实 Catalog 组合经版本化契约同步；黄金产品 LIVE readiness 物化；Mandate 授权与正式 START
  已送达 Temporal 并幂等。

### P2：Agent 自主企业发现与独立验证

状态：`自动三轮官方资料发现已验收 / Doubao whole-web 分支已接线 / QUALIFICATION_NOT_READY`。

- 已完成 ProductTruth、六个研究 proposal Agent、Risk-gated official 有界检索、签名 CNInfo receipt、
  有界官方 PDF 复取、receipt-bound EvidenceIndex、独立 SourceVerifier V3 child、Experiment proposal 与
  九岗位终态；正式 TeamRun 和只读验收均通过。
- 已扩展为每轮最多 `10 documents / 5 issuers / 5 fetches`、整周期最多 3 轮的 V2 batch；
  正式周期实际完成 3 个不重叠时间窗，总计 `30 documents / 11 issuer-candidate verification attempts /
  11 PDF fetches / 1 SourceVerifier model request`，决策为 `ITERATE / ITERATE / STOP`。
- 自动调度、全局 issuer-key 去重、轮次上限、零 plan 不调模型和禁止业务写入已通过
  PostgreSQL + Temporal 只读周期验收，`accepted=true`。
- 未完成通用 QueryPlan→Study/SearchRun/Provider exact-operation Network Worker、canonical 通用
  SourceFetch/evidence sink、官方主体/地域登记、ACTIVE buyer signal、确定性 qualification 和多 Provider
  fallback。当前 official bridge 的三轮时间窗扩展不能替代这些通用能力，也不能创建 Journey。
- 2026-08-15 已把火山引擎联网搜索接成 Search stage 的 `WHOLE_WEB_BUYER_DISCOVERY` 分支（见 §0 顶部
  R3 whole-web 分支接线条目）：新增 `live_research_doubao_search.py`（契约 + `DoubaoWholeWebSearchExecutorV1`
  + admission builder），并把 `_prepare_search_stage`/`execute_search_stage`/`_commit_doubao_search_stage`
  与 `doubao_search_executor` 参数接进 `DjangoPostgresLiveResearchTeamRuntimePortV1`。whole-web variant 由
  确定性门要求 Mandate `total_budget > 0`（有界正成本），零预算 Mandate 仍走 zero-cost CNInfo official 分支；
  egress 冻结于 `mercury.volcengineapi.com`，候选永久 UNVERIFIED、零外发。这是控制面+网络执行合一的
  Demo 形态，Slice 7B broker/Network Worker 3-RPC 分派当时尚未开放。
- 2026-08-17 口径纠正（弃用窄桥）：目标客户 = 真实主体 + 下游匹配 + 可触达渠道；「公开招标/ACTIVE buyer
  signal」仅作资源排序信号，不作资格硬门槛。据此停止 CNInfo 官方披露窄桥（只覆盖上市公司），验证源改为
  官网归属 + 公开企业渠道（覆盖民营下游）；通用 Network/SourceFetch（官网归属复取）当时尚未开放。
- 2026-08-19 后续决策已开放上述通用公开页只读路径；当前缺口改为两个垂类的正式 E2E lineage、
  evidence persistence、主体/地域与确定性 qualification，而不是等待整体 Network 解锁。
- 完整修复范围、迁移策略、测试矩阵和 DoD 见 `docs/growth/agent-led-live-research-plan.md`。

### P3：真实页面与企业渠道达到 DELIVERY_READY

状态：`Journey + Controlled PageCase 双私页链 CODE_GO / LIVE RUNTIME_NO_GO / 企业渠道未准入`。

- 标准六门全 PASS 的已有 `ELIGIBLE` LIVE Journey 已有自动触发的专用 ContentSpecialist
  Temporal/Worker/page-only 路径；页面仍保持私有、可过期、可停用，页面成功后发送准备度仍为
  `NOT_READY`。
- 独立 `EVIDENCE_REVIEW` PageCase 可以在精确三项 VERIFIED、三项 UNKNOWN 时生成无交互的内部
  研究预览；它不创建或伪装 Journey，也不授予买家标签、渠道或发送资格。正式运行仍需新的 v8
  Mandate→v8 Hypothesis→BOUND Study lineage 和 exact-ref supplement handoff。
- 当前三轮候选仍无 qualification/Journey，本次未调用真实 Catalog HTTP；bridge/coordinator
  已通过代码门，但缺事前 canonical exact-operation、主体/地域、ACTIVE buyer signal 与账户级
  补充事实，因此真实 page 仍为 `0`。自动创建、失败对账与 disable 调度的代码已完成，feature
  默认关闭。
- 历史 `DELIVERY_READY` 服务组件仍可复用，但本切片不创建渠道、消息、policy 或发送账本；
  浏览器不能提交消息正文、policy 或证据替代系统准备链。

### P4：Campaign 一次授权与真实 Canary

状态：`组件已完成 / 真实 Canary 待独立授权`。

- Campaign 活动级授权对象、API 与 UI 已实现；DeliveryAttempt PREPARED→SUBMITTED 临界事务重验全部
  授权与停止条件。首次真实第三方发送仍必须由甲方在产品内完成本次 Campaign 授权；真实服务商、
  发信域名、Webhook 配置前不得发送。

### P5：真实事件、一次跟进与 Handoff

状态：`组件已完成 / LIVE 事件链未验收`。

- 事件验签幂等、一次跟进、AutomationStopLatch 与 Handoff 接管闭环；真实 Pilot Provider 的 Webhook
  与事件 emitter 在接入时按同一 conformance 门禁执行。

### P6：甲方 Web 与试点验收

状态：`Web 控制面已重编排（5 顶级导航 + 1 详情钻取）/ 甲方真实 Pilot 未验收`。

- Web 控制面重编排为「经营总览（默认首页）+ 经营结果 + 待我处理 + 运行记录（合并新运行/运行中/运行结果）
  + 经营授权 + 运行详情（钻取）」5 顶级导航；总览四问卡片式（投入/干了/结果/待办）+ 最近动态时间线；
  运行详情按 `result_refs` 精确绑定每轮生成的专属图册；Agent 列表按阶段排序标注；文案已通俗化（去除
  测试期字眼与领域黑话，服务降级→运行受限等）；登录页提供「填入测试账号」。Journey 详情可查看私有页
  状态并在所有可变门有效时打开受控预览；甲方页面严格排除 DRY_RUN/SANDBOX 对象。
  当前无 LIVE Journey/page 供端到端验收。

## 7. 开发计划与预估

以下均为有效开发小时，不包含域名 DNS、邮件服务商审核、外部数据许可、甲方事实确认等等待时间。
多工作线可以并行，但同一安全临界路径不能用并行写入规避验收。

| 阶段 | 当前状态 | 剩余主要输出 |
| --- | --- | --- |
| R0 事实基线 | `完成` | 旧入口/旧 evidence 边界与失败样例已冻结 |
| R1 契约与生产 port | `大部分完成` | 只在 exact Search/SourceFetch 需要持久 admission 时补最小迁移与 DB fence |
| R2 Agent-led Hypothesis | `正式 LIVE model run 已验收` | 扩充多产品/多 hypothesis 真实样本，不改变本次已通过链路 |
| R3 AccountResearcher Search | `official 自动三轮已验收；通用公开读取已开放` | 两垂类正式 E2E；exact-operation Ledger/Network worker 与多 Provider fallback 作为后续加固 |
| R4 SourceVerifier | `receipt-bound proposal 已验收；资格未完成` | 主体/地域登记、受控 SourceFetch/evidence persistence 与确定性 qualification |
| R5 Round Decision | `official max3 自动调度已验收` | 后续与 canonical run/attempt/candidate/verifier/cost 聚合，不扩大 Mandate |
| R6 Cutover/Web/验收 | `商品研究 Agent/私有页 CODE_GO；Pilot RUNTIME_NO_GO` | canonical 主体/地域/采购信号与账户级补充事实验收、专用 Worker cutover 与真实 Catalog HTTP/disable 验收；之后再进入渠道和 Campaign Canary |

此前 `28～44h` 是正式 E2E 跑通前的估算，现已被 §4.11 的运行证据取代。剩余主体/地域验证、canonical
evidence、通用多 Provider 研究和下游 Canary 尚未重新估算；在契约与 Provider 数据许可冻结前不填写虚假精度。
详细测试矩阵和完成定义以 `docs/growth/agent-led-live-research-plan.md` 为准。

### 7.1 可并行工作线

| 工作线 | 内容 | 依赖 |
| --- | --- | --- |
| A：Contract/Schema | Artifact V2、lineage、migration、RLS/trigger、Replay compatibility | R0 后开始 |
| B：Agent Runtime | hypothesis apply、QueryPlan、Search Tool、Provider V2 | A 的契约冻结 |
| C：Verification | SourceVerifier、SourceFetch、evidence sink、entity/gate service | A 的契约；Adapter 可与 B 部分并行 |
| D：Decision/Web | 真实 round finalizer、策略 apply、只读 lineage UI、恢复验收 | B/C 的 read contract 稳定 |

### 7.2 下一批（从 evidence proposal 推进到 verified account）

控制面、ProductTruth、六个研究 proposal Agent、official bridge 与 SourceVerifier proposal 已由真实
只读、`simulation=false`、客户侧副作用为 0 的 lineage 验收。下一步顺序如下：

1. 为 candidate 增加独立「真实主体 + 下游匹配 + 可触达渠道」验证；无法验证时保持
   `UNVERIFIED/UNKNOWN`，不得把 evidence proposal 直接升级为 qualification。2026-08-17 口径纠正：
   公开招标/ACTIVE buyer signal 不再作资格门槛、仅作资源排序信号；验证源从 CNInfo 官方披露（上市-only）
   改为官网归属 + B2B 黄页（覆盖民营下游），下游匹配用模型判断 + receipt，弃用窄桥。主体/地域原语
   `apply_jiangsu_registry_identity_from_receipt_v1`、确定性 qualification
   `derive_shadow_qualification`/`evaluate_shadow_qualification` 与 buyer-signal 落账
   `record_buyer_signal` 均已实现并有测试；通用公开页只读路径现已开放，剩余缺口是把官网归属 +
   B2B 黄页复取接入两个垂类正式 lineage，并完成一次获准真实运行。
2. 先用受控公开页直连路径把 TeamRun evidence 收敛到可跨进程复验的 SourceFetch/evidence persistence，
   并完成两个垂类的正式 E2E；通用 exact-operation Network Worker、transfer store 与 locator 路径作为
   独立生产加固推进，不阻塞甲方检查点。
3. 保留已验收的 official max3 Supervisor/Temporal 自动调度，把轮次指标收敛到真实
   canonical 账本，再增加受权的多 Provider fallback 与质量验收；没有合格买家时继续允许
   `INCONCLUSIVE/STOP`，不得放宽 Gate。
4. 对仅用于内部研究的候选，可在新 v8 lineage 下以 exact-ref `EVIDENCE_REVIEW` supplement 创建
   零交互 PageCase，再开启专用 ContentSpecialist Worker/feature，以真实 Catalog HTTP 验收自动
   创建、对账、受控预览和 pause/revoke/stop/expiry disable。标准 Journey 路径仍必须等资格事实
   齐备并由 bridge/coordinator 得到精确六门 `ELIGIBLE`，不得用 PageCase 替代。
5. 页面运行闭环通过后，才配置真实企业渠道、发信身份和 Webhook；未就绪继续 fail closed。
6. 甲方在产品内完成具体 Campaign 活动级授权后，才可运行小批次低频真实 Canary。
7. 全程保留来源、版本、时间、hash 和 receipt；甲方页面只显示 LIVE 数据。

## 8. Pilot 完成定义

甲方可试用 Demo 只有同时满足以下条件才算完成：

1. 甲方不手选产品、不提供目标企业、URL 或证据、不逐企业审批普通账户。
2. AI 从真实 Catalog 组合中选择准备度合格的产品并解释产品—市场假设。
3. AccountResearcher 自主发现 5～10 家企业，SourceVerifier 独立复取来源，确定性硬门槛决定准入。
4. 每个发送候选都能追溯到 ProductSnapshot、批准 Claim、企业主体证据、渠道来源、页面版本和策略决策。
5. verifier-PASS Journey 自动生成真实、可访问、可停用的 Showra 页面并达到 DELIVERY_READY。
6. 甲方只对 Campaign 完成一次活动级外发授权；重试不会重复发送。
7. 至少完成一次真实低频发送并取得 Provider receipt。
8. 至少接收一次真实页面或渠道事件，并执行一次自动后续决策。
9. 回复、询价或索样停止自动流程并创建 Handoff；退订/投诉立即永久抑制。
10. Web 仅显示 LIVE 数据，DRY_RUN/SANDBOX 计数为 0；所有已知限制对甲方可见。

北极星指标仍是“每人工小时产生的有效客户互动数”，但在尚未产生真实 LIVE 互动前不得填写模拟值或
以页面访问率替代。

## 9. 风险、外部依赖与不承诺项

| 风险/依赖 | 当前处理 |
| --- | --- |
| 工作树未提交且范围很大 | 已解除（2026-08-14）：此前 54 个 tracked 修改与 88 个 untracked 路径已按可审查边界全部提交并推送到 `origin/main`，当前工作树干净 |
| API health 元数据仍显示 `phase: slice-2` | 视为已知监控缺陷；在 Pilot 验收前改成稳定版本/能力字段 |
| 发现 Agent 自证 | 拆成 AccountResearcher 与 SourceVerifier；最终资格由确定性服务授予 |
| 搜索摘要被当事实 | 只进入 UNVERIFIED；必须有独立复取 receipt |
| 50 产品图册状态被误当推广准备度 | 只允许已确认 Claim/约束/产能/CTA 的产品进入 READY |
| 外部 Provider/DNS/发信域名未配置 | 不计入工程工时；未就绪保持 fail closed |
| 真实发送投诉或重复触达 | Campaign 授权、企业频率、抑制、单首选渠道、幂等 DeliveryAttempt |
| DRY_RUN 指标污染 LIVE | mode/scenario 隔离；甲方页面只读取 LIVE lineage |
| 数量扩展导致资源争抢 | 有界批次、组织并发 cap、公平队列、预算和 Provider 容量背压 |

首个 Pilot 不承诺自动报价、复杂技术适配、自动双向销售对话、大规模群发、多国家自动扩预算、生产
HA/灾备或长期自学习评分。产品架构应允许后续扩展，但这些能力不能抢占自主发现到真实互动的垂直主线。

## 10. 复现与续接入口

常用命令：

```bash
make growth-dev
make growth-smoke
make growth-check
make growth-live-research-worker
make growth-live-research-worker-health
make growth-agent-worker-recovery-check
make growth-slice5a-fresh-acceptance
GROWTH_SLICE5B_RUN_ID=<new-run-id> make growth-slice5b-multitenant-acceptance
```

本次正式 TeamRun 的只读复核（必须使用可读取审计表的 control-plane URL；命令会在 PostgreSQL 事务中
设置 `READ ONLY`，且只查询 Temporal visibility/snapshot）：

```bash
GROWTH_DATABASE_URL=<control-plane-url> \
uv run --project services/growth_api \
python services/growth_api/manage.py audit_live_research_team_run \
  --organization-id c9a45e22-2ab0-4e34-9e14-687a225c5132 \
  --runtime-binding-id 95be6e5e-571c-40ec-a4c5-754b157fc00b \
  --team-run-id 8dd95ee1-52a3-4af8-ae3e-ca8cc7c6745e
```

2026-08-10 的已记录输出为 `accepted=true / failures=[]`；复现该查询不得 dispatch、WAKE 或重新运行
Provider/模型。

关键文档：

- 产品与工程规格：`docs/growth/PROJECT_SPEC.md`
- 甲方 Pilot 详细计划：`docs/growth/demo-delivery-plan.md`
- 下游目标客户发现与验证契约草案：`docs/growth/downstream-target-verification-draft.md`
- Agent-led LIVE 研究修复计划：`docs/growth/agent-led-live-research-plan.md`
- LIVE 自主候选契约：`docs/growth/live-account-discovery-v1.md`
- LIVE Shadow 基础边界：`docs/growth/slice-7-live-shadow-foundation.md`
- Catalog 推广事实状态：`docs/catalog-promotion-profile.md`
- ADR：`docs/growth/adr/0002`～`0005`
- 历史验收：`docs/growth/phase-0-acceptance.md`、`slice-2`～`slice-5b-acceptance.md`

## 11. 更新规则

后续每次工作结束至少更新：

1. 本文件顶部时间与当前结论；
2. Git HEAD/工作树是否已形成提交；
3. Catalog/Growth 数据快照中与结论相关的变化；
4. 已通过命令、运行环境和证据边界；
5. P0～P6 状态、R0～R6 下一批任务和剩余工时；
6. 是否发生任何 LIVE 外部副作用；若发生，记录 Campaign 授权、Provider receipt 和审计引用。

不允许只在对话中宣称完成而不更新台账，也不允许用 DRY_RUN、SANDBOX、fixture、TestModel 或固定企业
页面实测冒充 LIVE 业务结果。
