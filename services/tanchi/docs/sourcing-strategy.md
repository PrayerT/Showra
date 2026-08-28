# Sourcing 策略（企业发现）

## 问题诊断

企业发现（chasseur）当前有两个短板，根因是「没有一个权威企业主键」：

1. **只找到大买家**：发现靠纯 LLM（DeepSeek）+ 网页搜索，模型训练语料里上市公司/大厂
   出现频率远高于中小厂，所以「列机油泵主机厂」吐出来都是潍柴、宗申、东睦这类头部；
   小厂既想不起来、也编不对域名。
2. **编域名**：LLM 对小厂真实官网拿不准，就编一个看起来像的域名，导致 profiler 大量
   「域名对不上」被跳过，白烧调研调用。
3. **搜索词带偏**：原搜索词混入了「粉末冶金内外转子」（我方卖的产品），会把同行/供应商
   误当买家扫进来（如武强县同发、东睦、宁波恒睦这类粉末冶金企业）。

## 分步计划

### Step 0 —— 免费，改提示词 + 搜索词（已完成）

- `chasseur.prompt.ts`：发现提示词增加「大中小都要、别只报上市公司、只找买方主机厂、
  排除经销商/贸易/同行/供应商、跨地区覆盖、多挖名录、只报能核实到真实官网的」。
- `chasseur.service.ts`：搜索词去掉「产品名 + archetype」，改为
  `ICP名 + 生产厂家 制造商 名录 + 地区`，聚焦「找买方」而非「找同行」。

### Step 1 —— 最高性价比，接「工商核验」API（待做，治本）

- 能力：按企业名/统一社会信用代码查单个企业，返回**真实信用代码 + 注册名 + 经营范围 +
  注册地址 + 经营状态**。
- 收益：把「LLM 猜的域名」换成「工商登记为准」，消灭「编域名→被跳过」的浪费；
  信用代码做去重主键，去重不再错。单点投入、全局受益，成本极低（每企业核验一次）。

### Step 2 —— 待确认，「经营范围 + 地区」枚举 API（暂缓）

- 前提：需先确认云市场是否有「按经营范围 + 地区返回企业列表」的接口（现有「模糊查询」
  多为按企业名匹配，非按经营范围枚举）。
- 即便有，枚举会引入大量经销商/配件/个体户，仍需堆 LLM 过滤，省下的未必抵过筛选成本。

## 云市场候选（已用 aliyun CLI 检索）

- 工商核验（按名查单个企业，官方数据）：cmapi00070451、cmapi00043074（数脉）、
  cmapi00043149（数脉）、cmapi00054844（数链云）、cmapi00074387。
- 模糊/关键词搜索：cmapi00066571（快证签）、cmapi029998（多彩征信）、cmapi00054863（数链云）。
- 小微企业名录：cmapi00035314（艾科瑞特 iCREDIT，直连工商总局/税务总局）。
- ⚠️ 避开「天眼+启信」类（cmapi029030 等，爬天眼查/启信宝，会被反爬拦截）。

## 结论

先上 Step 0（已改）→ 同时做 Step 1（工商核验，治本最值）→ Step 2 等确认接口能力再议。

## Step 1 已选 API（cmapi00071775，已核对文档）

- 商品：企业基本信息查询-工商照面信息（上海凭安征信，央行备案企业征信机构）。
- 请求：`GET https://paentbase.market.alicloudapi.com/utn/ic/Base/V2?keyword=<公司名|注册号|统一社会信用代码>`
  - Header：`Authorization: APPCODE <AppCode>`
- 返回 `data` 关键字段（已核对成功响应示例）：
  - `CreditNo` 统一社会信用代码（去重主键）
  - `CompanyName` 企业名称
  - `BusinessScope` 经营范围（校验 ICP 匹配）
  - `CompanyAddress` 注册地址
  - `CompanyStatus` / `CompanyStatusNew` 经营状态（过滤注销/吊销）
  - `Industry` + `industryAll` 所属行业（L1~L4）
  - `Province`/`City`/`District` 省市区
  - `EstablishDate` 成立日期、`RegCapital`/`RealCapital` 注册资本、`LegalPerson` 法定代表人
  - `HistoryNames` 曾用名、`CancelDate`/`RevokeDate` 注销/吊销
- 计价：试用 20 次/30 天免费；0.05 元/50 次（秒杀，原价 2 元）；2000 次=100 元、5000 次=250 元、
  1 万=500、2 万=1000、5 万=2500、10 万=5000（均为一年期，约 0.05 元/次）。
- 使用指南 PDF：https://netmarket.oss-cn-hangzhou.aliyuncs.com/0b59b41e6be84ee1bcc73aa44c557bb7.1114-企业基本信息查询.pdf

## Step 1 已实现（工商核验接入 chasseur）

- `src/shared/company-registry/`：工商照面客户端（`verifyByName(name)` → creditCode/businessScope/
  registeredAddress/businessStatus/industry…）。
- `migrations/030_company_registry.sql`：`companies` 加 `credit_code`/`business_scope`/
  `registered_address`/`business_status`/`industry`。
- `chasseur.service.ts`：发现企业名后先按名核验——查不到或经营状态含「注销/吊销/撤销/停业/清算/解散」
  的直接跳过；`credit_code` 做去重主键；落库权威字段。未配 `GONGSHANG_APPCODE` 时回退旧逻辑（域名去重）。
- 环境变量：`GONGSHANG_APPCODE`（已写入 ECS runtime/.env，0600，不入库）。
- 验证：客户端实测——潍柴→913700007456765902、泰兴双向齿轮泵厂→91321283561782321X
  （经营范围含「齿轮泵…」，匹配 ICP）、泛亚微透→91320400250842753X（经营范围「橡塑制品/汽车内饰件」，
  证实此前「业务不匹配」跳过正确）、虚构名→NOT FOUND（拒绝）。
- Phase B（已完成）：`PgEngineLead` 携带 `company_credit_code/business_scope/registered_address/
  business_status/industry`；profiler prompt 注入这些权威字段，verdict 的「skip」改为按「经营范围是否匹配 ICP」
  判定（去掉「域名对不上」这条）。已部署并验证：查询返回新字段、prompt 条件注入、老线索字段为空时不注入。
