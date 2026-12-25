import { useState, type ChangeEvent, type FormEvent } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  getGetResearchExportQueryKey, getGetResearchJobQueryKey, getGetResearchReportQueryKey,
  getGetPaperPortfolioQueryKey, getListPaperPortfoliosQueryKey, getListDatasetsQueryKey, getListResearchJobsQueryKey,
  getListRiskPoliciesQueryKey, getListStrategiesQueryKey,
  useCancelResearchJob, useCreatePaperPortfolio, useCreateResearchJob, useFreezeResearchExperiment, useGetResearchExport,
  useGetResearchReport, useListDatasets, useListPaperPortfolios, useListResearchJobs, useListRiskPolicies, useListStrategies,
  usePausePaperPortfolio, useStartPaperPortfolio,
  type ResearchJobCreate,
} from '@workspace/api-client-react';
import { ArrowDownToLine, Database, FlaskConical, LockKeyhole, RefreshCw } from 'lucide-react';
import { WorkspaceShell } from '@/components/workspace-shell';
import { LoadingBlock, PageHeading, QueryNotice } from '@/components/workspace-ui';
import { formatTimestamp, humanizeCode } from '@/lib/engine-format';

type ResearchForm = {
  datasetHash: string; strategyVersionId: string; riskPolicyVersionId: string; startingBalance: string; gapStressPriceBuffer: string;
  instrumentName: string; instrumentType: string; displayName: string; pipLocation: string; displayPrecision: string;
  tradeUnitsPrecision: string; minimumTradeSize: string; marginRate: string; maximumOrderUnits: string; maximumPositionSize: string;
  accountCurrency: string; quoteToAccountRate: string; commissionPerUnit: string; slippagePrice: string;
  financingPerUnitPerBar: string; conversionStressFactor: string; maximumConversionAgeSeconds: string; assumptionLabel: string;
};
const EMPTY_FORM: ResearchForm = {
  datasetHash: '', strategyVersionId: '', riskPolicyVersionId: '', startingBalance: '', gapStressPriceBuffer: '',
  instrumentName: '', instrumentType: '', displayName: '', pipLocation: '', displayPrecision: '', tradeUnitsPrecision: '',
  minimumTradeSize: '', marginRate: '', maximumOrderUnits: '', maximumPositionSize: '', accountCurrency: '',
  quoteToAccountRate: '', commissionPerUnit: '', slippagePrice: '', financingPerUnitPerBar: '',
  conversionStressFactor: '', maximumConversionAgeSeconds: '', assumptionLabel: '',
};
const EXPORT_KINDS = ['manifest', 'metrics', 'trades', 'equity', 'csv'] as const;

