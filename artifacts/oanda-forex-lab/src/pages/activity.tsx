import { useMemo, useState } from 'react';
import {
  getGetEngineActivityQueryKey, getGetEngineAuditQueryKey, getListPracticeFillsQueryKey,
  getGetPaperPortfolioAuditQueryKey, getGetPaperPortfolioEventsQueryKey, getListPaperPortfoliosQueryKey,
  getListPracticeOrdersQueryKey, getListPracticePositionsQueryKey, getListPracticeReconciliationsQueryKey,
  getListPracticeRiskDecisionsQueryKey, getListPracticeTradesQueryKey, useGetEngineActivity, useGetEngineAudit,
  useGetPaperPortfolioAudit, useGetPaperPortfolioEvents, useListPaperPortfolios,
  useListPracticeFills, useListPracticeOrders, useListPracticePositions, useListPracticeReconciliations,
  useListPracticeRiskDecisions, useListPracticeTrades,
} from '@workspace/api-client-react';
import { ArrowRight, Filter, RefreshCw } from 'lucide-react';
import { Link } from 'wouter';
import { WorkspaceShell } from '@/components/workspace-shell';
import { FactList, LoadingBlock, PageHeading, QueryNotice } from '@/components/workspace-ui';
import { useWorkspaceStatus } from '@/hooks/use-workspace';
import { formatTimestamp, humanizeCode } from '@/lib/engine-format';

const CATEGORIES = [
  { id: 'practice-orders', label: 'Orders', source: 'practice' },
  { id: 'practice-fills', label: 'Fills', source: 'practice' },
  { id: 'practice-trades', label: 'Trades', source: 'practice' },
  { id: 'practice-positions', label: 'Positions', source: 'practice' },
  { id: 'risk-decisions', label: 'Risk decisions', source: 'practice' },
  { id: 'reconciliations', label: 'Reconciliation', source: 'practice' },
  { id: 'engine-activity', label: 'Engine events', source: 'practice' },
  { id: 'engine-audit', label: 'Audit trail', source: 'practice' },
] as const;
type CategoryId = typeof CATEGORIES[number]['id'];
type ActivityModeFilter = 'all' | 'practice' | 'simulation';
type PageValue = { mode: string; source: string; asOf: string; items: unknown[]; nextCursor: string | null };

function describeRecord(item: unknown, index: number) {
  if (!item || typeof item !== 'object') return { title: `Record ${index + 1}`, subtitle: 'Source record', id: `${index}` };
  const record = item as Record<string, unknown>;
  const title = String(record.instrument ?? record.eventType ?? record.decision ?? record.status ?? record.state ?? `Record ${index + 1}`);
  const id = String(record.id ?? record.eventId ?? record.auditId ?? record.reconciliationId ?? index);
  const time = record.createdAt ?? record.observedAt ?? record.updatedAt;
  const subtitle = [
    typeof record.signedUnits === 'string' ? `${record.signedUnits} units` : '',
    typeof time === 'string' ? formatTimestamp(time) : '',
  ].filter(Boolean).join(' · ');
  return { title: humanizeCode(title), subtitle: subtitle || 'Details in record', id };
}

function recordDate(item: unknown): number | null {
  if (!item || typeof item !== 'object') return null;
  const record = item as Record<string, unknown>;
  const value = record.createdAt ?? record.observedAt ?? record.updatedAt;
  if (typeof value !== 'string') return null;
  const parsed = new Date(value).getTime();
  return Number.isNaN(parsed) ? null : parsed;
}

function recordStrategies(item: unknown, portfolioStrategy?: string): string {
  if (!item || typeof item !== 'object') return portfolioStrategy ?? '';
  const record = item as Record<string, unknown>;
  return [
    record.strategyId,
    record.strategyVersionId,
    record.strategyName,
    record.strategy_id,
    portfolioStrategy,
  ].filter((value): value is string => typeof value === 'string').join(' ').toLowerCase();
}

