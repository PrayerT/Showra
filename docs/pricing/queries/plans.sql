-- Canonical rows used by the pricing report's public-plan table.
SELECT *
FROM (
  VALUES
    ('免费版', '¥0', '500', '5 GB', '2', '50 次（一次性）', '10 组（一次性）', '体验完整采集链路'),
    ('起步版', '¥299/月', '5,000', '100 GB', '10', '1,000 次/月', '30 组/月', '小型工厂、贸易团队'),
    ('团队版', '¥999/月', '50,000', '500 GB', '50', '5,000 次/月', '100 组/月', '多采集员、多销售协作'),
    ('商业版', '¥2,999/月', '200,000', '2 TB', '不限', '10,000 次/月', '300 组/月', '多品牌、API 与权限治理'),
    ('企业版', '¥8,000/月起', '1,000,000+', '按需', '不限', '按需预购', '按需预购', 'SSO、SLA、私有化与大规模迁移')
) AS plans(
  plan,
  price_display,
  active_spu,
  storage,
  members,
  ai_intakes,
  standard_image_packs,
  best_for
);
