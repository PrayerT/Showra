# Showra 阿里云基础设施筹备方案

状态：`PLAN_ONLY / NO_CLOUD_MUTATION`
更新日期：2026-08-13
适用范围：Showra WMS、Catalog、Growth 有限 Pilot 及后续生产化

## 1. 不可触碰边界

当前阿里云账号内在 Showra 专用基础设施落地之前已经存在的所有云资源，均属于其他
项目，必须视为受保护资源。禁止对它们执行修改、复用、换标签、迁移、部署 Showra 工作负载、
绑定/解绑、启停、重启、释放或删除。

Showra 只允许操作同时满足以下条件的新资源：

1. 资源是在本方案审批后专门为 Showra 新建的。
2. 资源已进入 Showra IaC state 和资源清单。
3. 资源带有 `Project=Showra`、`Environment=pilot|staging|production` 和
   `ManagedBy=IaC` 标签。
4. 每次云端变更都必须使用 IaC state 中的精确资源 ID allowlist；禁止按名称前缀、
   地域或“全部资源”做批量变更。

任何云端创建或修改均不在本文档的授权范围内。

## 2. 选型结论

- 首选为 Showra 创建独立的阿里云资源目录成员账号，将费用、RAM、配额和故障域与其他
  项目硬隔离。
- 若短期必须共用云账号，则新建 Showra 专用 Resource Group、VPC、RAM 角色、KMS 凭据、
  域名/子域名和 IaC state，不复用任何已有 VPC、ECS、RDS、Redis/Tair、OSS、CDN、ACR 或 DNS 记录。
- 地域候选为华东 1（杭州），最终下单前再核对 RDS/Tair 多可用区规格、备案及客户地域。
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

以下规格是建议的起步容量，不是购买授权或价格承诺。实际规格需根据 Pilot 的并发、图片量、
ModelRun 和 Worker 耗时在压测后确认。

### 4.1 账号、网络和入口

| 资源 | Pilot 建议 | 边界 |
| --- | --- | --- |
| 成员账号 | `Showra-NonProd` 与 `Showra-Prod` 首选；最低为独立 Resource Group | 不继承其他项目的 RAM 用户和运行凭据 |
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
| Catalog RDS PostgreSQL | 独立实例，高可用系列，2 vCPU / 4 GiB 起，50–100 GiB ESSD | 双可用区、SSL、云盘加密、删除保护、日备份、PITR/日志保留 |
| Growth RDS PostgreSQL | 独立实例，高可用系列，2 vCPU / 4 GiB 起，100 GiB ESSD | 独立迁移、独立备份，保留 LIVE/DRY_RUN/SANDBOX 角色和 RLS 门禁 |
| Temporal PostgreSQL | Pilot 可在单独数据库中使用专用账号；不与 Growth 业务表共库 | 真实商业生产前分离为专用 RDS 实例，含 `temporal`/`visibility` 数据库 |
| InvenTree RDS PostgreSQL | 独立实例，高可用系列，2 vCPU / 4 GiB 起，50 GiB ESSD | WMS 是库存权威源，禁止与 Catalog/Growth 共表或共账号 |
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

仓库当前只有开发用 Compose 和 InvenTree Compose，还没有 Catalog/Growth 生产 Dockerfile 与阿里云 IaC。
因此在购买或创建云资源之前，先完成：

1. Catalog API/Worker 与 Growth API/Worker 的生产镜像、非 root 运行、健康检查和固定依赖。
2. 数据库 migration 一次性 Job，不由多个 API/Worker 同时自动迁移。
3. 生产 Compose/Systemd 或等价部署定义，包含 restart policy、资源限制、readiness/liveness 和
   有序停机。
4. `infra/alicloud` IaC（Terraform/OpenTofu），独立 state backend，只允许操作 Showra allowlist 资源。
5. ACR 不可变 image digest 发布、SBOM/漏洞扫描、回滚标签和发布证据。
6. KMS 凭据注入和轮换，禁止把生产 `.env` 写入镜像、仓库或命令行。
7. RDS/Tair/OSS 备份恢复演练，包含 Catalog、Growth、Temporal 和 InvenTree 各自的 RPO/RTO 记录。
8. 全部 API 通过 ALB HTTPS 健康检查；内部数据库、Redis、Temporal 端口不发布到公网。

## 7. 实施顺序与门禁

### I0：方案冻结（本文档）

- 审批账号隔离方案、专用域名、地域、Pilot 规格与月度预算上限。
- 未审批前云端变更数必须为 `0`。

### I1：生产包装与 IaC

- 完成 Dockerfile、镜像、本地生产等价启动、IaC plan 和安全检查。
- IaC plan 必须显示只创建新资源，不 import/修改/删除任何已有资源。

### I2：新建基础底座

- 专用账号或 Resource Group、VPC/vSwitch、RAM/KMS、ACR、SLS、CloudMonitor。
- 先核对 IaC plan 和预算，再获得单独变更授权。

### I3：数据与计算

- 新建三个业务 RDS、三个 Tair、Temporal 存储、私有 OSS、ECS、ALB/NAT。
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

当前只完成基础设施需求和安全边界筹备，没有创建、修改或复用任何阿里云资源。
下一个可执行交付物是 I1：生产 Dockerfile + 生产等价部署定义 + `infra/alicloud` IaC skeleton。
在进入 I2 前，需由用户明确确认专用账号/资源组、域名、预算上限和精确创建清单。