function ResearchWorkspace() {
  const client = useQueryClient();
  const datasets = useListDatasets({ limit: 50 }, { query: { queryKey: getListDatasetsQueryKey({ limit: 50 }), retry: false } });
  const strategies = useListStrategies({ limit: 50 }, { query: { queryKey: getListStrategiesQueryKey({ limit: 50 }), retry: false } });
  const policies = useListRiskPolicies({ limit: 50 }, { query: { queryKey: getListRiskPoliciesQueryKey({ limit: 50 }), retry: false } });
  const jobs = useListResearchJobs({ limit: 30 }, { query: { queryKey: getListResearchJobsQueryKey({ limit: 30 }), refetchInterval: 7000, retry: false } });
  const paperPortfolios = useListPaperPortfolios({ limit: 30 }, { query: { queryKey: getListPaperPortfoliosQueryKey({ limit: 30 }), refetchInterval: 10000, retry: false } });
  const createJob = useCreateResearchJob();
  const createPortfolio = useCreatePaperPortfolio();
  const startPortfolio = useStartPaperPortfolio();
  const pausePortfolio = usePausePaperPortfolio();
  const cancelJob = useCancelResearchJob();
  const freeze = useFreezeResearchExperiment();
  const [form, setForm] = useState(EMPTY_FORM);
  const [selectedJob, setSelectedJob] = useState('');
  const [reportIdOverride, setReportIdOverride] = useState('');
  const [exportKind, setExportKind] = useState<(typeof EXPORT_KINDS)[number]>('manifest');
  const [exportRequested, setExportRequested] = useState(false);
  const [portfolioName, setPortfolioName] = useState('');
  const [windowName, setWindowName] = useState('');
  const [scenarioName, setScenarioName] = useState('');
  const [feedback, setFeedback] = useState('');
  const jobsData = jobs.isError ? undefined : jobs.data;
  const selected = jobsData?.items.find(job => job.jobId === selectedJob) ?? jobsData?.items[0];
  const reportId = selected?.reportId ?? reportIdOverride;
  const reportQuery = useGetResearchReport(reportId, { query: { enabled: !!reportId, queryKey: getGetResearchReportQueryKey(reportId), retry: false } });
  const exportQuery = useGetResearchExport(exportKind, reportId, { query: { enabled: exportRequested && !!reportId, queryKey: getGetResearchExportQueryKey(exportKind, reportId), retry: false } });

  const setValue = (key: keyof ResearchForm) => (event: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm(value => ({ ...value, [key]: event.target.value }));
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setFeedback('');
    const numberOrString = (value: string): number | string => value.trim() ? value : '';
    const payload: ResearchJobCreate = {
      datasetHash: form.datasetHash, strategyVersionId: form.strategyVersionId, riskPolicyVersionId: form.riskPolicyVersionId,
      startingBalance: numberOrString(form.startingBalance), gapStressPriceBuffer: numberOrString(form.gapStressPriceBuffer),
      instrumentSpec: {
        name: form.instrumentName, type: form.instrumentType, displayName: form.displayName,
        pipLocation: Number(form.pipLocation), displayPrecision: Number(form.displayPrecision),
        tradeUnitsPrecision: Number(form.tradeUnitsPrecision), minimumTradeSize: numberOrString(form.minimumTradeSize),
        marginRate: numberOrString(form.marginRate),
        ...(form.maximumOrderUnits ? { maximumOrderUnits: form.maximumOrderUnits } : {}),
        ...(form.maximumPositionSize ? { maximumPositionSize: form.maximumPositionSize } : {}),
      },
      simulationCosts: {
        account_currency: form.accountCurrency, commission_per_unit: numberOrString(form.commissionPerUnit),
        slippage_price: numberOrString(form.slippagePrice), financing_per_unit_per_bar: numberOrString(form.financingPerUnitPerBar),
        assumption_label: form.assumptionLabel,
        ...(form.quoteToAccountRate ? { quote_to_account_rate: form.quoteToAccountRate } : {}),
        ...(form.conversionStressFactor ? { conversion_stress_factor: form.conversionStressFactor } : {}),
        ...(form.maximumConversionAgeSeconds ? { maximum_conversion_age_seconds: Number(form.maximumConversionAgeSeconds) } : {}),
      },
    };
    try {
      const accepted = await createJob.mutateAsync({ data: payload });
      setSelectedJob(accepted.jobId);
      await client.invalidateQueries({ queryKey: getListResearchJobsQueryKey({ limit: 30 }) });
      setFeedback(`Server accepted job ${accepted.jobId}. State: ${accepted.state}.`);
    } catch {
      setFeedback('The job request was not confirmed. No successful run is assumed; refresh the job list before retrying.');
    }
  };
  const runCancel = async (jobId: string) => {
    setFeedback('');
    try {
      const result = await cancelJob.mutateAsync({ jobId });
      await client.invalidateQueries({ queryKey: getListResearchJobsQueryKey({ limit: 30 }) });
      await client.invalidateQueries({ queryKey: getGetResearchJobQueryKey(jobId) });
      setFeedback(`Cancellation response: ${result.state}${result.cancelRequested ? ' · cancellation requested' : ''}.`);
    } catch {
      setFeedback('Cancellation outcome is unconfirmed. Review the refreshed job state before repeating.');
    }
  };
  const runFreeze = async (experimentId: string) => {
    if (!selected) return;
    try {
      const result = await freeze.mutateAsync({ experimentId, data: { expectedVersion: selected.experimentVersion } });
      await client.invalidateQueries({ queryKey: getListResearchJobsQueryKey({ limit: 30 }) });
      setFeedback(`Server experiment state: ${result.state}, version ${result.version}.`);
    } catch {
      setFeedback('Freeze was not confirmed. Refresh the job list to check the current server version and state.');
    }
  };
  const downloadExport = () => {
    if (!exportQuery.data) return;
    const blob = new Blob([exportQuery.data.content], { type: exportQuery.data.contentType });
    const href = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = href;
    anchor.download = `${exportQuery.data.exportId}.${exportKind === 'csv' ? 'csv' : 'txt'}`;
    anchor.click();
    URL.revokeObjectURL(href);
  };
  const refreshPaper = async (portfolioId?: string) => {
    await client.invalidateQueries({ queryKey: getListPaperPortfoliosQueryKey({ limit: 30 }) });
    if (portfolioId) await client.invalidateQueries({ queryKey: getGetPaperPortfolioQueryKey(portfolioId) });
  };
  const submitPaper = async (event: FormEvent) => {
    event.preventDefault();
    if (!reportQuery.data) return;
    try {
      const created = await createPortfolio.mutateAsync({ data: {
        name: portfolioName, reportId: reportQuery.data.reportId, windowName, scenarioName,
      } });
      await refreshPaper(created.portfolioId);
      setFeedback(`Local paper portfolio created: ${created.portfolioId}. Source: ${created.source}.`);
    } catch {
      setFeedback('Portfolio creation was not confirmed. Refresh the local-paper list before retrying.');
    }
  };
  const runPaperAction = async (action: 'start' | 'pause', portfolioId: string) => {
    try {
      const result = action === 'start'
        ? await startPortfolio.mutateAsync({ portfolioId })
        : await pausePortfolio.mutateAsync({ portfolioId });
      await refreshPaper(portfolioId);
      setFeedback(`Local paper state: ${result.state}. Source: ${result.source}.`);
    } catch {
      setFeedback(`Local paper ${action} was not confirmed. Check its server state before retrying.`);
    }
  };
  const input = (key: keyof ResearchForm, label: string, required = true, type = 'text') => (
    <label className="field-label" key={key}>{label}<input data-testid={`input-research-${key}`} type={type} required={required} value={form[key]} onChange={setValue(key)} /></label>
  );

  return (
    <>
      <PageHeading title="Research">Historical study, kept apart from Practice activity.</PageHeading>
      <section className="research-intro">
        <span className="research-stamp"><FlaskConical size={18} /> HISTORICAL ONLY</span>
        <p>Use registered data and explicitly entered assumptions. A completed simulation is not a forecast, a broker statement, or proof of future liquidity.</p>
      </section>

      <section className="plain-panel" aria-labelledby="dataset-title">
        <div className="section-title-row"><div><p className="eyebrow">SOURCE REGISTRY</p><h2 id="dataset-title">Dataset provenance</h2></div><Database size={19} /></div>
        {datasets.isLoading ? <LoadingBlock lines={3} /> : datasets.isError ? <QueryNotice title="Dataset registry unavailable" detail="Historical datasets could not be listed." onRetry={() => void datasets.refetch()} /> :
          !datasets.data?.items.length ? <p>No registered historical datasets were reported.</p> :
            <div className="dataset-table" role="list">{datasets.data.items.map(item => <label key={item.datasetHash} className="dataset-row" role="listitem">
              <input data-testid={`radio-dataset-${item.datasetHash}`} type="radio" name="dataset" value={item.datasetHash} checked={form.datasetHash === item.datasetHash} onChange={setValue('datasetHash')} />
              <span><strong>{item.instrument} · {item.granularity}</strong><small>{item.candleCount.toLocaleString()} candles · {item.startTime ? formatTimestamp(item.startTime) : 'Start unknown'} — {item.endTime ? formatTimestamp(item.endTime) : 'End unknown'}</small></span>
              <span className="dataset-quality">{humanizeCode(item.qualityStatus)}</span>
              <small className="mono">{item.datasetHash.slice(0, 14)}…</small>
              {item.qualityFlags.length > 0 && <small className="dataset-flags">Quality notes: {item.qualityFlags.map(humanizeCode).join(' · ')}</small>}
            </label>)}</div>}
        <p className="source-caption">Source: {datasets.data?.source ?? 'dataset_registry unavailable'} · Snapshot {datasets.data?.asOf ? formatTimestamp(datasets.data.asOf) : 'unknown'}</p>
      </section>

      <section className="plain-panel" aria-labelledby="setup-title">
        <div className="section-title-row"><div><p className="eyebrow">DECLARED INPUTS</p><h2 id="setup-title">Build a research request</h2></div><LockKeyhole size={19} /></div>
        {strategies.isError && <QueryNotice title="Strategy registry unavailable" detail="Strategy versions cannot be selected until the service is reachable." onRetry={() => void strategies.refetch()} />}
        {policies.isError && <QueryNotice title="Risk policy registry unavailable" detail="Policy versions cannot be selected until the service is reachable." onRetry={() => void policies.refetch()} />}
        <form className="research-form" onSubmit={submit}>
          <label className="field-label">Strategy version<select data-testid="select-research-strategy" required value={form.strategyVersionId} onChange={setValue('strategyVersionId')}><option value="">Select registered version</option>{strategies.data?.items.map(item => <option key={item.id} value={item.id}>{item.strategyId} · {item.semanticVersion}{item.approved ? '' : ' · unapproved'}</option>)}</select></label>
          <label className="field-label">Risk policy version<select data-testid="select-research-policy" required value={form.riskPolicyVersionId} onChange={setValue('riskPolicyVersionId')}><option value="">Select registered policy</option>{policies.data?.items.map(item => <option key={item.id} value={item.id}>{item.policyId} · {item.semanticVersion}{item.approved ? '' : ' · unapproved'}</option>)}</select></label>
          {input('startingBalance', 'Starting balance (declared)', true, 'number')}
          {input('gapStressPriceBuffer', 'Gap-stress price buffer (declared)', true, 'number')}
          <h3 className="form-section-title">Instrument specification</h3>
          {input('instrumentName', 'Instrument identifier')}
          {input('instrumentType', 'Instrument type')}
          {input('displayName', 'Display name')}
          {input('pipLocation', 'Pip location', true, 'number')}
          {input('displayPrecision', 'Display precision', true, 'number')}
          {input('tradeUnitsPrecision', 'Trade units precision', true, 'number')}
          {input('minimumTradeSize', 'Minimum trade size', true, 'number')}
          {input('marginRate', 'Margin rate', true, 'number')}
          {input('maximumOrderUnits', 'Maximum order units (optional)', false, 'number')}
          {input('maximumPositionSize', 'Maximum position size (optional)', false, 'number')}
          <h3 className="form-section-title">Cost and uncertainty assumptions</h3>
          {input('accountCurrency', 'Account currency')}
          {input('commissionPerUnit', 'Commission per unit', true, 'number')}
          {input('slippagePrice', 'Slippage price', true, 'number')}
          {input('financingPerUnitPerBar', 'Financing per unit per bar', true, 'number')}
          {input('quoteToAccountRate', 'Quote-to-account rate (optional)', false, 'number')}
          {input('conversionStressFactor', 'Conversion stress factor (optional)', false, 'number')}
          {input('maximumConversionAgeSeconds', 'Maximum conversion age seconds (optional)', false, 'number')}
          {input('assumptionLabel', 'Assumption label')}
          <p className="form-wide source-caption">No market data, cost assumptions, balance, or liquidity are pre-filled. Only values you enter are sent as declared simulation inputs.</p>
          <button data-testid="button-submit-research" type="submit" className="button-primary form-wide" disabled={createJob.isPending || datasets.isLoading || strategies.isLoading || policies.isLoading || !datasets.data?.items.length || !strategies.data?.items.length || !policies.data?.items.length}>
            {createJob.isPending ? 'Submitting request…' : 'Submit historical job'}
          </button>
        </form>
      </section>

      <section className="plain-panel" aria-labelledby="jobs-title">
        <div className="section-title-row"><div><p className="eyebrow">PERSISTED SERVICE STATE</p><h2 id="jobs-title">Research jobs</h2></div><button data-testid="button-refresh-research-jobs" className="icon-button" type="button" aria-label="Refresh jobs" onClick={() => void jobs.refetch()} disabled={jobs.isFetching}><RefreshCw size={17} /></button></div>
        {jobs.isLoading ? <LoadingBlock lines={3} /> : jobs.isError ? <QueryNotice title="Job history unavailable" detail="No current job state can be verified." onRetry={() => void jobs.refetch()} /> :
          !jobs.data?.items.length ? <p>No persisted research jobs were reported.</p> :
            <div className="job-list">{jobs.data.items.map(job => <article className={`job-row ${selectedJob === job.jobId ? 'job-selected' : ''}`} key={job.jobId}>
              <div className="job-meta"><div><strong>{humanizeCode(job.stage)}</strong><small className="mono">{job.jobId}</small></div><span className={`job-state state-${job.state}`}>{job.state}</span></div>
              <div className="job-progress" role="progressbar" aria-label={`Job progress ${job.progress}%`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={job.progress}><span style={{ transform: `scaleX(${job.progress / 100})` }} /></div>
              <small>{job.progress}% · Updated {formatTimestamp(job.updatedAt)} · source: research_jobs</small>
              <div className="job-actions"><button type="button" data-testid={`button-select-job-${job.jobId}`} className="text-button" onClick={() => setSelectedJob(job.jobId)}>Select</button>
                {['queued', 'running'].includes(job.state) && <button type="button" data-testid={`button-cancel-job-${job.jobId}`} className="text-button" disabled={cancelJob.isPending} onClick={() => void runCancel(job.jobId)}>{cancelJob.isPending ? 'Requesting…' : 'Request cancel'}</button>}</div>
            </article>)}</div>}
        <p className="source-caption">Source: {jobs.data?.source ?? 'research_jobs unavailable'} · Snapshot {jobs.data?.asOf ? formatTimestamp(jobs.data.asOf) : 'unknown'} · Refreshes periodically.</p>
        {jobs.isFetching && !jobs.isLoading && <p className="freshness-note" role="status">Job refresh pending · listed states are the previous confirmed page.</p>}
        {selected && <div className="freeze-box">
          <p><strong>Experiment</strong> <span className="mono">{selected.experimentId}</span> · server version {selected.experimentVersion}</p>
          <button type="button" data-testid="button-freeze-experiment" className="button-secondary" disabled={freeze.isPending} onClick={() => void runFreeze(selected.experimentId)}>{freeze.isPending ? 'Freezing…' : 'Freeze this version'}</button>
          {selected.errorCode && <p className="source-caption">Server error code: {humanizeCode(selected.errorCode)}</p>}
          <p className="source-caption">Freeze uses the experiment version returned by the server. A conflict requires a fresh job read.</p>
        </div>}
      </section>

      {(feedback || createJob.isError || cancelJob.isError || freeze.isError) && <p className="mutation-message" role="status">{feedback || 'A request was not confirmed; check current server state.'}</p>}

      <section className="plain-panel" aria-labelledby="report-title">
        <p className="eyebrow">SEALED OUTPUT · SERVER-ISSUED IDENTIFIER</p><h2 id="report-title">Report and exports</h2>
        <p>A report is loaded from the selected job when the server publishes its report ID. An authorized report ID can also be entered directly.</p>
        <div className="report-tools">
          <label className="field-label">Report ID override<input data-testid="input-report-id-override" value={reportIdOverride} onChange={event => { setReportIdOverride(event.target.value); setExportRequested(false); }} /></label>
          <button type="button" data-testid="button-load-report" className="button-secondary" disabled={!reportId || reportQuery.isFetching} onClick={() => void reportQuery.refetch()}>{reportQuery.isFetching ? 'Checking…' : 'Load report'}</button>
        </div>
        {selected && <p className="source-caption">Selected job report ID: {selected.reportId ?? 'Not published'}</p>}
        {reportQuery.isError && <QueryNotice title="Report unavailable" detail="The service did not return this report. Sealed results and metrics remain unknown." onRetry={() => void reportQuery.refetch()} />}
          {reportQuery.data && <div className="report-card" data-testid="report-card">
          <div className="job-meta"><strong>Seal: {reportQuery.data.sealState}</strong><small>Created {formatTimestamp(reportQuery.data.createdAt)}</small></div>
          <p className="source-caption">Report {reportQuery.data.reportId} · job {reportQuery.data.jobId} · manifest {reportQuery.data.manifestHash} · artifact {reportQuery.data.artifactHash}</p>
          <dl className="metric-grid">{Object.entries(reportQuery.data.visibleMetrics).map(([name, value]) => <div key={name}><dt>{humanizeCode(name)}</dt><dd>{value ?? 'Unknown'}</dd></div>)}</dl>
          {!Object.keys(reportQuery.data.visibleMetrics).length && <p className="source-caption">No visible metric values were published for this report.</p>}
          <p className="source-caption">Costs and uncertainty are shown only where the sealed server report publishes them below. Missing values are not reconstructed.</p>
           <label className="field-label">Export kind<select data-testid="select-export-kind" value={exportKind} onChange={event => { setExportKind(event.target.value as (typeof EXPORT_KINDS)[number]); setExportRequested(false); }}><option value="manifest">Manifest</option><option value="metrics">Metrics</option><option value="trades">Trades</option><option value="equity">Equity</option><option value="csv">CSV</option></select></label>
           <div className="job-actions"><button type="button" data-testid="button-request-export" className="button-secondary" onClick={() => setExportRequested(true)}>Request export</button>{exportQuery.data && <button type="button" data-testid="button-download-export" className="button-secondary" onClick={downloadExport}><ArrowDownToLine size={16} /> Download {exportQuery.data.kind}</button>}</div>
          {exportQuery.isLoading && <LoadingBlock lines={2} />}
          {exportQuery.isError && <QueryNotice title="Export unavailable" detail="No export payload was returned." onRetry={() => void exportQuery.refetch()} />}
          {exportQuery.data && <p className="source-caption">{exportQuery.data.contentType} · {exportQuery.data.artifactHash} · export {exportQuery.data.exportId}</p>}
          <details className="report-json"><summary>Inspect report payload</summary><pre>{JSON.stringify(reportQuery.data.report, null, 2)}</pre></details>
        </div>}
      </section>

      <section className="plain-panel" aria-labelledby="paper-title">
        <p className="eyebrow">LOCAL PAPER · HISTORICAL REPLAY</p><h2 id="paper-title">Paper portfolios</h2>
        <p>Paper replay consumes a sealed report and remains simulation-only. It has no observed liquidity and is never a real broker account.</p>
        <form className="paper-create-form" onSubmit={submitPaper}>
          <label className="field-label">Portfolio name<input data-testid="input-paper-portfolio-name" required maxLength={64} value={portfolioName} onChange={event => setPortfolioName(event.target.value)} /></label>
          <label className="field-label">Report window name<input data-testid="input-paper-window-name" required maxLength={80} value={windowName} onChange={event => setWindowName(event.target.value)} /></label>
          <label className="field-label">Scenario name<input data-testid="input-paper-scenario-name" required maxLength={80} value={scenarioName} onChange={event => setScenarioName(event.target.value)} /></label>
          <button type="submit" data-testid="button-create-paper-portfolio" className="button-secondary form-wide" disabled={!reportQuery.data || createPortfolio.isPending}>{createPortfolio.isPending ? 'Creating local portfolio…' : reportQuery.data ? `Create from report ${reportQuery.data.reportId}` : 'Load a report to create a portfolio'}</button>
        </form>
        {paperPortfolios.isLoading ? <LoadingBlock lines={3} /> : paperPortfolios.isError ? <QueryNotice title="Local paper list unavailable" detail="Portfolio state cannot be confirmed." onRetry={() => void paperPortfolios.refetch()} /> :
          !paperPortfolios.data?.items.length ? <p>No local paper portfolios were reported.</p> :
            <div className="paper-portfolio-list">{paperPortfolios.data.items.map(portfolio => <article className="paper-portfolio" key={portfolio.portfolioId}>
              <div className="job-meta"><div><strong>{portfolio.name}</strong><small className="mono">{portfolio.portfolioId}</small></div><span className={`job-state state-${portfolio.state}`}>{portfolio.state}</span></div>
              <div className="metric-grid">
                <div><dt>Mode / source</dt><dd>{portfolio.mode} · {portfolio.source}</dd></div>
                <div><dt>Liquidity observed</dt><dd>No</dd></div>
                <div><dt>Latest balance</dt><dd>{portfolio.latestBalance ?? 'Unknown'} {portfolio.currency}</dd></div>
                <div><dt>Latest NAV</dt><dd>{portfolio.latestNav ?? 'Unknown'} {portfolio.currency}</dd></div>
                <div><dt>Replay progress</dt><dd>{portfolio.replayEventCount} events · {portfolio.replayComplete ? 'complete' : 'not complete'}</dd></div>
                <div><dt>Last mark</dt><dd>{portfolio.lastMarkAt ? formatTimestamp(portfolio.lastMarkAt) : 'Unknown'}</dd></div>
              </div>
              <div className="job-actions">
                {portfolio.state === 'paused' && <button type="button" data-testid={`button-start-paper-${portfolio.portfolioId}`} className="button-secondary" disabled={startPortfolio.isPending} onClick={() => void runPaperAction('start', portfolio.portfolioId)}>{startPortfolio.isPending ? 'Starting…' : 'Start local replay'}</button>}
                {portfolio.state === 'running' && <button type="button" data-testid={`button-pause-paper-${portfolio.portfolioId}`} className="button-secondary" disabled={pausePortfolio.isPending} onClick={() => void runPaperAction('pause', portfolio.portfolioId)}>{pausePortfolio.isPending ? 'Pausing…' : 'Pause local replay'}</button>}
              </div>
              <p className="source-caption">Dataset {portfolio.datasetHash} · strategy {portfolio.strategyVersionId} · policy {portfolio.riskPolicyVersionId} · report {portfolio.researchReportId ?? 'unknown'}</p>
            </article>)}</div>}
        <p className="source-caption">Source: {paperPortfolios.data?.source ?? 'local_paper unavailable'} · Snapshot {paperPortfolios.data?.asOf ? formatTimestamp(paperPortfolios.data.asOf) : 'unknown'}</p>
      </section>
    </>
  );
}

export default function Research() {
  return <WorkspaceShell title="Research"><ResearchWorkspace /></WorkspaceShell>;
}
