-- Showra → tanchi demo: 把 Showra 产品图册的结构化字段存进 organization_profile，
-- 供 EngineOffer 注入三个 agent 的 prompt。
ALTER TABLE organization_profile
  ADD COLUMN IF NOT EXISTS product_data JSONB;
