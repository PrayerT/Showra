# Showra 阿里云基础设施筹备方案

状态：`DEPLOYMENT_IN_PROGRESS / FOUNDATION_AND_DATA_CREATED`
更新日期：2026-08-14
适用范围：Showra WMS、Catalog、Growth 有限 Pilot 及后续生产化

## 1. 不可触碰边界

当前阿里云账号内在 Showra 专用基础设施落地之前已经存在的所有云资源，均属于其他
项目，必须视为受保护资源。禁止对它们执行修改、复用、换标签、迁移、部署 Showra 工作负载、
绑定/解绑、启停、重启、释放或删除。

Showra 只允许操作同时满足以下条件的新资源：

1. 资源是在本方案审批后专门为 Showra 新建的。
2. 资源已进入 Showra IaC state 和资源清单。
3. 资源带有 `Project=Showra`、`Environment=pilot|staging|production` 和
   `ManagedBy=OpenTofu` 标签。
4. 每次云端变更都必须使用 IaC state 中的精确资源 ID allowlist；禁止按名称前缀、
   地域或“全部资源”做批量变更。

用户已于 2026-08-13 授权在当前账号内直接部署 Showra 专用资源；该授权不包含任何既有资源，
也不自动授权域名变更、第三方客户触达或真实外发。

## 2. 选型结论

- 当前采用同一阿里云账号内的专用 Resource Group、VPC、RAM 角色和 IaC state，不另建成员账号。
- 共用云账号时，新建 Showra 专用 Resource Group、VPC、RAM 角色、KMS 凭据、
  域名/子域名和 IaC state，不复用任何已有 VPC、ECS、RDS、Redis/Tair、OSS、CDN、ACR 或 DNS 记录。
- 地域冻结为华北 2（北京）`cn-beijing`，与仓库架构默认地域一致；Pilot 使用
  `cn-beijing-f` 与 `cn-beijing-h` 预留双可用区网络。
- 有限 Pilot 使用 ECS + 容器 + ALB，不引入 ACK。当服务需要多实例自动扩缩容或已有独立
  SRE 能力时，再评估 ACK/SAE。
- 服务、数据库、发布节奏和密钥必须保持 WMS / Catalog / Growth 边界；不使用拆 GitHub
  仓库代替运行时隔离。

## 3. 目标拓扑

```text
Internet
  │
  ├─ CDN → 私有 OSS 回源
  │          ├─ Showroom
  │          ├─ Catalog Admin
  │          └─ Growth Web
  │
  └─ HTTPS ALB（双可用区）
             ├─ Catalog API / Celery
             ├─ Growth API / Celery / Agent Workers
             └─ InvenTree Server / Worker

私网应用层
  ├─ Catalog API / Celery ── Catalog RDS PostgreSQL + Catalog Tair
  ├─ Growth API / Celery / Agent Workers
  │      ├─ Growth RDS PostgreSQL + Growth Tair
  │      └─ Temporal Server + Temporal 独立数据库
  ├─ InvenTree Server / Worker ── InvenTree RDS PostgreSQL + InvenTree Tair
  └─ 各服务按权限访问独立私有 OSS（产品素材/证据/WMS 媒体）

私有 ECS/Worker → NAT + 固定出口 EIP → DashScope / 已批准 Search/Source Provider
```

所有 ECS 和数据服务都只使用私网 IP。公网入口只允许 CDN 和 ALB；不给应用 ECS 绑定公网
IP，不向 `0.0.0.0/0` 开放 SSH、数据库、Redis、Temporal 或应用内部端口。

## 4. Pilot 资源清单

以下规格除标记为“已创建”的项目外，仍是建议的起步容量，不是价格承诺。实际规格需根据 Pilot 的
并发、图片量、ModelRun 和 Worker 耗时在压测后确认。

### 4.1 账号、网络和入口

