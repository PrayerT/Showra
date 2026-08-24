import { useCallback, useEffect, useRef, useState } from 'react';
import {
  getActivityAxios,
  getActivityStatusAxios,
  getEngineRunStatusAxios,
} from '@/api/api';
import type {
  ActivityItemDto,
  ActivityStatusDto,
} from '@/api/activity/entities/response.entities';
import type { EngineRunStatusDto } from '@/api/engine';

const RUNNING_POLL_MS = 3000;
const IDLE_POLL_MS = 8000;

export type RunBoard = Readonly<{
  status: EngineRunStatusDto | null;
  activity: ReadonlyArray<ActivityItemDto>;
  today: ActivityStatusDto['today'] | null;
  loaded: boolean;
}>;

const useRetrieveRunStatus = (): RunBoard => {
  const [status, setStatus] = useState<EngineRunStatusDto | null>(null);
  const [activity, setActivity] = useState<ReadonlyArray<ActivityItemDto>>([]);
  const [today, setToday] = useState<ActivityStatusDto['today'] | null>(null);
  const [loaded, setLoaded] = useState(false);
  const running = useRef(false);

  const refetch = useCallback(async () => {
    const [nextStatus, nextActivity, nextToday] = await Promise.all([
      getEngineRunStatusAxios().catch(() => null),
      getActivityAxios(100).catch(() => []),
      getActivityStatusAxios().catch(() => null),
    ]);
    setStatus(nextStatus);
    setActivity(nextActivity);
    setToday(nextToday?.today ?? null);
    setLoaded(true);
    running.current = nextStatus?.state === 'running';
  }, []);

  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;

    const tick = async () => {
      await refetch();
      if (cancelled) return;
      timer = window.setTimeout(
        tick,
        running.current ? RUNNING_POLL_MS : IDLE_POLL_MS,
      );
    };

    void tick();

    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [refetch]);

  return { status, activity, today, loaded };
};

export default useRetrieveRunStatus;
