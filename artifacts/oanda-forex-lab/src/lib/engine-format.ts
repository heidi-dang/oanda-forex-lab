import type { EngineStatus } from '@workspace/api-client-react';
import type { Tone } from '@/components/workspace-ui';

export function formatTimestamp(value: string) {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' }).format(parsed);
}

/** Turns a server code such as "owner_paused" into "Owner paused". */
export function humanizeCode(code: string) {
  const text = code.replace(/[_-]+/g, ' ').trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function engineTone(state: EngineStatus['state']): Tone {
  if (state === 'fault') return 'fault';
  return state === 'armed' ? 'practice' : 'neutral';
}

export function errorStatus(error: unknown): number | null {
  if (typeof error === 'object' && error !== null && 'status' in error && typeof error.status === 'number') {
    return error.status;
  }
  return null;
}

export type EngineAction = 'reconcile' | 'pause' | 'arm' | 'stop' | 'reset';

export function describeActionError(action: EngineAction, error: unknown): { title: string; detail: string } {
  const status = errorStatus(error);
  const message = error instanceof Error ? error.message : '';

  if (status === null) {
    return {
      title: 'No confirmed response',
      detail: 'The outcome is unknown. Check the engine state above before you try again. Nothing is retried automatically.',
    };
  }
  if (status === 401) {
    return { title: 'Session ended', detail: 'The server no longer accepts this session. Sign in again to continue.' };
  }
  if (status === 403) {
    if (action === 'arm' && /recent authentication/i.test(message)) {
      return {
        title: 'Recent sign-in required',
        detail: 'Arming needs a session less than five minutes old. Sign out, sign in again, then return here. The engine was not armed.',
      };
    }
    return {
      title: 'Request refused',
      detail: action === 'arm'
        ? 'The server could not verify this request. Sessions older than five minutes cannot arm. Sign out and sign in again. The engine was not armed.'
        : 'The server could not verify this request. Reload the page or sign in again.',
    };
  }
  if (status === 409 && action === 'arm') {
    return {
      title: 'Not ready to arm',
      detail: 'The server refused to arm. The reconciliation may be too old, an order may be unresolved, or server configuration may be incomplete.',
    };
  }
  if (status === 503 && action === 'reconcile') {
    return { title: 'Reconciliation unavailable', detail: 'The server could not complete a comparison with the Practice account. No clean result was recorded.' };
  }
  return {
    title: 'Action not confirmed',
    detail: `The server returned an error (${status}). Check the engine state above before you try again.`,
  };
}
