# Showra 阿里云实际部署台账

更新时间：2026-08-15 01:12 CST（UTC+08:00）
状态：`PILOT_ONLINE / ACCEPTANCE_PASSED / CATALOG_BATCH_AI_VERIFIED / ZERO_EXTERNAL_SEND`
地域：华北 2（北京）`cn-beijing`

## 1. 变更边界

- 使用当前阿里云账号，不创建独立成员账号。
- 只操作本台账与 OpenTofu state 中的 Showra 新资源。
- 部署前已经存在的所有阿里云资源继续视为其他项目资产，未导入、引用、修改、启停或删除。
- 所有新资源位于专用 Resource Group `showra-pilot`，并带
  `Project=Showra`、`Environment=pilot`、`ManagedBy=OpenTofu` 标签。
- 仅在既有根域名 `yisuitec.com` 下新增 6 条 Showra 专属记录；没有修改或删除原有 DNS 记录。
- 已创建 Showra 数据库账号、迁移三域数据并部署应用；Growth 的 SMTP、LIVE send、LIVE page、
  canonical Journey 和 runtime autodispatch 均保持关闭，第三方客户侧写操作为 `0`。

## 2. 已创建基础资源

Foundation OpenTofu 首次执行为 `8 added, 0 changed, 0 destroyed`；state Bucket 扩展执行为
`5 added, 0 changed, 0 destroyed`；TableStore lock instance 单独创建成功。当前 foundation state
共管理 14 个云资源。

| 类型 | 名称/ID | 配置与状态 |
| --- | --- | --- |
| Resource Group | `<REDACTED_RG_ID>` / `showra-pilot` | `OK` |
| VPC | `<REDACTED_VPC_ID>` / `showra-pilot-vpc` | `10.60.0.0/16`，`Available` |
| App vSwitch A | `<REDACTED_VSW_APP_A>` | `10.60.0.0/20`，`cn-beijing-f`，`Available` |
| App vSwitch B | `<REDACTED_VSW_APP_B>` | `10.60.16.0/20`，`cn-beijing-h`，`Available` |
| Data vSwitch A | `<REDACTED_VSW_DATA_A>` | `10.60.32.0/24`，`cn-beijing-f`，`Available` |
| Data vSwitch B | `<REDACTED_VSW_DATA_B>` | `10.60.33.0/24`，`cn-beijing-h`，`Available` |
| App Security Group | `<REDACTED_SG_APP_ID>` | 内网默认 `Drop`，尚无公网入站规则 |
| Data Security Group | `<REDACTED_SG_DATA_ID>` | 内网默认 `Drop`，尚无公网入站规则 |
| OSS state Bucket | `showra-tofu-state-cn-beijing-example` | `private`、ZRS、版本控制、AES256、禁止公共访问 |
| TableStore instance | `showra-lock-example` | 仅预留；lock table 未创建 |

Foundation state 已从本地迁移到私有 OSS：

```text
bucket: showra-tofu-state-cn-beijing-example
prefix: showra/pilot/foundation
key: terraform.tfstate
```

TableStore lock table 创建被账号侧返回 `OTSAuthFailed: The user is disabled`。本轮没有擅自开通服务或
接受新的服务条款；backend 暂无远程锁，启用前必须保证同一时间只有一个 OpenTofu 操作员。

## 3. 已创建独立数据资源

Data OpenTofu 执行为 `6 added, 0 changed, 0 destroyed`。三个实例均为 PostgreSQL 16、按量付费、
只提供私网连接，位于 Showra VPC/Data vSwitch A 和专用数据安全组；SSL、删除保护、最终备份保留与
每日备份已启用。三个业务数据库及其独立登录账号已经创建，Growth 的执行模式另使用 6 个最小权限
角色；角色均非 superuser、不可建库、不可建角色、不可 replication/bypass RLS。

