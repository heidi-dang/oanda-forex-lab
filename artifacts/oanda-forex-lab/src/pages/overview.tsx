import type { ReactNode } from 'react';
import { getHealthCheckQueryKey, getListPracticePositionsQueryKey, getReadinessCheckQueryKey, useGetAccountSummary, useHealthCheck, useListPracticePositions, useReadinessCheck } from '@workspace/api-client-react';
import { ArrowRight, BriefcaseBusiness } from 'lucide-react';
import { Link } from 'wouter';
import { WorkspaceShell } from '@/components/workspace-shell';
import { FactList, LoadingBlock, PageHeading, QueryNotice, StatusPill } from '@/components/workspace-ui';
import { useWorkspaceStatus } from '@/hooks/use-workspace';
import { engineTone, formatTimestamp, humanizeCode } from '@/lib/engine-format';

function Signal({ title, children }: { title: string; children: ReactNode }) {
  return <article className="signal-card"><h3>{title}</h3>{children}</article>;
}

function AccountPanel() {
  const query = useGetAccountSummary({ query: { retry: false, refetchOnWindowFocus: false } });
  const account = query.isError ? undefined : query.data;
  const positionsQuery = useListPracticePositions({ limit: 20 }, { query: { queryKey: getListPracticePositionsQueryKey({ limit: 20 }), retry: false } });
  const positions = positionsQuery.isError ? undefined : positionsQuery.data;
  return (
    <section className="plain-panel" data-testid="account-summary">
      <h2>Account summary</h2>
      {query.isLoading ? <LoadingBlock lines={3} /> : query.isError ? (
        <QueryNotice title="Account unavailable" detail="Current account values could not be verified." onRetry={() => void query.refetch()} testId="account-summary-error" />
      ) : account?.available ? (
        <FactList facts={[
          { label: 'Balance', value: account.balance !== null && account.currency ? `${account.balance} ${account.currency}` : 'Unknown', testId: 'account-balance' },
          { label: 'Net asset value', value: account.nav !== null && account.currency ? `${account.nav} ${account.currency}` : 'Unknown', testId: 'account-nav' },
          { label: 'Available margin', value: account.marginAvailable !== null && account.currency ? `${account.marginAvailable} ${account.currency}` : 'Unknown', testId: 'account-margin' },
          { label: 'Source', value: account.source === 'practice_read_only' ? 'OANDA Practice read-only' : 'Unavailable', testId: 'account-source' },
          { label: 'As of', value: account.asOf ? formatTimestamp(account.asOf) : 'Unknown', testId: 'account-observed' },
        ]} />
      ) : <p>No account summary is available in the current mode.</p>}
      {query.isFetching && !query.isLoading && <p className="freshness-note" role="status">Refresh pending · values above are the previous observed snapshot, not a confirmed current reading.</p>}
      <p className="source-caption">Source: {account?.source ?? 'unavailable'} · Practice data is read-only and is never represented as local paper.</p>
      <button type="button" className="inline-retry" onClick={() => void query.refetch()} disabled={query.isFetching}>Refresh account summary</button>
    </section>
  );
}

function PositionsPanel() {
  const query = useListPracticePositions({ limit: 20 }, { query: { queryKey: getListPracticePositionsQueryKey({ limit: 20 }), retry: false } });
  const page = query.isError ? undefined : query.data;
  return (
    <section className="plain-panel">
      <div className="section-title-row"><div><p className="eyebrow">PRACTICE · READ ONLY</p><h2>Open positions</h2></div><BriefcaseBusiness size={19} aria-hidden="true" /></div>
      {query.isLoading ? <LoadingBlock lines={3} /> : query.isError || !page ? <QueryNotice title="Positions unavailable" detail="The Practice position read could not be confirmed." onRetry={() => void query.refetch()} /> :
        page.items.length === 0 ? <p>No Practice positions were reported at this time.</p> :
          <div className="record-list">{page.items.map((item) => <div className="record-row" key={item.id}>
            <strong>{item.instrument}</strong><span className="mono">{item.signedUnits} units</span><span>Entry {item.entryPrice}</span><small>{formatTimestamp(item.observedAt)}</small>
          </div>)}</div>}
      {query.isFetching && !query.isLoading && <p className="freshness-note" role="status">Refresh pending · the shown position snapshot may no longer be current.</p>}
      <p className="source-caption">Source: {page?.source ?? 'unavailable'} · Snapshot {page?.asOf ? formatTimestamp(page.asOf) : 'unknown'}</p>
    </section>
  );
}

