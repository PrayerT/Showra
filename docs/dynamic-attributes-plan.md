# Showra 动态属性、自动分类与旧商品适配计划

## 1. 目标

Showra 需要支持从零开始构建商品属性体系：分类初始可以没有任何动态属性列；随着新商品和新 SKU 录入，系统能够识别、归一并增加新的属性列；当分类属性模板发生变化时，旧 SPU 和 SKU 能够自动重新适配。

整个过程必须满足：

- Product 表示 SPU，ProductVariant 表示 SKU。
- 属性分为 SPU 公共属性和 SKU 规格属性。
- 固定业务字段（商品、SKU、分类、状态、价格等）不属于动态属性。
- 新属性不阻塞极速入库，也不向采集用户追问。
- 缺失信息允许后续通过已有证据异步补全。
- LLM 只返回结构化判断，不直接修改数据库结构。
- 只有正式绑定到分类模板的属性才触发旧商品适配。
- 商品特有信息不会自动扩散为整个分类的属性列。
- 跨分类总表默认不展开全部分类属性，避免列数量失控。

## 2. 核心概念

### 2.1 SPU 公共属性

同一 SPU 下通常保持一致的属性，例如品牌、材质、连接方式和额定功率。

### 2.2 SKU 规格属性

用于区分同一 SPU 下不同 SKU 的属性，例如颜色、尺寸、容量和包装数量。

### 2.3 分类属性模板

分类模板决定该分类适用哪些属性列。属性列属于模板，具体值属于 SPU 或 SKU，因此数据库不需要为每个新增属性执行真实的 `ALTER TABLE`。

### 2.4 动态列

“初始 0 列”指初始没有动态属性列，固定列始终存在。新属性绑定分类模板后，表格立即出现该列；旧商品没有值时显示处理状态或待补全。

## 3. 领域规则

### 3.1 属性扩散规则

新识别出的属性先经过归一和适用范围判断，结果只能是：

- `MATCH_EXISTING`：匹配已有属性。
- `CREATE_CATEGORY_ATTRIBUTE`：创建 SPU 分类属性。
- `CREATE_VARIANT_ATTRIBUTE`：创建 SKU 规格属性。
- `PRODUCT_LOCAL_ONLY`：仅保存在当前商品。
- `IGNORE`：忽略噪声或无业务意义的信息。

只有激活的分类属性会升级分类模板版本并触发旧商品回填。候选属性、商品局部属性和被忽略信息不会触发全量处理。

### 3.2 分类继承规则

- 父分类新增属性会影响相关子分类。
- 子分类新增属性不会影响父分类或兄弟分类。
- 分类修正后重新套用目标分类模板，但保留原有属性值和证据。
- 属性停用或合并不物理删除历史事实。

### 3.3 属性值状态

属性缺失不能只用 `null` 表示，需要区分：

- `PROCESSING`：正在重新识别。
- `PRESENT`：已有可靠值。
- `MISSING`：现有证据中找不到。
- `NOT_APPLICABLE`：该商品不适用。
- `FAILED`：处理失败，等待重试。

## 4. 数据模型计划

主要演进位置为 `services/api/domains/products/models.py`。

### 4.1 Category

```text
id
organization
parent_id
key
display_name
schema_version
status
```

用于建立分类树、模板版本和父子继承。目前裸 `category_id` 需要逐步迁移为真实外键。

### 4.2 AttributeDefinition

```text
id
organization
key
display_name
scope: PRODUCT | VARIANT
data_type
canonical_unit
aliases
enum_options
status
```

支持文本、数值、带单位数值、单选、多选、布尔和日期等类型。别名用于把“颜色”“产品颜色”“Colour”和“Color”归一为同一个属性。

### 4.3 CategoryAttribute

```text
category_id
attribute_definition_id
required
filterable
display_order
origin: SYSTEM | MODEL | USER
confidence
status: CANDIDATE | ACTIVE | DEPRECATED
```

描述分类与属性定义之间的关系。

### 4.4 ProductAttributeValue

在现有 ProductAttribute 基础上分阶段演进：

- 增加 `attribute_definition_id`。
- 增加 `value_status`。
- 暂时保留 `key` 和 `display_name` 兼容旧接口。
- 后续不再依靠自由字符串确定属性身份。

### 4.5 VariantAttributeValue

用于替代 ProductVariant 的自由 `option_values` JSON：

