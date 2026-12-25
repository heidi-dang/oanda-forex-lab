import { type ReactNode, useEffect, useRef, useState } from 'react';
import { useForm } from 'react-hook-form';
import {
  ResetFaultInputValue,
  getListPracticePositionsQueryKey,
  getReadinessCheckQueryKey,
  useEmergencyStopPractice,
  usePausePractice,
  useReadinessCheck,
  useReconcilePractice,
  useResetPracticeFault,
  usePreviewFlatten,
  useConfirmFlatten,
  useListPracticePositions,
  type EngineActionResult,
  type ReconciliationResult,
  type RiskReductionPreview,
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
  const resetFault = useResetPracticeFault({ request, mutation: { retry: false } });
  const flattenPreviewMutation = usePreviewFlatten({ request, mutation: { retry: false } });
  const flattenConfirmMutation = useConfirmFlatten({ request, mutation: { retry: false } });
  const positions = useListPracticePositions({ limit: 100 }, { query: { queryKey: getListPracticePositionsQueryKey({ limit: 100 }), retry: false } });

  const busy = reconcile.isPending || pause.isPending || stop.isPending || resetFault.isPending;
  const hasToken = csrfToken !== null;
  const practice = mode === 'practice';
  const engineStateKnown = engine !== undefined && engine.state !== 'unavailable';
  const canChangeEngineState = hasToken && engineStateKnown;
  const resetEligible = engine?.state === 'fault'
    && engine.reconciliationHealthy
    && engine.lastReconciledAt !== null;
  const [flattenPreview, setFlattenPreview] = useState<RiskReductionPreview | null>(null);
  const [flattenPhrase, setFlattenPhrase] = useState('');
  const [flattenFeedback, setFlattenFeedback] = useState('');
  const [clockNow, setClockNow] = useState(() => Date.now());
  const flattenConfirmStarted = useRef(false);

  useEffect(() => {
    if (!flattenPreview || flattenPreview.state !== 'previewed') return;
    const timer = window.setInterval(() => setClockNow(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [flattenPreview]);

  const run = async (action: EngineAction, task: () => Promise<Feedback>) => {
    if (!hasToken || (action !== 'reconcile' && !engineStateKnown)) return;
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
  const onResetFault = async () => {
    if (!hasToken || !resetEligible) return;
    setFeedback({});
    try {
      const result = await resetFault.mutateAsync({ data: ResetFaultInputValue });
      void refresh(result);
      setFeedback(current => ({ ...current, reset: stateFeedback(result, 'paused', 'The server responded to the fault-reset request. Verify the engine state and fault cause before proceeding.') }));
    } catch (error) {
      setFeedback(current => ({ ...current, reset: { tone: 'error', ...describeActionError('reset', error) } }));
      if (errorStatus(error) === 401) void session.refetch();
      void refresh();
    }
  };
  const onPreviewFlatten = async () => {
    if (!hasToken || mode !== 'practice' || flattenPreviewMutation.isPending || flattenConfirmMutation.isPending) return;
    setFlattenFeedback('');
    setFlattenPhrase('');
    try {
      const result = await flattenPreviewMutation.mutateAsync({
        data: { action: 'flatten', idempotencyKey: window.crypto.randomUUID() },
      });
      flattenConfirmStarted.current = false;
      setClockNow(Date.now());
      setFlattenPreview(result);
      setFlattenFeedback(result.mockOnly ? 'Server returned a mock-only preview. No broker order was sent.' : 'Preview source was not marked mock-only; confirmation remains blocked.');
    } catch {
      setFlattenPreview(null);
      setFlattenFeedback('No scoped preview was confirmed. The server did not authorize a flatten action.');
    }
  };
  const flattenExpired = flattenPreview ? new Date(flattenPreview.expiresAt).getTime() <= clockNow : true;
  const onConfirmFlatten = async () => {
    if (
      !flattenPreview
      || flattenPreview.state !== 'previewed'
      || flattenExpired
      || !flattenPreview.mockOnly
      || flattenPhrase !== flattenPreview.confirmation
      || flattenConfirmMutation.isPending
      || flattenConfirmStarted.current
    ) return;
    flattenConfirmStarted.current = true;
    setFlattenFeedback('');
    try {
      const result = await flattenConfirmMutation.mutateAsync({
        data: { previewId: flattenPreview.id, confirmation: flattenPhrase },
      });
      setFlattenPreview(result);
      setFlattenPhrase('');
      setFlattenFeedback(`Mock-only server outcome: ${humanizeCode(result.state)}. No broker order was submitted by this workspace.`);
    } catch {
      setFlattenFeedback('Mock confirmation was not accepted. Outcome is unknown; inspect the server state before retrying.');
    }
  };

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
        ) : <QueryNotice title="Engine state unconfirmed" detail="Do not assume the engine is paused. State-changing controls stay disabled until the server confirms the engine state." onRetry={() => void engineQuery.refetch()} testId="controls-engine" />}
      </section>

      <section className="plain-panel" aria-labelledby="exposure-title">
        <p className="eyebrow">PRACTICE · READ ONLY</p><h2 id="exposure-title">Outstanding exposure</h2>
        {positions.isLoading ? <LoadingBlock lines={2} /> : positions.isError ? <QueryNotice title="Exposure unavailable" detail="Open positions could not be verified. Check OANDA Practice directly before any action." onRetry={() => void positions.refetch()} /> :
          positions.data?.items.length ? <ul className="exposure-list">{positions.data.items.map(item => <li key={item.id}><strong>{item.instrument}</strong><span className="mono">{item.signedUnits} units</span><small>Entry {item.entryPrice} · {formatTimestamp(item.observedAt)}</small></li>)}</ul> :
            <p>No open Practice positions were reported in this snapshot.</p>}
        <p className="source-caption">Source: {positions.data?.source ?? 'unavailable'} · Snapshot {positions.data?.asOf ? formatTimestamp(positions.data.asOf) : 'unknown'} · Orders may still be outstanding; this is not a complete broker statement.</p>
      </section>
      <section className="plain-panel" aria-labelledby="limits-title">
        <p className="eyebrow">SERVER AUTHORITY REQUIRED</p><h2 id="limits-title">Hard limits and remaining budget</h2>
        <dl className="metric-grid">
          <div><dt>Hard exposure limits</dt><dd>Unknown</dd></div>
          <div><dt>Remaining risk budget</dt><dd>Unknown</dd></div>
          <div><dt>Fault status</dt><dd>{engine ? humanizeCode(engine.state) : 'Unknown'}</dd></div>
          <div><dt>Reconciliation freshness</dt><dd>{engine?.lastReconciledAt ? formatTimestamp(engine.lastReconciledAt) : 'Unknown'}</dd></div>
        </dl>
        <p className="source-caption">No risk-limit or budget values are included in the current engine status contract. This interface will not calculate or infer a safety decision.</p>
      </section>

      {practice && <section className="plain-panel" aria-labelledby="flatten-title" data-testid="panel-mock-flatten">
        <p className="eyebrow">MOCK-ONLY · PRACTICE SCOPE</p>
        <h2 id="flatten-title">Scoped flatten preview</h2>
        <p>A flatten preview is an expiring server plan. This workspace cannot submit broker orders; confirmation only works with the server&apos;s injected mock transport.</p>
        <p className="source-caption">Read scope: {positions.data?.source ?? 'unavailable'} · current position snapshot {positions.data?.asOf ? formatTimestamp(positions.data.asOf) : 'unknown'} · {positions.data?.items.length ?? 'unknown'} positions</p>
        <button type="button" data-testid="button-preview-flatten" className="button-secondary" onClick={() => void onPreviewFlatten()} disabled={!hasToken || positions.isLoading || !positions.data?.items.length || flattenPreviewMutation.isPending || flattenConfirmMutation.isPending || (flattenPreview?.state === 'previewed' && !flattenExpired)}>
          {flattenPreviewMutation.isPending ? 'Requesting scoped preview…' : 'Preview mock flatten'}
        </button>
        {flattenPreview && <div className="flatten-preview" data-testid="flatten-preview">
          <p>Server state: <strong>{humanizeCode(flattenPreview.state)}</strong> · expires {formatTimestamp(flattenPreview.expiresAt)}</p>
          <ul>{flattenPreview.targets.map(target => <li key={`${target.kind}-${target.targetId}`}>{humanizeCode(target.kind)} · {target.targetId} · {target.signedUnits ?? 'units unknown'}</li>)}</ul>
          {!flattenPreview.mockOnly && <p role="alert">This response is not marked mock-only. Confirmation is blocked.</p>}
          {flattenExpired && flattenPreview.state === 'previewed' && <p role="alert" data-testid="text-flatten-expired">Preview expired. Request a new server preview before continuing.</p>}
          {flattenPreview.state === 'previewed' && !flattenExpired && flattenPreview.mockOnly && <>
            <label className="field-label">Type the server confirmation phrase
              <input data-testid="input-confirm-flatten" value={flattenPhrase} onChange={event => setFlattenPhrase(event.target.value)} autoComplete="off" />
            </label>
            <p className="source-caption mono">{flattenPreview.confirmation}</p>
            <button type="button" data-testid="button-confirm-flatten" className="button-stop" onClick={() => void onConfirmFlatten()} disabled={flattenPhrase !== flattenPreview.confirmation || flattenConfirmMutation.isPending || flattenConfirmStarted.current}>
              {flattenConfirmMutation.isPending ? 'Submitting mock confirmation…' : 'Confirm mock-only plan'}
            </button>
          </>}
          {flattenPreview.state !== 'previewed' && <p data-testid="text-flatten-outcome">Server outcome: {humanizeCode(flattenPreview.state)}. This is mock-only state, not a broker statement.</p>}
        </div>}
        {flattenFeedback && <p className="source-caption" role="status" data-testid="text-flatten-feedback">{flattenFeedback}</p>}
      </section>}

      <section className="stop-panel" aria-labelledby="stop-title">
        <div className="action-copy">
          <h2 id="stop-title">Emergency stop</h2>
          <p>Puts the engine in a fault state. It does not close positions or cancel orders. Verify any existing exposure directly with OANDA.</p>
          {!engineStateKnown && <p className="source-caption" role="status" data-testid="text-engine-control-unknown">Engine state is unavailable; state-changing controls stay disabled.</p>}
        </div>
        <div className="action-body">
        <AlertDialog>
            <AlertDialogTrigger asChild>
              <button type="button" className="button-stop" disabled={!canChangeEngineState || stop.isPending} data-testid="button-emergency-stop"><OctagonX size={18} aria-hidden="true" />{stop.isPending ? 'Stopping engine' : 'Emergency stop'}</button>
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
          <AlertDialog>
            <AlertDialogTrigger asChild><button type="button" className="button-secondary" disabled={!hasToken || busy || reconcileBlock !== null} aria-describedby={reconcileBlock ? 'reconcile-block' : undefined} data-testid="button-reconcile"><RefreshCw size={17} aria-hidden="true" />{reconcile.isPending ? 'Reconciling' : 'Reconcile now'}</button></AlertDialogTrigger>
            <AlertDialogContent>
              <AlertDialogHeader><AlertDialogTitle>Compare with Practice?</AlertDialogTitle><AlertDialogDescription>This reads the Practice account and records a reconciliation. It does not place, cancel, or close orders. If the service is unavailable, no clean comparison is implied.</AlertDialogDescription></AlertDialogHeader>
              <AlertDialogFooter><AlertDialogCancel className="button-secondary">Cancel</AlertDialogCancel><AlertDialogAction className="button-primary" onClick={() => void onReconcile()}>Confirm reconciliation</AlertDialogAction></AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
          {reconcileBlock && <p id="reconcile-block" className="action-note" data-testid="text-reconcile-block">{reconcileBlock}</p>}
          <FeedbackNote action="reconcile" feedback={feedback.reconcile} />
        </ActionRow>

        <ActionRow title="Arm Practice" description="Lets the engine submit orders to the OANDA Practice environment. Every condition must be met, and your sign-in must be under five minutes old.">
          <ArmPanel
            conditions={conditions}
            submissionEnabled={false}
            armed={engine?.state === 'armed'}
            lastReconciledAt={engine?.lastReconciledAt ?? null}
            form={form}
            busy={busy}
            pending={false}
            onArm={() => undefined}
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
          <AlertDialog>
            <AlertDialogTrigger asChild><button type="button" className="button-primary" disabled={!canChangeEngineState || pause.isPending || stop.isPending || engine?.state === 'paused'} aria-describedby="pause-note" data-testid="button-pause"><Pause size={17} aria-hidden="true" />{pause.isPending ? 'Pausing' : engine?.state === 'paused' ? 'Paused' : 'Pause'}</button></AlertDialogTrigger>
            <AlertDialogContent><AlertDialogHeader><AlertDialogTitle>Pause new submissions?</AlertDialogTitle><AlertDialogDescription>Pause does not cancel existing orders or close positions. Review the outstanding exposure shown above. The engine stays paused by default.</AlertDialogDescription></AlertDialogHeader><AlertDialogFooter><AlertDialogCancel className="button-secondary">Keep current state</AlertDialogCancel><AlertDialogAction className="button-primary" onClick={() => void onPause()}>Confirm pause</AlertDialogAction></AlertDialogFooter></AlertDialogContent>
          </AlertDialog>
        </div>
      </section>
      {engine?.state === 'fault' && <section className="action-row reset-row">
        <div className="action-copy"><h2>Reset fault latch</h2><p>Only reset after the cause is understood and recovery is verified. This does not close exposure.</p></div>
        <div className="action-body">
           {!resetEligible && <p className="action-note" data-testid="text-reset-fault-block">A fresh clean Practice reconciliation must be recorded before reset can be enabled.</p>}
           <AlertDialog><AlertDialogTrigger asChild><button type="button" data-testid="button-reset-fault" className="button-secondary" disabled={!hasToken || busy || !resetEligible}>Reset fault latch</button></AlertDialogTrigger>
             <AlertDialogContent><AlertDialogHeader><AlertDialogTitle>Reset the Practice fault?</AlertDialogTitle><AlertDialogDescription>Confirm only after verifying the fault cause and account state. The server may refuse this request. Existing orders and positions are unaffected.</AlertDialogDescription></AlertDialogHeader><AlertDialogFooter><AlertDialogCancel className="button-secondary">Cancel</AlertDialogCancel><AlertDialogAction data-testid="button-confirm-reset-fault" className="button-stop" onClick={() => void onResetFault()}>Confirm reset request</AlertDialogAction></AlertDialogFooter></AlertDialogContent>
          </AlertDialog>
          <div role={feedback.reset?.tone === 'error' ? 'alert' : 'status'} className="feedback-slot">{feedback.reset && <div className={`feedback feedback-${feedback.reset.tone}`}><strong>{feedback.reset.title}</strong><p>{feedback.reset.detail}</p></div>}</div>
        </div>
      </section>}
    </>
  );
}

export default function Controls() {
  return <WorkspaceShell title="Controls"><ControlsContent /></WorkspaceShell>;
}
