-- Public-documentation coding as of 2026-07-31.
-- 1 means the stage is explicitly covered by reviewed official materials.
SELECT *
FROM (
  VALUES
    ('Showra', 'AI 原生供应商商品资产平台', 1, 1, 1, 1, 4, '基准', 'MVP 目标链路'),
    ('Mobile Inventory', '移动库存与 AI 建档', 1, 1, 0, 0, 2, '高：上游采集', '覆盖采集到库存条目'),
    ('Plytix', '中端 PIM / DAM', 0, 1, 1, 1, 3, '高：核心数据系统', '导入和后台编辑为主'),
    ('Pimberly', '企业 PIM / DAM', 0, 1, 0, 1, 2, '中：大型客户', '图片进入 PIM 后再处理'),
    ('Shopify Magic', '电商平台内置 AI', 0, 1, 1, 1, 3, '高：平台捆绑', '需要先有 Shopify 商品'),
    ('Photoroom', 'AI 商品视觉', 0, 0, 1, 0, 1, '中：视觉商品化', '仅视觉处理'),
    ('Claid.ai', 'AI 商品视觉 API', 0, 0, 1, 0, 1, '中：高质量视觉', '仅视觉工作流'),
    ('ShowCato', '小企业数字目录与报价', 0, 1, 0, 1, 2, '高：下游目录和询价', '产品需手动或模板录入'),
    ('Pepperi', '企业 B2B 商务与销售执行', 0, 1, 0, 1, 2, '中：商业版后续', '连接既有后台和目录'),
    ('Alibaba / 淘天商家 AI', '大型交易平台内置 AI', 0, 1, 1, 1, 3, '最高：分发与免费 AI', '围绕平台商品和交易体系')
) AS competitor_coverage(
  name,
  category,
  raw_capture_automation,
  structured_product_system,
  ai_visual_production,
  buyer_activation,
  coverage_score,
  threat_priority,
  continuity_note
);