```text
variant_id
attribute_definition_id
value
unit
value_status
source_type
confidence
evidence_ids
```

### 4.6 ProductSchemaState

```text
product_id
category_id
applied_schema_version
target_schema_version
status
last_enriched_at
```

用于定位尚未适配当前分类模板的旧 SPU。

### 4.7 TableViewColumn

保存用户的表格列配置：

- 是否显示。
- 展示顺序。
- 列宽。
- 是否冻结。
- 用户主动隐藏状态。

系统新增动态列时不能覆盖用户已经调整的表格布局。

## 5. LLM 调用设计

沿用现有 ModelGateway 和 ModelRun，通过逻辑任务路由模型，不在业务代码中绑定具体 Provider 或模型名称。

### 5.1 首次商品事实提取

继续使用 `PRODUCT_FACT_EXTRACTION`（实现时与现有逻辑任务命名统一），一次多模态调用提取：

- 商品身份。
- 候选分类。
- 候选属性。
- 推荐作用域（PRODUCT 或 VARIANT）。
- 证据引用。

这一步只产生候选事实，不直接创建表格列。

### 5.2 属性归一

新增逻辑任务 `ATTRIBUTE_RESOLUTION`。

调用 LLM 前依次执行：

1. key 精确匹配。
2. 别名匹配。
3. 数据类型和单位匹配。
4. 相似属性召回。
5. 仍有歧义时才调用文本 LLM。

LLM 必须通过严格 JSON Schema 返回有限枚举判断，不能自行生成数据库 ID。

示例输出：

```json
{
  "decision": "MATCH_EXISTING",
  "attribute_definition_id": "attr_dpi",
  "canonical_value": 30000,
  "canonical_unit": "DPI",
  "confidence": 0.99
}
```

### 5.3 旧商品属性回填

新增逻辑任务 `ATTRIBUTE_BACKFILL`。

一个旧 SPU 的多个缺失属性合并成一次调用，处理顺序为：

1. 使用已有结构化属性做确定性转换。
2. 检查已有 OCR 和语音转写。
3. 使用文本模型定向提取多个目标属性。
4. 文本证据不足时才加载原图调用多模态模型。
5. 保存值、单位、置信度和 Evidence ID。
6. 没有证据时返回 `MISSING`，禁止通过常识猜测。

示例输出：

```json
{
  "results": [
    {
      "attribute_definition_id": "attr_sensor_type",
      "status": "FOUND",
      "value": "光学",
      "unit": null,
      "confidence": 0.97,
      "evidence_refs": ["evidence_1"]
    },
    {
      "attribute_definition_id": "attr_polling_rate",
      "status": "MISSING",
      "value": null,
      "unit": "Hz",
      "confidence": 0,
      "evidence_refs": []
    }
  ]
}
```

### 5.4 自动分类

新增逻辑任务 `CATEGORY_CLASSIFICATION`。

- 先通过规则、关键词或向量检索召回少量候选分类。
- LLM 只能从候选分类 ID 中选择，不能创造分类。
- 属性抽取后可以重新计算分类。
- 只有无分类、低置信度、属性冲突或模板发生重要变化时才重跑。
- 低置信度商品进入“待归类”，但不阻塞极速入库。

## 6. 分类模板升级与异步回填

当属性正式绑定分类时：

```text
激活 CategoryAttribute
    ↓
category.schema_version + 1
    ↓
计算受影响分类和子分类
    ↓
查找旧版本 SPU
    ↓
批量创建回填任务
    ↓
使用已有证据定向补全
    ↓
更新 ProductSchemaState
```

使用现有 Celery 和 GenerationJob 承载异步任务。推荐幂等键：

```text
category_id + schema_version + product_id
```

任务需要支持：

- 限流和批次扫描。
- 失败重试和断点续跑。
- 同一版本幂等去重。
- 新版本覆盖未完成的旧版本任务。
- 单个 SPU 失败不影响整个分类。
- 进度、成功率和失败原因统计。

## 7. API 计划

建议新增：

```text
GET  /categories
POST /categories
GET  /categories/{id}/attributes
POST /categories/{id}/attributes
PATCH /categories/{id}/attributes/{attribute_id}

GET  /attribute-definitions
POST /attribute-definitions

GET  /products/table-schema?category_id=...
GET  /products?category_id=...
GET  /products/{id}/schema-state

GET  /jobs/{id}
```