function ActivityContent() {
  const { engine, engineQuery } = useWorkspaceStatus();
  const [category, setCategory] = useState<CategoryId>('practice-orders');
  const [histories, setHistories] = useState<Partial<Record<CategoryId, string[]>>>({});
  const [modeFilter, setModeFilter] = useState<ActivityModeFilter>('all');
  const [timeFilter, setTimeFilter] = useState<'all' | '24h' | '7d' | '30d'>('all');
  const [strategyFilter, setStrategyFilter] = useState('');
  const [recordFilter, setRecordFilter] = useState('');
  const [portfolioId, setPortfolioId] = useState('');
  const [paperFeed, setPaperFeed] = useState<'events' | 'audit'>('events');
  const [paperEventPages, setPaperEventPages] = useState<number[]>([]);
  const [paperAuditPages, setPaperAuditPages] = useState<string[]>([]);
  const cursor = histories[category]?.at(-1);
  const active = (id: CategoryId) => category === id;
  const params = { limit: 25, cursor };
  const showPractice = modeFilter !== 'simulation';
  const showSimulation = modeFilter !== 'practice';
  const engineActivity = useGetEngineActivity(params, { query: { queryKey: getGetEngineActivityQueryKey(params), enabled: showPractice && active('engine-activity'), retry: false } });
  const engineAudit = useGetEngineAudit(params, { query: { queryKey: getGetEngineAuditQueryKey(params), enabled: showPractice && active('engine-audit'), retry: false } });
  const orders = useListPracticeOrders(params, { query: { queryKey: getListPracticeOrdersQueryKey(params), enabled: showPractice && active('practice-orders'), retry: false } });
  const fills = useListPracticeFills(params, { query: { queryKey: getListPracticeFillsQueryKey(params), enabled: showPractice && active('practice-fills'), retry: false } });
  const trades = useListPracticeTrades(params, { query: { queryKey: getListPracticeTradesQueryKey(params), enabled: showPractice && active('practice-trades'), retry: false } });
  const positions = useListPracticePositions(params, { query: { queryKey: getListPracticePositionsQueryKey(params), enabled: showPractice && active('practice-positions'), retry: false } });
  const risk = useListPracticeRiskDecisions(params, { query: { queryKey: getListPracticeRiskDecisionsQueryKey(params), enabled: showPractice && active('risk-decisions'), retry: false } });
  const reconciliations = useListPracticeReconciliations(params, { query: { queryKey: getListPracticeReconciliationsQueryKey(params), enabled: showPractice && active('reconciliations'), retry: false } });
  const paperPortfolios = useListPaperPortfolios({ limit: 50 }, { query: { queryKey: getListPaperPortfoliosQueryKey({ limit: 50 }), enabled: showSimulation, retry: false } });
  const currentPortfolio = paperPortfolios.data?.items.find(item => item.portfolioId === portfolioId) ?? paperPortfolios.data?.items[0];
  const beforeSequence = paperEventPages.at(-1);
  const paperEventParams = { limit: 25, beforeSequence };
  const paperEvents = useGetPaperPortfolioEvents(currentPortfolio?.portfolioId ?? '', paperEventParams, { query: { queryKey: getGetPaperPortfolioEventsQueryKey(currentPortfolio?.portfolioId ?? '', paperEventParams), enabled: showSimulation && paperFeed === 'events' && !!currentPortfolio, retry: false } });
  const paperAuditParams = { limit: 25, cursor: paperAuditPages.at(-1) };
  const paperAudit = useGetPaperPortfolioAudit(currentPortfolio?.portfolioId ?? '', paperAuditParams, { query: { queryKey: getGetPaperPortfolioAuditQueryKey(currentPortfolio?.portfolioId ?? '', paperAuditParams), enabled: showSimulation && paperFeed === 'audit' && !!currentPortfolio, retry: false } });
  const queries = {
    'engine-activity': engineActivity, 'engine-audit': engineAudit, 'practice-orders': orders,
    'practice-fills': fills, 'practice-trades': trades, 'practice-positions': positions,
    'risk-decisions': risk, reconciliations,
  };
  const query = queries[category];
  const page = (query.isError ? undefined : query.data) as PageValue | undefined;
  const activeCategory = useMemo(() => CATEGORIES.find(item => item.id === category), [category]);
  const setCategoryAndReset = (next: CategoryId) => { setCategory(next); };
  const afterTime = timeFilter === 'all' ? 0 : Date.now() - (
    timeFilter === '24h' ? 24 * 60 * 60 * 1000 :
      timeFilter === '7d' ? 7 * 24 * 60 * 60 * 1000 : 30 * 24 * 60 * 60 * 1000
  );
  const filteredItems = (page?.items ?? []).filter(item => {
    const at = recordDate(item);
    if (afterTime && (at === null || at < afterTime)) return false;
    if (strategyFilter.trim() && !recordStrategies(item).includes(strategyFilter.trim().toLowerCase())) return false;
    if (recordFilter.trim() && !JSON.stringify(item).toLowerCase().includes(recordFilter.trim().toLowerCase())) return false;
    return true;
  });
  const paperEventItems = (paperEvents.data?.items ?? []).filter(item => {
    const at = new Date(item.observedAt).getTime();
    if (afterTime && (Number.isNaN(at) || at < afterTime)) return false;
    if (strategyFilter.trim() && !recordStrategies(item, currentPortfolio?.strategyVersionId).includes(strategyFilter.trim().toLowerCase())) return false;
    if (recordFilter.trim() && !JSON.stringify(item).toLowerCase().includes(recordFilter.trim().toLowerCase())) return false;
    return true;
  });
  const paperAuditItems = (paperAudit.data?.items ?? []).filter(item => {
    const at = new Date(item.createdAt).getTime();
    if (afterTime && (Number.isNaN(at) || at < afterTime)) return false;
    if (strategyFilter.trim() && !recordStrategies(item, currentPortfolio?.strategyVersionId).includes(strategyFilter.trim().toLowerCase())) return false;
    if (recordFilter.trim() && !JSON.stringify(item).toLowerCase().includes(recordFilter.trim().toLowerCase())) return false;
    return true;
  });

  return (
    <>
      <PageHeading title="Activity">Persisted records, separated by source and read scope.</PageHeading>
      <section className="plain-panel activity-filters" aria-label="Activity filters">
        <label className="field-label">Mode
          <select data-testid="filter-activity-mode" value={modeFilter} onChange={event => setModeFilter(event.target.value as ActivityModeFilter)}>
            <option value="all">All sources</option><option value="practice">Practice only</option><option value="simulation">Simulation and local paper</option>
          </select>
        </label>
        <label className="field-label">Time range
          <select data-testid="filter-activity-time" value={timeFilter} onChange={event => setTimeFilter(event.target.value as typeof timeFilter)}>
            <option value="all">All dates</option><option value="24h">Last 24 hours</option><option value="7d">Last 7 days</option><option value="30d">Last 30 days</option>
          </select>
        </label>
        <label className="field-label">Strategy ID
          <input data-testid="filter-activity-strategy" value={strategyFilter} onChange={event => setStrategyFilter(event.target.value)} placeholder="Filter records on this page" />
        </label>
        <label className="field-label">Record contains
          <input data-testid="filter-activity-search" value={recordFilter} onChange={event => setRecordFilter(event.target.value)} placeholder="Instrument, state, or event" />
        </label>
        <p className="source-caption form-wide">Time, strategy and text filters apply to the currently loaded server page only. Use the cursor controls to inspect other pages.</p>
      </section>
      {showPractice && <section className="plain-panel first-panel">
        <div className="section-title-row"><div><p className="eyebrow">AUTHORITATIVE ENGINE STATE</p><h2>Latest engine record</h2></div></div>
        {engineQuery.isLoading ? <LoadingBlock lines={3} /> : engine ? <FactList facts={[
          { label: 'Engine state', value: humanizeCode(engine.state), testId: 'status-activity-engine' },
          { label: 'Reason for state', value: engine.latchReason ? humanizeCode(engine.latchReason) : 'None reported', testId: 'text-activity-reason' },
          { label: 'State revision', value: <span className="mono">{engine.generation}</span>, detail: 'Server generation', testId: 'text-activity-generation' },
          { label: 'Last reconciled', value: engine.lastReconciledAt ? formatTimestamp(engine.lastReconciledAt) : 'Never reported', testId: 'text-activity-reconciled-at' },
        ]} /> : <QueryNotice title="Engine record unavailable" detail="The latest engine state could not be read." onRetry={() => void engineQuery.refetch()} />}
        <Link href="/controls" className="panel-link">Open controls <ArrowRight size={16} aria-hidden="true" /></Link>
      </section>}

      {showPractice && <section className="plain-panel activity-browser">
        <div className="section-title-row"><div><p className="eyebrow">SOURCE FILTER</p><h2>Persisted history</h2></div><Filter size={18} /></div>
        <label className="field-label">Record collection
          <select data-testid="filter-activity-category" value={category} onChange={event => setCategoryAndReset(event.target.value as CategoryId)}>
            {CATEGORIES.map(item => <option value={item.id} key={item.id}>{item.label} · {item.source}</option>)}
          </select>
        </label>
        <div className="source-banner"><span>Source label</span><strong>{page?.source ?? activeCategory?.source ?? 'unavailable'}</strong><small>Mode: {page?.mode ?? 'unknown'} · Snapshot: {page?.asOf ? formatTimestamp(page.asOf) : 'unknown'}</small></div>
        {query.isLoading ? <LoadingBlock lines={4} /> : query.isError || !page ?
          <QueryNotice title={`${activeCategory?.label ?? 'History'} unavailable`} detail="The service did not provide a confirmed page. Last-known records are not presented as fresh." onRetry={() => void query.refetch()} /> :
          filteredItems.length === 0 ? <div className="empty-records"><span className="eyebrow">NO MATCHING RECORDS ON THIS PAGE</span><p>The selected source returned no records matching the current filters on this page.</p></div> :
            <div className="activity-records">{filteredItems.map((item, index) => {
              const detail = describeRecord(item, index);
              return <details className="activity-record" key={detail.id} data-testid={`activity-record-${detail.id}`}>
                <summary><span className="record-marker">{String(index + 1).padStart(2, '0')}</span><span className="record-main"><strong>{detail.title}</strong><small>{detail.subtitle}</small></span><span className="mono record-id">{detail.id}</span></summary>
                <pre>{JSON.stringify(item, null, 2)}</pre>
              </details>;
            })}</div>}
        {query.isFetching && !query.isLoading && page && <p className="freshness-note" role="status">Refresh pending · the visible page is the previously confirmed snapshot.</p>}
        {page && <div className="cursor-controls">
          <button type="button" data-testid="button-activity-previous" className="button-secondary" disabled={!histories[category]?.length || query.isFetching} onClick={() => setHistories(current => ({ ...current, [category]: (current[category] ?? []).slice(0, -1) }))}>Previous page</button>
          <span>Page {histories[category]?.length ? (histories[category]?.length ?? 0) + 1 : 1}</span>
          <button type="button" data-testid="button-activity-next" className="button-secondary" disabled={!page.nextCursor || query.isFetching} onClick={() => page.nextCursor && setHistories(current => ({ ...current, [category]: [...(current[category] ?? []), page.nextCursor as string] }))}>Next page</button>
          <button type="button" data-testid="button-activity-refresh" className="icon-button" aria-label="Refresh current history" onClick={() => void query.refetch()} disabled={query.isFetching}><RefreshCw size={16} /></button>
        </div>}
        <p className="source-caption">Bounded persisted records only. Practice records are not a complete broker statement. Cursor history is kept separately for each collection.</p>
      </section>}

      {showSimulation && <section className="plain-panel" aria-labelledby="paper-events-title">
        <p className="eyebrow">SIMULATION · LOCAL PAPER ONLY</p><h2 id="paper-events-title">Paper replay records</h2>
        <p className="source-caption">These records describe local replay from historical research. They do not represent OANDA Practice activity or observed liquidity.</p>
        {paperPortfolios.isLoading ? <LoadingBlock lines={2} /> : paperPortfolios.isError ? <QueryNotice title="Paper portfolio registry unavailable" detail="Local paper portfolios could not be listed." onRetry={() => void paperPortfolios.refetch()} /> :
          !paperPortfolios.data?.items.length ? <p>No local paper portfolios have been reported.</p> : <>
            <label className="field-label">Local paper portfolio<select data-testid="select-activity-paper-portfolio" value={currentPortfolio?.portfolioId ?? ''} onChange={event => { setPortfolioId(event.target.value); setPaperEventPages([]); setPaperAuditPages([]); }}>
              {paperPortfolios.data.items.map(portfolio => <option key={portfolio.portfolioId} value={portfolio.portfolioId}>{portfolio.name} · {portfolio.state}</option>)}
            </select></label>
            <div className="feed-toggle" role="group" aria-label="Paper record type">
              <button type="button" data-testid="button-paper-events" aria-pressed={paperFeed === 'events'} onClick={() => setPaperFeed('events')}>Replay events</button>
              <button type="button" data-testid="button-paper-audit" aria-pressed={paperFeed === 'audit'} onClick={() => setPaperFeed('audit')}>Lifecycle audit</button>
            </div>
            {paperFeed === 'events' ? (paperEvents.isLoading ? <LoadingBlock lines={3} /> : paperEvents.isError || !paperEvents.data ?
              <QueryNotice title="Replay events unavailable" detail="Local replay events could not be confirmed." onRetry={() => void paperEvents.refetch()} /> :
              <><div className="source-banner"><strong>{paperEvents.data.source}</strong><small>Mode: {paperEvents.data.mode} · portfolio: {paperEvents.data.portfolioId}</small></div>
                 {!paperEventItems.length ? <p>No replay events match this page&apos;s filters.</p> : paperEventItems.map(item => <details className="activity-record" key={item.eventId} data-testid={`paper-event-${item.eventId}`}><summary><span className="record-marker">{String(item.sequence).padStart(3, '0')}</span><span className="record-main"><strong>{humanizeCode(item.eventType)}</strong><small>{item.instrument ?? 'Instrument unknown'} · {formatTimestamp(item.observedAt)}</small></span><span className="mono record-id">{item.riskDecision ?? 'No decision'}</span></summary><pre>{JSON.stringify(item, null, 2)}</pre></details>)}
                 <div className="cursor-controls"><button type="button" data-testid="button-paper-events-newer" className="button-secondary" disabled={!paperEventPages.length} onClick={() => setPaperEventPages(value => value.slice(0, -1))}>Newer page</button><span>Sequence cursor</span><button type="button" data-testid="button-paper-events-older" className="button-secondary" disabled={!paperEvents.data.nextBeforeSequence} onClick={() => paperEvents.data?.nextBeforeSequence && setPaperEventPages(value => [...value, paperEvents.data!.nextBeforeSequence!])}>Older page</button></div>
              </>) : (paperAudit.isLoading ? <LoadingBlock lines={3} /> : paperAudit.isError || !paperAudit.data ?
              <QueryNotice title="Paper audit unavailable" detail="Local paper lifecycle audit could not be confirmed." onRetry={() => void paperAudit.refetch()} /> :
              <><div className="source-banner"><strong>{paperAudit.data.source}</strong><small>Mode: {paperAudit.data.mode} · as of {formatTimestamp(paperAudit.data.asOf)}</small></div>
                 {!paperAuditItems.length ? <p>No lifecycle audit records match this page&apos;s filters.</p> : paperAuditItems.map(item => <details className="activity-record" key={item.auditId} data-testid={`paper-audit-${item.auditId}`}><summary><span className="record-marker">{String(item.generation).padStart(3, '0')}</span><span className="record-main"><strong>{humanizeCode(item.eventType)}</strong><small>{formatTimestamp(item.createdAt)}</small></span><span className="mono record-id">{item.requestId}</span></summary><pre>{JSON.stringify(item, null, 2)}</pre></details>)}
                  <div className="cursor-controls"><button type="button" data-testid="button-paper-audit-previous" className="button-secondary" disabled={!paperAuditPages.length} onClick={() => setPaperAuditPages(value => value.slice(0, -1))}>Previous page</button><span>Cursor page</span><button type="button" data-testid="button-paper-audit-next" className="button-secondary" disabled={!paperAudit.data.nextCursor} onClick={() => { const cursor = paperAudit.data?.nextCursor; if (cursor) setPaperAuditPages(value => [...value, cursor]); }}>Next page</button></div>
              </>)}
          </>}
      </section>}
    </>
  );
}

export default function ActivityPage() {
  return <WorkspaceShell title="Activity"><ActivityContent /></WorkspaceShell>;
}
