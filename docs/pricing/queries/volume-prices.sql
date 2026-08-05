-- Canonical rows used by the pricing report's standard two-image volume table.
SELECT *
FROM (
  VALUES
    ('1–9,999', 2.00, '公开价'),
    ('10,000–99,999', 1.60, '预付月包'),
    ('100,000–999,999', 1.30, '年度容量合同'),
    ('1,000,000+', 1.00, '建议最低成交价，需容量合同')
) AS volume_prices(monthly_standard_image_packs, unit_price_cny, notes);
