# Catalog 推广档案与 Growth 出站事实边界

## 目的

Catalog 产品处于 `ACTIVE` 只表示可以进入产品图册，不表示它已经可以用于主动获客。
Growth 能读取的对外产品材料必须先经过独立的 `ProductPromotionProfile` 流程：

```text
Catalog 产品事实与 Evidence
  → AI_DRAFT（AI 只提出假设和确认问题）
  → PENDING_CONFIRMATION
  → CONFIRMED（企业明确确认事实、边界和每条 Claim）
  → PUBLISHED（形成新的不可变 ProductSnapshot）
  → SUPERSEDED / WITHDRAWN / STALE
```

AI 不能确认、发布或撤回推广档案。`OWNER`、`ADMIN` 可以确认和发布；`EDITOR`
只能创建、生成和提交草稿。价格、交期承诺、未经批准的认证表述以及没有 Evidence 的 Claim
会失败关闭。

## 冻结与追溯

- 草稿生成前先冻结一个 Catalog `ProductSnapshot`。
- `source_truth_hash` 只覆盖产品核心事实、商业事实、Evidence 和公开资产，不包含推广档案输出或
  快照序号，因此发布不会让自己的来源哈希失效。
- ModelRun 保存模型实际读取的 snapshot ID、snapshot hash、truth hash，以及每条 Evidence 的
  content hash。模型返回后任一事实或 Evidence 发生变化，草稿拒绝落库。
- 发布时再次验证当前事实、Evidence、Claim 文本哈希、产能有效期、认证范围、公开图片和商业边界。
- 发布产生新的不可变 ProductSnapshot；撤回产生一个不含批准 Claim 的 fail-closed 快照。
- PostgreSQL 触发器禁止修改或删除历史 Snapshot，限制 Profile/Claim 状态转换，并冻结确认、发布、
  撤回和拒绝的审计字段。

## API

### 企业声明事实入口

`ACTIVE` 或 `PAUSED` 产品可以先由企业 `OWNER` / `ADMIN` 通过下面的幂等接口补齐推广所需的
真实经营边界：

```text
POST /api/v1/products/{product_id}/enterprise-declarations
Idempotency-Key: <required>
```

请求是严格结构化对象，未声明字段会被拒绝；客户端不能提交 actor、Evidence ID、ModelRun 或时间戳：

```json
{
  "allowed_regions": ["CN-JS", "DE"],
  "moq": 1000,
  "lead_time_days": 30,
  "application_scope": ["电动工具传动件的前期工程评估"],
  "engineering_boundary": ["材料、尺寸与公差需依据客户图纸进行技术确认"],
  "available_capacity": {
    "quantity": 5000,
    "unit": "PCS",
    "period": "MONTH",
    "as_of": "2026-08-07T08:00:00Z",
    "valid_until": "2026-09-06T08:00:00Z"
  },
  "certification_claim_policy": "NO_CLAIM",
  "cta_capabilities": ["DRAWING_UPLOAD", "TECHNICAL_CONFIRMATION"],
  "price_claim_allowed": false,
  "delivery_commitment_allowed": false
}
```

服务端以数据库时间创建 canonical JSON `USER_DECLARATION` Evidence，并把 `allowed_regions`、
`moq`、`lead_time_days` 写为 Evidence 绑定的已确认商业事实；`lead_time_days` 只表示经营规划边界，
不构成订单交期承诺。产能有效期不得超过 90 天，认证策略必须为 `NO_CLAIM`，CTA 必须来自安全
白名单。价格、认证、最终技术适配和订单交付承诺都会失败关闭。

Evidence、商业事实、AuditLog 与新 ProductSnapshot 在同一事务提交。响应返回 Evidence ID、冻结
Evidence content hash、Snapshot ID/版本/content hash。此入口不会生成、确认或发布
`ProductPromotionProfile`；后续 AI 草稿只能引用该不可变快照中的 Evidence。

### 推广档案流程

单产品流程：

```text
POST /api/products/{product_id}/promotion-profiles/generate
POST /api/products/{product_id}/promotion-profiles/{profile_id}/submit
POST /api/products/{product_id}/promotion-profiles/{profile_id}/confirm
POST /api/products/{product_id}/promotion-profiles/{profile_id}/publish
POST /api/products/{product_id}/promotion-profiles/{profile_id}/withdraw
```

组合级流程：

```text
POST /api/products/promotion-profiles/generate-batch
POST /api/products/promotion-profiles/confirm-batch
POST /api/products/promotion-profiles/publish-batch
```

批量操作最多 50 个产品。批量确认要求每个产品提交完整 `confirmed_document`，并对每条 Claim
显式 `APPROVE` 或 `REJECT`；它可以在同一事务内把 `AI_DRAFT` 提交并确认，但绝不自动发布。
批量发布是独立操作，只接受 `CONFIRMED`，并要求：

```json
{
  "acknowledge_external_use": true
}
```

任一产品失败时整批回滚。所有写接口要求 `Idempotency-Key`；重复重试不会重复生成版本或快照。

## 当前粉末冶金测试企业边界

截至 2026-08-07，该测试组织共有 54 个 `ACTIVE` 产品（50 个 `PM-BATCH-*` 批量产品和 4 个
前置黄金案例），但 Catalog 发布与推广发布继续严格分离：

- `PM-GEROTOR-001` 已通过企业声明、草稿、提交、确认和发布的正式 API 链路，形成 Catalog
  ProductSnapshot v3 / sequence 3；它具有 1 条 Evidence 绑定的批准 Claim、`CN-JS` 商业边界、
  有效期内的月度可用产能、`NO_CLAIM` 认证策略，以及图纸上传/技术确认 CTA。
- 其余 53 个产品只有图册和公开图片，尚未生成或确认推广档案，因此仍向 Growth 输出：

```text
approved_claims = []
applications = []
technical_constraints = []
capacity_snapshot.status = UNKNOWN
cta_capabilities = []
```

这表示“图册可发布”，不表示“允许主动推广”。`PM-GEROTOR-001` 的 Catalog 服务令牌接口已经
完成内容哈希校验，Growth `STRICT_V2` 纯函数预检的 11 个 Gate 全部为 `PASS`；但在 Growth
生产物化服务把该结果持久化为不可变 `ProductPromotionAssessment` 之前，不得把纯函数结果表述为
正式 Growth 准入。LIVE 买家研究与任何发送仍受各自独立门禁控制，Catalog 的 `PUBLISHED` 绝不
等于发送授权。
