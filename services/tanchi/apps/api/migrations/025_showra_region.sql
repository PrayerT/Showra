-- Showra→tanchi：market 增加「地区范围」自由文本（如 江苏 / 长三角 / 全国 / 海外）。
-- 用于企业发现搜索词；为空时回退到 country。
ALTER TABLE market
  ADD COLUMN IF NOT EXISTS region TEXT NOT NULL DEFAULT '';
