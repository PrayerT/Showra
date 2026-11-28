# Showra MVP 架构决策

## 系统边界

Showra 是面向仓库现场的产品事实、数字资产、图册和销售落地页系统。MVP 不实现 ERP/WMS 的库存账本、公开 Marketplace、完整 CRM、在线支付、CAD/工业仿真或自主 Agent。外部 WMS/ERP 是库存权威来源，Showra 只缓存带来源时间戳的只读库存快照。

## 客户端边界

| 应用 | 技术 | 责任 |
| --- | --- | --- |
| 移动采集端 | Flutter | 相机、视频、录音、实时字幕、离线队列、断点续传、采集问答 |
| 供应商后台 | React + Vite | 产品与资产审核、页面配置、询价与线索、模型任务、权限管理 |
| 买家展示端 | Next.js | SSR/SEO、产品浏览、客户专属页面、采购清单、询价和 3D 展示 |

三端只访问 Showra API 或 WebSocket，禁止直接调用 DashScope 或对象存储管理接口。素材上传仅使用服务端签发的短期预签名 URL。

## 统一身份与注册回跳

Showra 的统一身份入口由 Personal Agent identity boundary 提供。供应商后台和移动采集端都进入同一注册页，
入口只传递固定枚举 `return_to=admin|capture|mobile`。注册页不得接受任意返回 URL，成功后按服务端约定的
白名单目的地返回原入口，并携带已注册邮箱供登录表单预填。移动采集端通过 `showra://auth/registered` 回到
原应用，Web 端使用固定 HTTPS 地址；缺失或非法的 `return_to` 回到管理端登录页。

当前迁移切片提供 `POST /api/v1/auth/register`，创建企业管理员、企业工作空间和 Personal Agent identity
projection。注册完成只产生 `sender_status=RESERVED`、`authorization_status=PENDING`；它不是已开通邮箱，也
不赋予自动发送权限。真实发信仍必须另行完成域名/DNS、邮箱供应商、企业授权、Campaign 授权、抑制、预算、
频率和发送策略门。

Catalog 登录 API 通过带时间戳、一次性 nonce 和 HMAC 的服务间请求调用
`/api/v1/internal/identity/verify`。校验成功后只在 Catalog 内创建或关联 `ExternalIdentity`、本地用户和
组织成员关系投影，再签发原有 Catalog JWT。服务间接口固定使用 `provider=personal_agent`，历史
`provider=tanchi` 记录由迁移改名，避免继续依赖已归档运行时。

已有 Catalog 本地账号在迁移期保留本地登录回退。一旦账号已关联 Personal Agent identity，身份服务不可用或
校验失败时必须失败关闭，不能再降级到本地密码。生产启用前必须应用 Catalog 身份迁移，并为身份接口配置同一条
至少 32 字节的服务签名密钥。

## 后端模块

后端按领域拆分为 `accounts`、`capture`、`products`、`assets`、`integrations`、`pages`、`inquiries`、`analytics` 和 `ai`。`integrations` 保存外部系统连接、SKU 映射、库存快照与展示策略，但不保存库存流水。Django/DRF 负责同步 API；Channels 代理实时 ASR 与状态推送；Celery 运行幂等任务 DAG；PostgreSQL 存储业务事实和审计数据；Redis 只承担可重建的临时状态。

首个纵向闭环为：

```text
采集照片/音频
  -> 保存原始证据
  -> ASR/OCR/视觉分析
  -> 合并事实并检查冲突
  -> 用户补充/确认
  -> 生成并 QA 白底图和文案
  -> 人工审核
  -> 发布可询价页面
```

外部库存链路独立于 AI 任务：

```text
WMS / ERP SKU 与库存
  -> 连接器或文件导入
  -> SKU 映射校验
  -> 带 source_updated_at 的只读库存快照
  -> 按企业展示策略提供给管理端和买家页
```

旧的 `source_updated_at` 不得覆盖较新快照；Showra 不提供修改库存数量的业务接口。

## AI 边界

`ModelGateway` 接受逻辑任务、采集模式和结构化输入，通过注册表解析实际 Provider、地域、模型快照、超时和降级策略。业务模块不认识模型名称、URL 或 API Key。

所有事实抽取和 QA 输出先过 JSON Schema，再允许进入领域服务。原始响应、解析结果、Prompt 版本、地域、成本和验证结果统一记录到 `ModelRun`。CI 只使用确定性 `MockProvider`。

动态属性使用元数据驱动的稀疏值模型，不执行运行时表结构变更。属性归一、旧商品定向回填和自动分类分别通过 `ATTRIBUTE_RESOLUTION`、`ATTRIBUTE_BACKFILL`、`CATEGORY_CLASSIFICATION` 逻辑任务调用 ModelGateway。分类模板版本变化先立即改变表格结构，再由 Celery 使用已有结构化事实、OCR、ASR 和必要的原图逐步补全旧 SPU/SKU。

## 多租户与审计

所有业务实体具有 `organization_id`。租户上下文由认证结果建立，并在 Repository/QuerySet 层注入，任何客户端参数都不能扩大可见范围。商业字段修改、发布、链接创建、模型重试、数据删除和平台越权访问写入不可变审计日志。

## 状态机原则

状态转换由领域服务执行，API Serializer 和 Celery Task 不能直接任意赋值。每次转换校验允许边、记录时间和操作者，并附带相同 Trace ID。非法边返回明确领域错误。

## 部署分区

- 默认业务和 AI 地域：华北 2（北京）。
- 海外部署通过配置选择新加坡等地域，不与国内 Workspace/API Key 混用。
- Tripo 任务使用独立 `DASHSCOPE_3D_REGION=cn-beijing` 和功能开关；不得继承通用地域。
- 公开页面和既有资产不依赖模型在线可用性。
