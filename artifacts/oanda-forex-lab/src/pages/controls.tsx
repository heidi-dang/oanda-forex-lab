import { type ReactNode, useState } from 'react';
import { useForm } from 'react-hook-form';
import {
  ArmInputValue,
  getReadinessCheckQueryKey,
  useArmPractice,
  useEmergencyStopPractice,
  usePausePractice,
  useReadinessCheck,
  useReconcilePractice,
  type EngineActionResult,
  type ReconciliationResult,
} from '@workspace/api-client-react';
import { OctagonX, Pause, RefreshCw, X } from 'lucide-react';
import { ArmPanel, type ArmCondition, type ArmFormValues } from '@/components/arm-panel';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/components/ui/alert-dialog';
import { WorkspaceShell } from '@/components/workspace-shell';
import { FactList, LoadingBlock, PageHeading, QueryNotice, StatusPill } from '@/components/workspace-ui';
import { useOwnerSession, useRefreshEngine, useWorkspaceStatus } from '@/hooks/use-workspace';
import { describeActionError, engineTone, errorStatus, formatTimestamp, humanizeCode, type EngineAction } from '@/lib/engine-format';

interface Feedback {
  tone: 'ok' | 'warn' | 'error';
  title: string;
  detail: string;
  items?: string[];
}

function FeedbackNote({ action, feedback }: { action: EngineAction; feedback?: Feedback }) {
  return (
    <div role={feedback?.tone === 'error' ? 'alert' : 'status'} className="feedback-slot">
      {feedback && (
        <div className={`feedback feedback-${feedback.tone}`} data-testid={`status-result-${action}`}>
          <strong>{feedback.title}</strong>
          <p>{feedback.detail}</p>
          {feedback.items && feedback.items.length > 0 && <ul>{feedback.items.map((item) => <li key={item}>{humanizeCode(item)}</li>)}</ul>}
        </div>
      )}
    </div>
  );
}

function ActionRow({ title, description, children }: { title: string; description: string; children: ReactNode }) {
  return <section className="action-row"><div className="action-copy"><h2>{title}</h2><p>{description}</p></div><div className="action-body">{children}</div></section>;
}

function reconcileFeedback(result: ReconciliationResult): Feedback {
  const at = formatTimestamp(result.createdAt);
  if (result.status === 'clean') return { tone: 'ok', title: 'Clean reconciliation', detail: `No differences reported at ${at}.`, items: result.discrepancies };
  if (result.status === 'drift') return { tone: 'warn', title: 'Differences found', detail: `Local records and the Practice account did not match at ${at}. Verify the account directly.`, items: result.discrepancies };
  return { tone: 'error', title: 'Reconciliation failed', detail: `The comparison did not complete at ${at}.`, items: result.discrepancies };
}

function stateFeedback(result: EngineActionResult, expected: EngineActionResult['state'], detail: string): Feedback {
  if (result.state === expected) return { tone: 'ok', title: `Engine state: ${result.state}`, detail };
  return { tone: 'warn', title: `Unexpected engine state: ${result.state}`, detail: 'The server responded with a different state than requested. Check the engine state above before continuing.' };
}

