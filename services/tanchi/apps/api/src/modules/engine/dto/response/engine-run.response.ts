export type EngineRunSummaryDto = Readonly<{
  sourced: number;
  profiled: number;
  drafted: number;
}>;

export type EngineRunQueuedDto = Readonly<{
  queued: true;
}>;

export type EngineRunPhase =
  | "sourcing"
  | "profiling"
  | "drafting"
  | "complete"
  | "failed";

export type EngineRunState = "idle" | "running" | "complete" | "failed";

export type EngineRunStatusDto = Readonly<{
  state: EngineRunState;
  phase: EngineRunPhase | null;
  counts: Readonly<{
    sourced: number;
    profiled: number;
    drafted: number;
  }>;
  startedAt: string | null;
  finishedAt: string | null;
  lastRunAt: string | null;
  nextRunAt: string;
}>;