| 业务域 | RDS ID | Pilot 规格 | 存储 | 状态 |
| --- | --- | --- | --- | --- |
| Catalog | `<REDACTED_RDS_ID_2>` | `pg.n2.1c.1m`，Basic | 20 GiB ESSD | `Running` |
| Growth | `<REDACTED_RDS_ID_3>` | `pg.n2e.2c.1m`，Basic | 30 GiB ESSD | `Running` |
| InvenTree/WMS | `<REDACTED_RDS_ID_1>` | `pg.n2.1c.1m`，Basic | 20 GiB ESSD | `Running` |

备份策略均为每天 `18:00Z-19:00Z`（北京时间 02:00–03:00）、保留 7 天；基础版不支持日志备份，
因此当前没有 PITR。三套实例下单前的 API 询价合计约 `0.549 CNY/hour`，按 30 天连续运行估算约
`395.28 CNY`，不含超出免费额度的备份、流量和税费。基础版是单节点有限 Pilot 规格，不满足正式
生产高可用门禁。

Data state 使用同一私有 Bucket 的独立 key：

```text
prefix: showra/pilot/data
key: terraform.tfstate
```

## 4. 已上线应用与入口

Runtime OpenTofu state 新增 1 台 ARM64 ECS、1 个 EIP、2 个私有 OSS Bucket、精确的 80/443 入站规则；
最终 refresh plan 为无变更。ECS `<REDACTED_ECS_ID>` 使用 `ecs.c8y.2xlarge`、80 GiB ESSD，
私网地址 `10.60.4.40`，公网地址 `<REDACTED_EIP>`，启用删除保护且没有 SSH、密码或密钥对入口。
Release 与 Catalog media Bucket 均为 private、禁止公共访问、AES256、版本控制。

当前公网入口均为受信任 HTTPS：

- `https://showra.yisuitec.com/`：Showroom 总入口及 `/wms`、`/catalog`、`/growth` 三产品说明页；
- `https://showra-admin.yisuitec.com/`：Catalog 管理 Web；
- `https://showra-growth.yisuitec.com/`：Growth Web；
- `https://showra-wms.yisuitec.com/`：InvenTree/WMS；
- `https://showra-api.yisuitec.com/` 与 `https://showra-growth-api.yisuitec.com/`：两个独立 API。

单机编排共 15 个容器：Caddy edge、3 个 Web、Catalog API/Celery/Redis、Growth API/Celery/Redis、
Temporal、InvenTree Server/Worker/Proxy/Redis。Catalog、Growth、InvenTree、三个 Redis 与 Temporal
均有容器健康检查；所有容器使用 `restart: always`，宿主机已启用 `podman-restart.service`。

重复验收租户清理后的只读计数为：Catalog `1` 个主演示组织、`55` 个产品、`163` 个媒体文件；Growth
`1` 个组织（主演示组织，2 个技术探针组织已清理）、`111` 条 migration；InvenTree `777` 条 migration、
`2` 个 Part、`1` 个 StockItem。Catalog 当前公开
catalog API 数量仍为 `0`，所以这只证明数据与管理服务上线，不表示已有产品目录被公开发布。

## 5. 当前验证证据

- 2026-08-15 01:11 将 Catalog 模型 Provider 从 `offline` 切换为北京地域 DashScope，并重建
  Catalog API/Worker。使用仓库内真实转子泵产品照片调用公网
  `POST /api/v1/capture/batch-localize`，HTTP `200`，任务
  `41376078-d352-4df6-ab25-cff8395b3104` 为 `SUCCEEDED`，识别出 1 个“齿轮”对象并分入 A 组。
  PostgreSQL 只读复验该任务对应 1 条 `ModelRun`：Provider `dashscope`、模型
  `qwen3-vl-flash`、地域 `cn-beijing`、prompt `batch_object_localization/v2`、
  `schema_valid=true`、1 张图片、延迟 `1123 ms`。这证明实时批量识别已在阿里云真实模型路径运行；
  不证明所有拍摄角度、产品类型和框选精度均已验收。
