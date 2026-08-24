import { type AxiosInstance } from 'axios';
import { throwApiError } from '@/api/shared/extract-error';

export type EngineRunPhase =
  | 'sourcing'
  | 'profiling'
  | 'drafting'
  | 'complete'
  | 'failed';

export type EngineRunState = 'idle' | 'running' | 'complete' | 'failed';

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

const getEngineRunStatus =
  (axios: AxiosInstance) => async (): Promise<EngineRunStatusDto> => {
    try {
      const response = await axios.get<EngineRunStatusDto>('/engine/run');
      return response.data;
    } catch (error: unknown) {
      return throwApiError(error, 'fetchFailed');
    }
  };

export { getEngineRunStatus };