`table-schema` 返回固定列、动态列、属性类型、单位、作用域、顺序和当前模板版本。新增分类属性接口需要返回受影响商品数量和后台任务 ID。

## 8. 管理端计划

主要涉及：

- `apps/admin_web/src/api.tsx`
- `apps/admin_web/src/pages.tsx`

### 8.1 商品列表

- 固定列始终存在。
- 选择分类后加载对应动态属性模板。
- 动态列按 display_order 渲染。
- 新属性激活后自动出现。
- 旧 SPU 单元格显示处理中、待补全或不适用状态。
- 回填完成后局部刷新。
- 支持列隐藏、排序、冻结和宽度设置。
- SKU 属性只在 SKU 视图中展开。
- 跨分类总表默认只显示固定列和用户主动选择的公共属性。

### 8.2 产品详情

增加以下信息：

- 当前分类及分类置信度。
- 当前模板版本和目标版本。
- SPU 属性区域。
- SKU 规格轴区域。
- 待补全属性。
- 属性来源及证据。
- 后台适配进度。

## 9. 现有数据迁移

采用兼容迁移：

1. 创建新模型和表。
2. 根据现有 ProductAttribute.key 生成属性定义。
3. 按组织、分类、规范化 key 和作用域合并同义属性。
4. 将现有 ProductAttribute 关联到属性定义。
5. 将 ProductVariant.option_values 转为 VariantAttributeValue。
6. 一段时间内双写新旧结构。
7. API 优先读取新结构，保留旧接口兼容。
8. 核实无遗漏后停止旧 JSON 写入。
9. 最后再考虑移除旧字段。

没有分类的历史商品保留为“待归类”，迁移阶段不得为完成迁移而猜测分类。

## 10. 实施顺序

1. 冻结动态属性、SPU/SKU、分类模板和扩散规则。
2. 建立分类树、属性定义、分类模板和结构化属性值模型。
3. 实现模板版本、影响范围计算和 ProductSchemaState。
4. 实现幂等异步回填框架。
5. 接入属性归一、定向回填和自动分类 LLM 任务。
6. 扩展动态表格结构和任务状态 API。
7. 重构管理端动态表格和产品详情。
8. 迁移现有 ProductAttribute 和 ProductVariant.option_values。
9. 完成测试、成本验证和灰度发布。

严格按照“数据模型 → 模板版本 → LLM → 回填任务 → API → 前端 → 数据迁移”的顺序实施，避免先改前端后因领域模型变化返工。

## 11. 测试与验收

必须覆盖：

- 鼠标新增属性只影响鼠标及相关子分类。
- 父分类新增属性会适配子分类。
- 商品特有属性不会扩散。
- 颜色、产品颜色、Colour 和 Color 不会形成多列。
- SKU 新增颜色规格轴后，旧 SKU 分别补全。
- 找不到证据时不会生成幻觉值。
- 模板升级期间继续新增属性时能进入下一版本。
- Celery 重试不会产生重复值。
- 修改商品分类后保留已有事实和证据。
- 不同组织的属性定义严格隔离。
- LLM 返回不存在的分类或属性 ID 时会被拒绝。
- 旧 API 和移动采集端在迁移阶段不受影响。

最终验收流程：

```text
创建“鼠标”分类，初始动态属性 0 列
    ↓
录入第一个鼠标
    ↓
自动生成品牌、连接方式和 DPI
    ↓
录入第二个鼠标，识别出“回报率”
    ↓
属性归一后正式加入鼠标模板
    ↓
鼠标模板版本升级
    ↓
旧鼠标立即出现“回报率”列
    ↓
后台从旧照片、OCR 和语音中补全
    ↓
能找到证据的写入值，找不到的保留待补全
    ↓
整个过程不阻塞继续录入商品
```

## 12. 灰度与观测指标

灰度顺序：

1. 开发环境迁移现有数据。
2. 选择单个分类启用动态属性。
3. 验证属性去重、模板升级和旧商品回填。
4. 开启自动分类。
5. 扩展到全部分类。
6. 最后关闭旧属性读取逻辑。

重点观测：

- 新属性重复率。
- 自动匹配已有属性的成功率。
- 旧 SPU 回填成功率。
- MISSING 和 NOT_APPLICABLE 比例。
- 自动分类准确率及分类变更率。
- 单个 SPU 平均 LLM 调用次数和成本。
- 多模态回退比例。
- Celery 队列积压和任务失败率。