| 资源 | Pilot 建议 | 边界 |
| --- | --- | --- |
| 账号隔离 | 当前账号内专用 Resource Group `showra-pilot` | 不让工作负载继承其他项目的 RAM 用户和运行凭据 |
| VPC | `showra-pilot-vpc` / `10.60.0.0/16` | 全新创建，不与其他项目对等连接 |
| vSwitch | 至少 2 个可用区的 ALB/App 交换机；数据服务使用对应私网交换机 | ALB 两个可用区均预留足够 IP |
| ALB | 1 个公网标准版，HTTPS，按 Host 转发 | 只转发到 Showra 私网 ECS；开启删除/配置保护 |
| NAT Gateway + EIP | 1 套固定出口 | Growth 真实公开信息搜索与模型调用只走受控 SNAT |
| DNS/证书 | 全新 Showra 专用域名，或在单独授权后新建子域名 | 未授权前不修改已有 DNS 和 CDN 域名 |

建议域名角色：

- `www.{showra-domain}`：Showroom
- `admin.{showra-domain}`：Catalog Admin
- `growth.{showra-domain}`：Growth Web
- `api.{showra-domain}`：Catalog API
- `growth-api.{showra-domain}`：Growth API
- `wms.{showra-domain}`：InvenTree，只向授权管理员开放

### 4.2 计算与容器

| 资源 | Pilot 起步规格 | 承载内容 |
| --- | --- | --- |
| `showra-pilot-catalog` ECS | 2 vCPU / 4–8 GiB | Catalog API、Catalog Celery Worker |
| `showra-pilot-growth` ECS | 4 vCPU / 8 GiB | Growth API、Celery、Company/Agent/LIVE Research Workers |
| `showra-pilot-wms` ECS | 2 vCPU / 4 GiB | InvenTree Server、Worker、Caddy |
| `showra-pilot-temporal` ECS | 2 vCPU / 4 GiB | Temporal Server；不运行业务 API/Worker |
| ACR | 全新专用实例，仓库默认私有 | Catalog、Growth、部署工具镜像；InvenTree 固定上游版本或复制到私有仓库 |

Pilot 可以每个业务服务先使用单 ECS，但必须把数据、镜像、日志和密钥放在 ECS 外部，以便
重建。首次真实商业生产发布前，Catalog、Growth 和 WMS 应至少各 2 个实例跨可用区。

### 4.3 数据服务

| 资源 | Pilot 建议 | 生产门禁 |
| --- | --- | --- |
| Catalog RDS PostgreSQL | 已创建独立 PostgreSQL 16 基础版，1 vCPU / 1 GiB、20 GiB ESSD | Pilot 后升双可用区高可用版；补 KMS 云盘加密、恢复演练 |
| Growth RDS PostgreSQL | 已创建独立 PostgreSQL 16 基础版，2 vCPU / 2 GiB、30 GiB ESSD | Pilot 后升双可用区高可用版；保留 LIVE/DRY_RUN/SANDBOX 角色和 RLS 门禁 |
| Temporal PostgreSQL | Pilot 可在单独数据库中使用专用账号；不与 Growth 业务表共库 | 真实商业生产前分离为专用 RDS 实例，含 `temporal`/`visibility` 数据库 |
| InvenTree RDS PostgreSQL | 已创建独立 PostgreSQL 16 基础版，1 vCPU / 1 GiB、20 GiB ESSD | Pilot 后升双可用区高可用版；WMS 禁止与 Catalog/Growth 共表或共账号 |
| Catalog Tair | 标准架构高可用版，256 MiB–1 GiB | 仅 Catalog cache/channel/Celery |
| Growth Tair | 标准架构高可用版，1 GiB 起 | 仅 Growth Celery/outbox/reconciliation；不作业务真相源 |
| InvenTree Tair | 标准架构高可用版，256 MiB–1 GiB | 只供 InvenTree cache/worker，不与 Catalog/Growth 共实例 |

