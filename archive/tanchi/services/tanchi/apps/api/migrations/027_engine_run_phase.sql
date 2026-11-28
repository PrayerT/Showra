ALTER TABLE engine_run
  ADD COLUMN IF NOT EXISTS phase TEXT NOT NULL DEFAULT 'sourcing';

ALTER TABLE engine_run DROP CONSTRAINT IF EXISTS engine_run_phase_check;

ALTER TABLE engine_run
  ADD CONSTRAINT engine_run_phase_check
  CHECK (phase IN ('sourcing', 'profiling', 'drafting', 'complete', 'failed'));

UPDATE engine_run SET phase = 'complete' WHERE status = 'complete';
UPDATE engine_run SET phase = 'failed' WHERE status = 'failed';