function ControlsContent() {
  const { system, engine, engineQuery, mode, systemQuery } = useWorkspaceStatus();
  const readiness = useReadinessCheck({ query: { queryKey: getReadinessCheckQueryKey(), refetchInterval: 15_000 } });
  const { session, csrfToken, request } = useOwnerSession();
  const refresh = useRefreshEngine();
  const form = useForm<ArmFormValues>({ defaultValues: { confirmation: '' } });
  const [feedback, setFeedback] = useState<Partial<Record<EngineAction, Feedback>>>({});

  const reconcile = useReconcilePractice({ request, mutation: { retry: false } });
  const pause = usePausePractice({ request, mutation: { retry: false } });
  const stop = useEmergencyStopPractice({ request, mutation: { retry: false } });
  const arm = useArmPractice({ request, mutation: { retry: false } });

  const busy = reconcile.isPending || pause.isPending || stop.isPending || arm.isPending;
  const hasToken = csrfToken !== null;
  const practice = mode === 'practice';

  const run = async (action: EngineAction, task: () => Promise<Feedback>) => {
    if (!hasToken) return;
    setFeedback({});
    try {
      const result = await task();
      setFeedback((current) => ({ ...current, [action]: result }));
    } catch (error) {
      setFeedback((current) => ({ ...current, [action]: { tone: 'error', ...describeActionError(action, error) } }));
      if (errorStatus(error) === 401) void session.refetch();
      // The server may have acted even when the response was lost.
      void refresh();
    }
  };

  const onReconcile = () => run('reconcile', async () => {
    const result = await reconcile.mutateAsync();
    void refresh();
    return reconcileFeedback(result);
  });
  const onPause = () => run('pause', async () => {
    const result = await pause.mutateAsync();
    void refresh(result);
    return stateFeedback(result, 'paused', 'New submissions are stopped. Orders were not cancelled and positions were not closed.');
  });
  const onStop = () => run('stop', async () => {
    const result = await stop.mutateAsync();
    void refresh(result);
    return stateFeedback(result, 'fault', 'The engine is stopped. Existing orders and positions may still be open. Verify the Practice account with OANDA now.');
  });
  const onArm = () => run('arm', async () => {
    const result = await arm.mutateAsync({ data: ArmInputValue });
    form.reset();
    void refresh(result);
    return stateFeedback(result, 'armed', 'The engine may now submit orders to the OANDA Practice environment.');
  });

  const submissionEnabled = engine && system
    ? engine.orderSubmissionEnabled && system.brokerOrderSubmissionEnabled
    : null;
  const ready = readiness.isError || !readiness.data ? null : readiness.data.ready;
  const conditions: ArmCondition[] = [
    { id: 'submission', label: 'Order submission enabled on the server', met: submissionEnabled },
    { id: 'mode', label: 'OANDA Practice mode', met: mode ? practice : null },
    { id: 'credentials', label: 'Practice credentials configured', met: system ? system.practiceCredentialsConfigured : null },
    { id: 'readiness', label: 'Service ready', met: ready },
    { id: 'paused', label: 'Engine paused, with no fault', met: engine ? engine.state === 'paused' : null },
    { id: 'reconciliation', label: 'Reconciliation healthy', met: engine ? engine.reconciliationHealthy && engine.lastReconciledAt !== null : null },
    { id: 'session', label: 'Session security token present', met: hasToken },
  ];

  const reconcileBlock = !system
    ? (systemQuery.isLoading ? 'Checking whether reconciliation is available.' : 'Mode is unconfirmed, so reconciliation is unavailable.')
    : !practice
      ? 'Reconciliation is only available in OANDA Practice mode.'
      : !system.practiceCredentialsConfigured ? 'Practice credentials are not configured on the server.' : null;

  return (
    <>
      <PageHeading title="Controls">Check the engine, then act. Nothing here retries on its own.</PageHeading>

      {!hasToken && <div className="notice-gap"><QueryNotice title="Controls locked" detail="The session has no security token. If you need to stop activity now, use OANDA directly." onRetry={() => void session.refetch()} testId="csrf" /></div>}

      <section className="engine-panel" aria-labelledby="engine-title">
        <div className="engine-head">
          <h2 id="engine-title">Engine</h2>
          {engine && <StatusPill tone={engineTone(engine.state)} testId="status-engine-state">{humanizeCode(engine.state)}</StatusPill>}
        </div>
        {engineQuery.isLoading ? <LoadingBlock lines={3} /> : engine ? (
          <FactList facts={[
            { label: 'Reconciliation', value: engine.reconciliationHealthy ? 'Healthy' : 'Not healthy', testId: 'status-reconciliation' },
            { label: 'Last reconciliation', value: engine.lastReconciledAt ? formatTimestamp(engine.lastReconciledAt) : 'Never reported', testId: 'text-last-reconciled' },
            { label: 'Order submission', value: engine.orderSubmissionEnabled ? 'Enabled on server' : 'Disabled on server', testId: 'status-order-submission' },
            { label: 'Reason for state', value: engine.latchReason ? humanizeCode(engine.latchReason) : 'None reported', testId: 'text-latch-reason' },
          ]} />
        ) : <QueryNotice title="Engine state unconfirmed" detail="Do not assume the engine is paused. Pause and emergency stop remain available." onRetry={() => void engineQuery.refetch()} testId="controls-engine" />}
      </section>

      <section className="stop-panel" aria-labelledby="stop-title">
        <div className="action-copy">
          <h2 id="stop-title">Emergency stop</h2>
          <p>Puts the engine in a fault state. It does not close positions or cancel orders. Verify any existing exposure directly with OANDA.</p>
        </div>
        <div className="action-body">
          <AlertDialog>
            <AlertDialogTrigger asChild>
              <button type="button" className="button-stop" disabled={!hasToken || stop.isPending} data-testid="button-emergency-stop"><OctagonX size={18} aria-hidden="true" />{stop.isPending ? 'Stopping engine' : 'Emergency stop'}</button>
            </AlertDialogTrigger>
            <AlertDialogContent className="stop-dialog" data-testid="dialog-emergency-stop">
              <AlertDialogHeader>
                <AlertDialogTitle>Stop the engine?</AlertDialogTitle>
                <AlertDialogDescription>This only changes the engine state. Open positions stay open and existing orders are not cancelled. Check your OANDA Practice account directly afterwards.</AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter className="stop-dialog-actions">
                <AlertDialogCancel className="button-secondary" data-testid="button-cancel-emergency-stop">Cancel</AlertDialogCancel>
                <AlertDialogAction className="button-stop" onClick={() => void onStop()} data-testid="button-confirm-emergency-stop">Stop engine</AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
          <FeedbackNote action="stop" feedback={feedback.stop} />
        </div>
      </section>

      <div className="action-list">
        <ActionRow title="Reconcile" description="Compares local records with the OANDA Practice account. It does not place orders.">
          <button type="button" className="button-secondary" onClick={() => void onReconcile()} disabled={!hasToken || busy || reconcileBlock !== null} aria-describedby={reconcileBlock ? 'reconcile-block' : undefined} data-testid="button-reconcile"><RefreshCw size={17} aria-hidden="true" />{reconcile.isPending ? 'Reconciling' : 'Reconcile now'}</button>
          {reconcileBlock && <p id="reconcile-block" className="action-note" data-testid="text-reconcile-block">{reconcileBlock}</p>}
          <FeedbackNote action="reconcile" feedback={feedback.reconcile} />
        </ActionRow>

        <ActionRow title="Arm Practice" description="Lets the engine submit orders to the OANDA Practice environment. Every condition must be met, and your sign-in must be under five minutes old.">
          <ArmPanel
            conditions={conditions}
            submissionEnabled={submissionEnabled}
            armed={engine?.state === 'armed'}
            lastReconciledAt={engine?.lastReconciledAt ?? null}
            form={form}
            busy={busy}
            pending={arm.isPending}
            onArm={() => void onArm()}
          />
          <FeedbackNote action="arm" feedback={feedback.arm} />
        </ActionRow>
      </div>

      <section className="pause-dock" aria-labelledby="pause-title" data-testid="panel-pause">
        <div className="pause-result">
          <FeedbackNote action="pause" feedback={feedback.pause} />
          {feedback.pause && <button type="button" className="pause-dismiss" onClick={() => setFeedback((current) => ({ ...current, pause: undefined }))} aria-label="Dismiss pause result" data-testid="button-dismiss-pause-result"><X size={18} aria-hidden="true" /></button>}
        </div>
        <div className="pause-main">
          <div className="pause-copy">
            <h2 id="pause-title">Pause</h2>
            <p id="pause-note">Stops new submissions. Does not cancel orders or close positions.{engine?.state === 'fault' && ' Clears the current fault, so find its cause first.'}</p>
          </div>
          <button type="button" className="button-primary" onClick={() => void onPause()} disabled={!hasToken || pause.isPending || stop.isPending || engine?.state === 'paused'} aria-describedby="pause-note" data-testid="button-pause"><Pause size={17} aria-hidden="true" />{pause.isPending ? 'Pausing' : engine?.state === 'paused' ? 'Paused' : 'Pause'}</button>
        </div>
      </section>
    </>
  );
}

export default function Controls() {
  return <WorkspaceShell title="Controls"><ControlsContent /></WorkspaceShell>;
}
