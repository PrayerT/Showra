-- Showra→tanchi：为每条外联草稿挂一份定制化产品图册的落地页链接（/s/<token>）。
ALTER TABLE messages
  ADD COLUMN IF NOT EXISTS catalog_ref TEXT;
