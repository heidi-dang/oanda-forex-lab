import { useCallback, useEffect } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  getGetCurrentSessionQueryKey,
  getGetEngineStatusQueryKey,
  getGetSystemStatusQueryKey,
  getReadinessCheckQueryKey,
  useGetCurrentSession,
  useGetEngineStatus,
  useGetSystemStatus,
  type EngineActionResult,
  type EngineStatus,
} from '@workspace/api-client-react';
import { errorStatus } from '@/lib/engine-format';

const POLL_MS = 15_000;

export function useOwnerSession() {
  const session = useGetCurrentSession({ query: { queryKey: getGetCurrentSessionQueryKey() } });
  const csrfToken = session.data?.csrfToken ?? null;
  const request = { headers: csrfToken ? { 'X-CSRF-Token': csrfToken } : undefined };
  return { session, csrfToken, request };
}

/**
 * Mode and engine state. After a failed refresh the last known values are
 * withheld, so no screen presents a stale reading as current.
 */
export function useWorkspaceStatus() {
  const client = useQueryClient();
  const systemQuery = useGetSystemStatus({
    query: { queryKey: getGetSystemStatusQueryKey(), refetchInterval: POLL_MS, refetchOnWindowFocus: true },
  });
  const engineQuery = useGetEngineStatus({
    query: { queryKey: getGetEngineStatusQueryKey(), refetchInterval: POLL_MS, refetchOnWindowFocus: true },
  });
  const system = systemQuery.isError ? undefined : systemQuery.data;
  const engine = engineQuery.isError ? undefined : engineQuery.data;

  const unauthorized = errorStatus(engineQuery.error) === 401 || errorStatus(systemQuery.error) === 401;
  useEffect(() => {
    if (unauthorized) void client.invalidateQueries({ queryKey: getGetCurrentSessionQueryKey() });
  }, [client, unauthorized]);

  const modeConflict = Boolean(system && engine && system.mode !== engine.mode);
  const mode = modeConflict || !system ? undefined : system.mode;
  const modeLabel = mode === 'practice'
    ? 'OANDA PRACTICE'
    : mode === 'simulation'
      ? 'SIMULATION'
      : systemQuery.isLoading ? 'CHECKING MODE' : 'MODE UNCONFIRMED';

  return { systemQuery, engineQuery, system, engine, mode, modeLabel };
}

export function useRefreshEngine() {
  const client = useQueryClient();
  return useCallback(async (result?: EngineActionResult) => {
    if (result) {
      // A slow response must not overwrite a newer state, such as an emergency stop.
      client.setQueryData<EngineStatus>(getGetEngineStatusQueryKey(), (old) =>
        old && result.generation >= old.generation ? { ...old, ...result } : old,
      );
    }
    await Promise.all([
      client.invalidateQueries({ queryKey: getGetEngineStatusQueryKey() }),
      client.invalidateQueries({ queryKey: getGetSystemStatusQueryKey() }),
      client.invalidateQueries({ queryKey: getReadinessCheckQueryKey() }),
    ]);
  }, [client]);
}