RDS 高可用系列使用一主一备并支持故障切换，适合生产数据库；基础系列是单节点，仅用于开发测试
或可接受中断的微型站点。参见阿里云官方的
[RDS PostgreSQL 产品系列](https://help.aliyun.com/zh/rds/apsaradb-rds-for-postgresql/product-editions/)与
[PostgreSQL 高可用系列](https://help.aliyun.com/zh/rds/apsaradb-rds-for-postgresql/rds-high-availability-edition)。
Tair 选用标准高可用主备，不选生产单节点，参见
[Tair 标准架构](https://help.aliyun.com/zh/redis/product-overview/standard-master-replica-instances)。

### 4.4 OSS 与 CDN

建议使用 6 个独立私有 Bucket，用 Bucket policy 和 RAM 角色分开发布权限：

1. `showra-pilot-showroom-web`
2. `showra-pilot-admin-web`
3. `showra-pilot-growth-web`
4. `showra-pilot-catalog-private-assets`
5. `showra-pilot-growth-private-evidence`
6. `showra-pilot-inventree-private-media`

前三个 Bucket 仍保持 `private`，通过 CDN 私有 OSS 回源对外分发，不把 Bucket 改成
`public-read`。阿里云官方支持 CDN 使用受限 STS/角色签名访问私有 Bucket，参见
[OSS 私有 Bucket 回源](https://help.aliyun.com/zh/cdn/user-guide/grant-alibaba-cloud-cdn-access-permissions-on-private-oss-buckets)。

全部 Bucket 启用：

- 服务端加密（私有证据/素材优先 SSE-KMS）；
- 版本控制；
- 生命周期与过期删除；
- 上传类型/大小限制和短时 STS；
- CDN 流量异常告警、防盗链/必要时 URL 鉴权；
- 严禁把 Growth 私有 evidence、源文档、receipt 或 WMS 媒体放入公开站点 Bucket。

### 4.5 密钥、权限和审计

- 为 Catalog、Growth、Growth LIVE Research、Temporal、InvenTree、CI/CD 创建独立 RAM 角色。
- ECS 使用实例 RAM 角色与 STS 临时凭证，不在 ECS、仓库、镜像、环境文件或 CI 日志中保存
  AccessKey。阿里云官方也建议使用
  [ECS 实例 RAM 角色](https://help.aliyun.com/zh/ecs/user-guide/attach-an-instance-ram-role-to-an-ecs-instance)
  替代明文 AccessKey。
- KMS 凭据管家保存 Django secret、DB/Tair 凭据、Catalog–Growth 签名密钥、DashScope key、
  Search/SourceFetch HMAC、locator 加密密钥与 SMTP 凭据；每个凭据独立授权和轮换。参见
  [KMS 凭据 SDK](https://help.aliyun.com/zh/kms/key-management-service/developer-reference/secrets-manager-sdk/)。
- 日常运维不开放公网 SSH；使用云助手/堡垒机或临时授权的私网入口。
- 启用 CloudMonitor 资源指标与告警，日志进入 Showra 专用 SLS Project/Logstore；应用日志必须脱敏，
  不记录 token、密钥、原始私人信息或完整 Provider 请求。
- ActionTrail 是账号级能力，若会影响或采集其他项目操作，必须另行获得账号所有者授权；
  不得修改已有跟踪。阿里云官方说明其可将账号操作事件投递到 SLS/OSS 用于审计，参见
  [ActionTrail](https://help.aliyun.com/zh/actiontrail/product-overview/what-is-actiontrail)。

## 5. 服务和数据边界

### WMS / InvenTree

- 库存、仓库、库位和实际数量的权威源。
- 独立 InvenTree PostgreSQL、Tair、OSS 和 RAM 角色。
- Catalog 只能通过 InvenTree API 读取并形成带时间戳的库存快照，不直连其表。

### Catalog

- 产品、Evidence、Claim、Asset、发布状态和 Showra 页面的权威源。
- 独立 RDS/Tair/OSS/RAM 角色和发布流水线。
- 通过版本化 HTTP API 向 Growth 提供 Portfolio/Product Snapshot 和页面能力。

### Growth

- 独立 RDS/Tair/Temporal namespace/task queue/RAM 角色和发布流水线。
- PostgreSQL 是业务真相源；Temporal 只保存执行历史、Timer、Signal、取消与恢复状态。
- `DRY_RUN/SANDBOX/LIVE` 不分物理数据库，但继续使用独立登录角色、RLS、mode/lineage 和
  Provider registry 隔离。
- LIVE Research 使用独立 Worker 角色和固定出口；真实发送仍默认关闭，不因云上部署而自动解锁。

## 6. 当前必须先补的工程前置

仓库当前已有 `infra/alicloud` 的 foundation/data OpenTofu state，但仍只有开发用 Compose 和 InvenTree
Compose，没有 Catalog/Growth 生产 Dockerfile。应用部署前必须完成：

1. Catalog API/Worker 与 Growth API/Worker 的生产镜像、非 root 运行、健康检查和固定依赖。
2. 数据库 migration 一次性 Job，不由多个 API/Worker 同时自动迁移。
3. 生产 Compose/Systemd 或等价部署定义，包含 restart policy、资源限制、readiness/liveness 和
   有序停机。
4. 继续扩展 `infra/alicloud` OpenTofu；foundation/data 已使用独立远程 state 和精确 Showra allowlist。
5. ACR 不可变 image digest 发布、SBOM/漏洞扫描、回滚标签和发布证据。
6. KMS 凭据注入和轮换，禁止把生产 `.env` 写入镜像、仓库或命令行。
7. RDS/Tair/OSS 备份恢复演练，包含 Catalog、Growth、Temporal 和 InvenTree 各自的 RPO/RTO 记录。
8. 全部 API 通过 ALB HTTPS 健康检查；内部数据库、Redis、Temporal 端口不发布到公网。

## 7. 实施顺序与门禁

### I0：方案冻结（本文档）

- 审批账号隔离方案、专用域名、地域、Pilot 规格与月度预算上限。
- 已完成：用户选择同账号隔离并授权直接部署，地域冻结为北京。

### I1：生产包装与 IaC

- IaC foundation/data 已完成；生产 Dockerfile、镜像和本地生产等价启动仍未完成。
- IaC plan 必须显示只创建新资源，不 import/修改/删除任何已有资源。

### I2：新建基础底座

- 已创建专用 Resource Group、VPC、四个 vSwitch、两个安全组、私有加密版本化 state Bucket。
- RAM/KMS、ACR、SLS、CloudMonitor 仍未创建。TableStore lock instance 已预留，但账号侧服务未启用，
  lock table 创建失败；当前必须单操作员执行 OpenTofu。

### I3：数据与计算

- 已创建三个独立业务 RDS 及日备份；三个 Tair、Temporal 存储、业务 OSS、ECS、ALB/NAT 尚未创建。
- 所有资源先验证私网、加密、备份、删除保护与最小权限，再部署应用。

### I4：零副作用上云验收

- Catalog/WMS 仅使用新建测试租户与可回收数据。
- Growth 先运行 `DRY_RUN`，然后仅运行零发送的 `LIVE_SHADOW_RESEARCH`。
- 不得迁移或复用其他项目数据库、Bucket、域名、镜像或凭据。

### I5：有限 Pilot

- 仅在 Catalog 真实 ProductSnapshot、真实 WMS 只读库存、真实 Provider receipt 和页面门禁均成立后启动。
- 真实外发继续保持关闭；必须另行获得甲方 Campaign 活动级授权才能进入发送验收。

### I6：正式生产

- Catalog/Growth/WMS 多实例跨可用区。
- Temporal 独立高可用部署与独立 RDS。
- WAF/限流、异地备份、故障演练、完整可观测性、容量和成本告警通过后才放量。

## 8. 本轮结论

已在当前账号的 `cn-beijing` 新建并核验 Showra 专用 foundation 与三套独立 PostgreSQL；所有 apply
均为纯新增，未修改、复用或删除任何既有资源。准确资源 ID、验证结果和成本边界记录在
`docs/infra/SHOWRA_ALIBABA_CLOUD_DEPLOYMENT.md`。

当前只是基础网络与数据底座已部署，不是应用已上线。下一步先补生产 Dockerfile、Catalog OSS 适配、
KMS/RAM 凭据链和镜像发布，再创建最小计算/缓存/入口资源并执行零副作用上云验收。
