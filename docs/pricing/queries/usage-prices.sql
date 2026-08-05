-- Canonical rows used by the pricing report's AI unit-price chart and table.
SELECT *
FROM (
  VALUES
    ('AI 极速入库超额', '每个 SPU', 0.20, 0.04, 0.8000, '含主体识别、中文结构化、分类与属性解析、最多 60 秒语音'),
    ('标准白底图', '每张成功图', 1.20, 0.20, 0.8333, '仅成功结果扣费'),
    ('标准场景图', '每张成功图', 1.50, 0.20, 0.8667, '按商品特性生成专业场景'),
    ('标准双图包', '白底图 + 场景图', 2.00, 0.40, 0.8000, '相比分开购买优惠'),
    ('高质量双图包', '高质量白底图 + 场景图', 5.00, 1.00, 0.8000, '用于重点商品和营销页')
) AS usage_prices(
  operation,
  billing_unit,
  unit_price_cny,
  direct_cost_cny,
  direct_cost_margin_rate,
  notes
);