function OverviewContent() {
  const { system, systemQuery, engine, engineQuery, mode, modeLabel } = useWorkspaceStatus();
  const health = useHealthCheck({ query: { queryKey: getHealthCheckQueryKey() } });
  const readiness = useReadinessCheck({ query: { queryKey: getReadinessCheckQueryKey() } });

  return (
    <>
      <PageHeading
        title="Overview"
        aside={system && <div className="updated-at"><span>Status read</span><span className="mono" data-testid="text-updated-at">{formatTimestamp(system.updatedAt)}</span></div>}
      >
        What the service reports right now. Anything it does not report is left blank.
      </PageHeading>

      <section className={`overview-banner banner-${mode ?? 'unknown'}`} aria-label="Mode and engine">
        <div className="banner-main">
          <div>
            <div className="mode-name" data-testid="text-overview-mode">{modeLabel}</div>
            <p>{mode === 'practice' ? 'Set to the OANDA Practice environment. No live trading.' : mode === 'simulation' ? 'Local research. Nothing is sent to a broker.' : 'The current mode has not been confirmed.'}</p>
          </div>
          {engine && <StatusPill tone={engineTone(engine.state)} testId="status-overview-engine">Engine {engine.state}</StatusPill>}
        </div>
        <div className="banner-facts">
          {engineQuery.isLoading ? <LoadingBlock lines={3} /> : engine ? (
            <FactList facts={[
              { label: 'Reconciliation', value: engine.reconciliationHealthy ? 'Healthy' : 'Not healthy', testId: 'status-overview-reconciliation' },
              { label: 'Last reconciled', value: engine.lastReconciledAt ? formatTimestamp(engine.lastReconciledAt) : 'Never reported', testId: 'text-overview-reconciled-at' },
              { label: 'Order submission', value: engine.orderSubmissionEnabled ? 'Enabled on server' : 'Disabled on server', testId: 'status-overview-submission' },
            ]} />
          ) : <QueryNotice title="Engine status unavailable" detail="The engine state could not be confirmed." onRetry={() => void engineQuery.refetch()} testId="overview-engine" />}
        </div>
        <Link href="/controls" className="banner-link" data-testid="link-overview-controls">Open controls <ArrowRight size={16} aria-hidden="true" /></Link>
      </section>

      <AccountPanel />
      <PositionsPanel />
      <section className="plain-panel" aria-labelledby="performance-title">
        <p className="eyebrow">NOT REPORTED BY CURRENT ACCOUNT CONTRACT</p>
        <h2 id="performance-title">Performance and risk</h2>
        <dl className="metric-grid">
          <div><dt>Realized P&amp;L</dt><dd>Unknown</dd></div>
          <div><dt>Unrealized P&amp;L</dt><dd>Unknown</dd></div>
          <div><dt>Risk utilization</dt><dd>Unknown</dd></div>
          <div><dt>Account freshness</dt><dd>Available on account snapshot</dd></div>
        </dl>
        <p className="source-caption">The current account-summary API exposes balance, NAV and available margin only. No P&amp;L or risk value is inferred from position prices.</p>
      </section>

      <div className="section-heading"><h2>Service</h2></div>
      <section className="signal-grid" aria-label="Service status">
        <Signal title="Health">
          {health.isLoading ? <LoadingBlock lines={1} /> : health.isError || !health.data ? (
            <><strong className="signal-value" data-testid="status-health">Unavailable</strong><button type="button" className="inline-retry" onClick={() => void health.refetch()} data-testid="button-retry-dashboard-health">Retry health check</button></>
          ) : <><strong className="signal-value" data-testid="status-health">{health.data.status}</strong><span className="signal-detail">Response from the health check</span></>}
        </Signal>
        <Signal title="Readiness">
          {readiness.isLoading ? <LoadingBlock lines={2} /> : readiness.isError || !readiness.data ? (
            <><strong className="signal-value" data-testid="status-readiness">Unavailable</strong><button type="button" className="inline-retry" onClick={() => void readiness.refetch()} data-testid="button-retry-dashboard-readiness">Retry readiness check</button></>
          ) : <><strong className="signal-value" data-testid="status-readiness">{readiness.data.ready ? 'Ready' : 'Not ready'}</strong><span className="signal-detail" data-testid="text-readiness-reasons">{readiness.data.reasons.length ? readiness.data.reasons.map(humanizeCode).join('. ') : 'No blocking reasons reported'}</span></>}
        </Signal>
      </section>

      <section className="plain-panel">
        <h2>Configuration</h2>
        {systemQuery.isLoading ? <LoadingBlock lines={3} /> : system ? (
          <FactList facts={[
            { label: 'Broker order submission', value: system.brokerOrderSubmissionEnabled ? 'Enabled' : 'Disabled', testId: 'status-config-submission' },
            { label: 'Practice credentials', value: system.practiceCredentialsConfigured ? 'Configured' : 'Not configured', detail: 'Managed on the server and never shown here', testId: 'status-config-credentials' },
            { label: 'Broker adapter', value: system.brokerAdapterImplemented ? 'Implemented' : 'Not implemented', testId: 'status-config-adapter' },
            { label: 'Research worker process', value: system.researchWorkerReady ? 'Available' : 'Unavailable', detail: 'Process health is separate from queued-job progress', testId: 'status-config-research-worker' },
            { label: 'Research queue progress', value: humanizeCode(system.researchQueueState), detail: `${system.researchQueueQueuedCount} queued · ${system.researchQueueRunningCount} running · ${system.researchQueueStaleCount} stale${system.researchQueueLastProgressAt ? ` · Last heartbeat ${formatTimestamp(system.researchQueueLastProgressAt)}` : ''}`, testId: 'status-config-research-queue' },
            { label: 'Paper worker process', value: system.paperWorkerReady ? 'Available' : 'Unavailable', detail: 'Process health only; no paper jobs are summarized here', testId: 'status-config-paper-worker' },
            { label: 'Alert channel', value: system.alertsConfigured ? 'Configured' : 'Not configured', detail: 'Sender, recipient, and provider credentials stay server-side', testId: 'status-config-alerts' },
            { label: 'Alert monitor', value: humanizeCode(system.alertMonitorState), detail: 'Monitors worker readiness independently', testId: 'status-config-alert-monitor' },
            { label: 'Alert delivery', value: humanizeCode(system.alertDeliveryState), detail: `${system.alertPendingCount} pending · ${system.alertFailedCount} failed`, testId: 'status-config-alert-delivery' },
            { label: 'Last alert failure', value: system.alertLastErrorCode ? humanizeCode(system.alertLastErrorCode) : 'None reported', detail: system.alertLastAttemptAt ? `Last attempt ${formatTimestamp(system.alertLastAttemptAt)}` : 'No delivery attempt recorded', testId: 'status-config-alert-error' },
          ]} />
        ) : <QueryNotice title="Configuration unconfirmed" detail="System status is unavailable." onRetry={() => void systemQuery.refetch()} testId="overview-system" />}
      </section>
    </>
  );
}

export default function Overview() {
  return <WorkspaceShell title="Overview"><OverviewContent /></WorkspaceShell>;
}
