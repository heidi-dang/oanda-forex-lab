import { ArrowRight } from 'lucide-react';
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'wouter';
import { WorkspaceShell } from '@/components/workspace-shell';
import { FactList, LoadingBlock, PageHeading, QueryNotice } from '@/components/workspace-ui';
import { useWorkspaceStatus } from '@/hooks/use-workspace';
import { formatTimestamp, humanizeCode } from '@/lib/engine-format';

type ActivityItem = { id: string; createdAt: string; instrument?: string; state?: string; strategyId?: string; actor?: string; eventType?: string };
type ActivityPageData = { items: ActivityItem[]; nextOffset: number | null };

function HistoryPanel({ kind, title }: { kind: 'activity' | 'audit'; title: string }) {
  const [offset, setOffset] = useState(0);
  const query = useQuery({
    queryKey: ['engine-history', kind, offset],
    queryFn: async ({ signal }): Promise<ActivityPageData> => {
      const response = await fetch(`/api/v1/engine/${kind}?limit=25&offset=${offset}`, {
        credentials: 'same-origin', cache: 'no-store', signal,
      });
      if (!response.ok) throw new Error('History unavailable');
      return response.json();
    },
    retry: false,
    refetchOnWindowFocus: true,
  });
  return (
    <section className="plain-panel" data-testid={`history-${kind}`}>
      <h2>{title}</h2>
      {query.isLoading ? <LoadingBlock lines={3} /> : query.isError || !query.data ? (
        <QueryNotice title="History unavailable" detail="The server could not provide the current records." onRetry={() => void query.refetch()} testId={`history-error-${kind}`} />
      ) : (
        <>
          {query.data.items.length === 0 ? <p>No persisted records on this page.</p> : query.data.items.map(item => (
            <FactList key={item.id} facts={[
              { label: item.instrument ?? item.actor ?? 'Record', value: humanizeCode(item.state ?? item.eventType ?? 'unknown'), detail: formatTimestamp(item.createdAt), testId: `history-record-${item.id}` },
            ]} />
          ))}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12 }}>
            <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 25))}>Previous</button>
            <button type="button" disabled={query.data.nextOffset === null} onClick={() => setOffset(query.data?.nextOffset ?? offset)}>Next</button>
            <button type="button" onClick={() => void query.refetch()}>Refresh</button>
          </div>
        </>
      )}
      <p>Local persisted records only; not a complete broker account statement.</p>
    </section>
  );
}

function ActivityContent() {
  const { engine, engineQuery } = useWorkspaceStatus();
  return (
    <>
      <PageHeading title="Activity">Engine status and persisted local activity.</PageHeading>

      <section className="plain-panel first-panel">
        <h2>Latest engine record</h2>
        {engineQuery.isLoading ? <LoadingBlock lines={3} /> : engine ? (
          <FactList facts={[
            { label: 'Engine state', value: humanizeCode(engine.state), testId: 'status-activity-engine' },
            { label: 'Reason for state', value: engine.latchReason ? humanizeCode(engine.latchReason) : 'None reported', testId: 'text-activity-reason' },
            { label: 'State revision', value: <span className="mono">{engine.generation}</span>, detail: 'Increases when the engine state changes', testId: 'text-activity-generation' },
            { label: 'Last reconciled', value: engine.lastReconciledAt ? formatTimestamp(engine.lastReconciledAt) : 'Never reported', testId: 'text-activity-reconciled-at' },
          ]} />
        ) : <QueryNotice title="Engine record unavailable" detail="The latest engine state could not be read." onRetry={() => void engineQuery.refetch()} testId="activity-engine" />}
        <Link href="/controls" className="panel-link" data-testid="link-activity-controls">Open controls <ArrowRight size={16} aria-hidden="true" /></Link>
      </section>

      <HistoryPanel kind="activity" title="Order activity" />
      <HistoryPanel kind="audit" title="Audit history" />
    </>
  );
}

export default function ActivityPage() {
  return <WorkspaceShell title="Activity"><ActivityContent /></WorkspaceShell>;
}
