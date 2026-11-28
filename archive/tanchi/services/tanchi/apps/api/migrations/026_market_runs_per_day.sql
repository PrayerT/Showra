-- Showra→tanchi：market 增加「每天运行次数」调度频率。
-- 1 次 = 每天 09:00；最多 4 次（见 engine.constants.ts 的 RUN_TIMES_BY_FREQUENCY）。
ALTER TABLE market
  ADD COLUMN IF NOT EXISTS runs_per_day INT NOT NULL DEFAULT 1;

ALTER TABLE market
  ADD CONSTRAINT market_runs_per_day_range
  CHECK (runs_per_day >= 1 AND runs_per_day <= 4);
