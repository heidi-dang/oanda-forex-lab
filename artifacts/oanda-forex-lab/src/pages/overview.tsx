import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getHealthCheckQueryKey, getReadinessCheckQueryKey, useHealthCheck, useReadinessCheck } from '@workspace/api-client-react';
import { ArrowRight } from 'lucide-react';
import { Link } from 'wouter';
import { WorkspaceShell } from '@/components/workspace-shell';
import { FactList, LoadingBlock, PageHeading, QueryNotice, StatusPill } from '@/components/workspace-ui';
import { useWorkspaceStatus } from '@/hooks/use-workspace';
import { engineTone, formatTimestamp, humanizeCode } from '@/lib/engine-format';

function Signal({ title, children }: { title: string; children: ReactNode }) {
  return <article className="signal-card"><h3>{title}</h3>{children}</article>;
}

type AccountSummary = {
  available: boolean;
  currency?: string;
  balance?: string;
  nav?: string;
  marginAvailable?: string;
  observedAt?: string;
};

function AccountPanel() {
  const query = useQuery({
    queryKey: ['engine-account-summary'],
    queryFn: async ({ signal }): Promise<AccountSummary> => {
      const response = await fetch('/api/v1/engine/account-summary', {
        credentials: 'same-origin', cache: 'no-store', signal,
      });
      if (!response.ok) throw new Error('Account summary unavailable');
      return response.json();
    },
    retry: false,
    refetchOnWindowFocus: false,
  });
  const account = query.isError ? undefined : query.data;
  return (
    <section className="plain-panel" data-testid="account-summary">
      <h2>Account summary</h2>
      {query.isLoading ? <LoadingBlock lines={3} /> : query.isError ? (
        <QueryNotice title="Account unavailable" detail="Current account values could not be verified." onRetry={() => void query.refetch()} testId="account-summary-error" />
      ) : account?.available ? (
        <FactList facts={[
          { label: 'Balance', value: `${account.balance} ${account.currency}`, testId: 'account-balance' },
          { label: 'Net asset value', value: `${account.nav} ${account.currency}`, testId: 'account-nav' },
          { label: 'Available margin', value: `${account.marginAvailable} ${account.currency}`, testId: 'account-margin' },
          { label: 'Observed at', value: account.observedAt ? formatTimestamp(account.observedAt) : 'Unknown', testId: 'account-observed' },
        ]} />
      ) : <p>No broker account summary is available in the current mode.</p>}
      <button type="button" className="inline-retry" onClick={() => void query.refetch()} disabled={query.isFetching}>Refresh account summary</button>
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
          ]} />
        ) : <QueryNotice title="Configuration unconfirmed" detail="System status is unavailable." onRetry={() => void systemQuery.refetch()} testId="overview-system" />}
      </section>
    </>
  );
}

export default function Overview() {
  return <WorkspaceShell title="Overview"><OverviewContent /></WorkspaceShell>;
}