- 同轮复验 Showroom、Catalog Admin、Growth Web、InvenTree、Catalog health 与 Growth readiness
  六个公网探针均为 `200`；Catalog API/Worker 运行环境均为 `dashscope` 且已注入模型密钥，临时加密
  传输私钥、密文、明文载荷和 compose 日志均已清除。
- 本次迁移本地回归：Batch Capture 与 DashScope Provider 定向后端测试 `30 passed`，Flutter
  `15 passed` 且 `flutter analyze` 无问题，Pilot Compose 展开校验通过，`git diff --check` 通过。
- 2026-08-14 18:16 清理 Growth 两个技术探针组织（`Growth Runtime Smoke`、`page-only-manual-port-probe`）：删除前创建并核验 Growth RDS 手工全量快照 `3119037442`（Success/FullBackup/Snapshot）；确认云上 Temporal 无对应命名空间（`showra-growth-dry-run-v1`、`showra-growth-live-shadow-test` 均未注册，`RUNNING` 为迁移陈旧状态、无运行中工作流）；单事务禁用 USER 触发器 → 按 `organization_id` 删除 97 张表行 → 删组织与 smoke 用户 → `SET CONSTRAINTS ALL IMMEDIATE` → 恢复触发器 → 提交。复验 97 张表遗留行 `0`、禁用触发器 `0`、Growth 剩 `1` 个组织，SINTERA 55 读模型/48 TeamRun/7 Mandate（1 ACTIVE）与基线一致。
- Foundation apply 后与 state 迁移后均执行 refresh/no-change plan，结果为无变更。
- Data apply 后执行 `tofu plan -detailed-exitcode`，退出码为 `0`，结果为无变更。
- 阿里云 API 反向查询只返回 Resource Group 中的 3 个 RDS，均为 `Running`、`Intranet`、
  PostgreSQL 16、正确 VPC/vSwitch 与按量付费。
- 三个 RDS 的 SSL 查询均为 `on`，删除保护均为 `true`，备份周期、时窗和保留天数与 IaC 一致。
- Foundation、Data、Runtime 三个 OpenTofu 目录均通过 `fmt -check`、`validate` 和
  `plan -detailed-exitcode`，三个 plan 均为退出码 `0`、无漂移。
- 真实 ECS 重启后，6 个公网探针在约 15 秒内全部恢复 `200`；15 个容器自动启动，关键健康检查
  全部转为 healthy，逐容器 inspect 的 restart policy 均为 `always`。
- Showroom、Catalog Admin、Growth Web、InvenTree、Catalog health、Growth readiness 均为 `200`；
  6 个 Host 均返回 `Strict-Transport-Security: max-age=3600`。Showroom 引用的 24 个静态资源逐项
  HTTPS 请求失败数为 `0`。
- Release Bucket 的 `2026-08-14-initial` 版本包含 17 个非密钥发布文件及逐文件 SHA-256 manifest；
  曾短暂上传的 runtime secret object 已清除全部版本，当前 `runtime-secrets/` 对象版本数为 `0`。
- Growth 真实第三方邮件、消息、表单和 Provider send 均为 `0`。
- 清理第二套重复租户前已创建并核验两份可用手工全量快照：Catalog RDS backup
  `3118798158`、Growth RDS backup `3118798181`，均为 `Success / IsAvail=1 / MetaStatus=OK`；媒体仍可
  从私有 Release Bucket 的 `releases/2026-08-14-initial/catalog-media.tar.gz` 恢复。
