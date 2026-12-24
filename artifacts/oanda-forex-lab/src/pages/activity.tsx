import { ArrowRight, ListTree, ScrollText } from 'lucide-react';
import { Link } from 'wouter';
import { WorkspaceShell } from '@/components/workspace-shell';
import { FactList, LoadingBlock, PageHeading, QueryNotice, UnavailablePanel } from '@/components/workspace-ui';
import { useWorkspaceStatus } from '@/hooks/use-workspace';
import { formatTimestamp, humanizeCode } from '@/lib/engine-format';

function ActivityContent() {
  const { engine, engineQuery } = useWorkspaceStatus();
  return (
    <>
      <PageHeading title="Activity">The engine&apos;s current record. A full history is not available here yet.</PageHeading>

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

      <div className="unavailable-stack">
        <UnavailablePanel icon={<ListTree size={20} />} title="Orders and fills" testId="broker-activity">
          This workspace cannot list broker activity yet. An empty page does not mean the Practice account has no orders or positions. Verify those with OANDA directly.
        </UnavailablePanel>
        <UnavailablePanel icon={<ScrollText size={20} />} title="Audit history" testId="audit-history">
          Past control actions cannot be listed here yet. Only the latest engine record above is available.
        </UnavailablePanel>
      </div>
    </>
  );
}

export default function ActivityPage() {
  return <WorkspaceShell title="Activity"><ActivityContent /></WorkspaceShell>;
}
