# Showra 阿里云实际部署台账

更新时间：2026-08-14 00:00 CST（UTC+08:00）
状态：`FOUNDATION_AND_DATA_CREATED / APPLICATION_NOT_DEPLOYED`
地域：华北 2（北京）`cn-beijing`

## 1. 变更边界

- 使用当前阿里云账号，不创建独立成员账号。
- 只操作本台账与 OpenTofu state 中的 Showra 新资源。
- 部署前已经存在的所有阿里云资源继续视为其他项目资产，未导入、引用、修改、启停或删除。
- 所有新资源位于专用 Resource Group `showra-pilot`，并带
  `Project=Showra`、`Environment=pilot`、`ManagedBy=OpenTofu` 标签。
- 本轮没有创建数据库账号、写入业务数据、部署应用、修改域名或产生第三方客户侧写操作。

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
每日备份已启用。未创建业务数据库、登录账号或密码。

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

## 4. 当前验证证据

- Foundation apply 后与 state 迁移后均执行 refresh/no-change plan，结果为无变更。
- Data apply 后执行 `tofu plan -detailed-exitcode`，退出码为 `0`，结果为无变更。
- 阿里云 API 反向查询只返回 Resource Group 中的 3 个 RDS，均为 `Running`、`Intranet`、
  PostgreSQL 16、正确 VPC/vSwitch 与按量付费。
- 三个 RDS 的 SSL 查询均为 `on`，删除保护均为 `true`，备份周期、时窗和保留天数与 IaC 一致。
- Growth 真实第三方邮件、消息、表单和 Provider send 均为 `0`。

## 5. 未完成与生产门禁

- Catalog/Growth 生产 Dockerfile、镜像、ACR 与部署定义尚未完成。
- Catalog 当前 OSS storage backend 尚无可运行适配，不能把本地 capture 文件模式直接冒充生产。
- KMS/RAM workload role、数据库账号和凭据注入尚未创建；RDS 云盘加密尚未启用。
- Tair、Temporal 存储与计算、业务 OSS、ECS、ALB/NAT/EIP、DNS/证书、SLS/告警尚未创建。
- 正式生产前必须迁移到双可用区高可用 RDS、启用 KMS 云盘加密和 PITR，并完成实际恢复演练。
- 应用部署后 Growth 仍先做 `DRY_RUN` 与零发送 `LIVE_SHADOW_RESEARCH`；真实外发必须继续等待甲方
  对具体 Campaign 的活动级授权。