- 已删除 Catalog 重复组织 `f3718e4c-9083-5125-8149-0c8873388d0b` 与对应 Growth 重复组织
  `33c9dd15-b3e8-4c13-a4b1-94785529ecb6`：Growth 删除 `1,480` 行，Catalog 删除 `1,688` 行，另删除
  `104` 个重复租户独占媒体文件（`338,287,517` bytes）。主演示组织 ID、产品、媒体、页面、WMS、
  Growth binding 和业务账本复验均未变化；临时停用的用户触发器已全部恢复，数据库内 disabled user
  trigger 数为 `0`。
- legacy LIVE Shadow retirement 的 PostgreSQL nullable reverse join 锁范围修复已同步到 Growth API、
  Worker 与未来重建使用的本地镜像 `localhost/showra/growth-api:pilot-arm64`；补丁文件 SHA-256 为
  `40fec52914014ff02c671e8813072c63629f0fd4fb057574e011cc0abe106650`，原镜像保留为
  `pilot-arm64-pre-tenant-cleanup-fix`。完整门禁复跑发现随机 UUID component 偶发被 PII gate 当成电话，
  对应修复文件 SHA-256 为
  `d4ccf4fa9dcbf65d6783026f51f7aa765029b28e557d2ff743acc3af13a44695`；UUID 之外的个人数据扫描保持不变。
  两处修复均已同步运行容器和未来重建镜像，部署后 6 个公网入口再次全部返回 `200`。

本轮最终完整本地门禁结果：Growth 后端 `2678 passed / 294 skipped`，Growth Web `32` 个测试通过，并通过
Ruff、迁移漂移、类型检查和 build；Catalog 后端 `281 passed / 4 skipped`，通过 Ruff、格式和迁移漂移；
Showroom Web `17` 个测试通过，三个 Web 均通过类型检查和 build；Flutter `14` 个测试通过。浏览器技能
运行时没有可用浏览器实例，因此没有执行 375/768/1024/1440 的真实浏览器截图与交互验收；HTTP、构建
和自动测试不能替代这项视觉证据。

初始部署过程中，`podman-compose` 的异常诊断输出曾两次把当时的运行环境变量写入账号私有的 Cloud
Assistant 执行结果；当时已废止并轮换整套受影响凭据。2026-08-15 模型迁移首次重建时再次出现同类
输出；按测试期决策不追加整套轮换，已重置并同步本轮必须更新的 DashScope 与 Catalog RDS 凭据，
其余测试运行凭据继续仅存在于账号私有执行结果和 ECS `0600 root:root` 环境文件中。该状态只接受为
有限测试风险，扩大访问范围或进入生产前必须再次轮换 Catalog secret、Redis 密码和跨域签名密钥，
并改用不会展开环境变量的部署方式。

## 6. 未完成与生产门禁

- 当前结论是可运行的有限 Pilot，不是生产 HA：ECS、Redis、Temporal 均为单节点，RDS 为基础版，
  没有跨可用区自动故障切换。
- Catalog media 当前使用 ECS volume；虽然专用 media OSS 已创建，但应用 storage adapter 尚未切换，
  不能把 volume 当成长期对象存储或灾备。
- 当前 RAM 用户无权创建可用的 ECS workload role，账号也没有可用 KMS secret instance；运行凭据临时
  保存在 ECS `/opt/showra/runtime/.env`，权限为 `0600 root:root`。正式生产必须迁移到 KMS + 实例角色。
- Pilot 使用 EIP + Caddy；尚未迁到 ALB、多节点部署、SLS/告警和独立托管 Tair。
- Growth 目前上线的是 API、Web、Celery 短任务和 Temporal Server；长期 Agent Worker、模型和自动
  dispatch 关闭，因此不能宣称真实 Agent-led Pilot 已在云端持续运行。
- 正式生产前必须迁移到双可用区高可用 RDS、启用 KMS 云盘加密和 PITR，并完成实际恢复演练。
- 应用部署后 Growth 仍先做 `DRY_RUN` 与零发送 `LIVE_SHADOW_RESEARCH`；真实外发必须继续等待甲方
  对具体 Campaign 的活动级授权。
