import { expect, test, type Page, type Route } from '@playwright/test';

const observedAt = new Date().toISOString();
const datasetHash = 'a'.repeat(64);
const artifactHash = 'b'.repeat(64);

const completedJob = {
  jobId: 'job-complete',
  experimentId: 'experiment-complete',
  experimentVersion: 2,
  reportId: 'report-complete',
  state: 'succeeded',
  progress: 100,
  stage: 'published',
  createdAt: observedAt,
  updatedAt: observedAt,
  cancelRequested: false,
  errorCode: null,
};

const report = {
  reportId: 'report-complete',
  jobId: 'job-complete',
  manifestHash: artifactHash,
  artifactHash,
  sealState: 'sealed',
  visibleMetrics: { 'visible.base.trade_count': '0' },
  createdAt: observedAt,
  report: {
    holdout_disclosure: 'sealed',
    manifest: { holdout_inspected: false },
    split_reports: [{ window: { name: 'visible' }, visible: true, cases: [] }],
  },
};

async function json(route: Route, body: unknown, status = 200) {
  await route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  });
}

async function installWorkspaceApi(
  page: Page,
  {
    seedPaper = false,
    mode = 'simulation',
    engineUnavailable = false,
    engineStatusFailure = false,
    engineStatusUnauthorized = false,
  }: {
    seedPaper?: boolean;
    mode?: 'simulation' | 'practice';
    engineUnavailable?: boolean;
    engineStatusFailure?: boolean;
    engineStatusUnauthorized?: boolean;
  } = {},
) {
  let authenticated = false;
  let engineState: 'armed' | 'paused' | 'fault' | 'unavailable' = engineUnavailable ? 'unavailable' : 'armed';
  let engineStatusFails = engineStatusFailure;
  let engineStatusUnauthorizedNow = engineStatusUnauthorized;
  let engineStatusOffline = false;
  let generation = 4;
  let jobs = [completedJob, {
    ...completedJob,
    jobId: 'job-queued',
    experimentId: 'experiment-queued',
    reportId: null,
    state: 'queued',
    progress: 0,
    stage: 'queued',
  }];
  let paperPortfolio: Record<string, unknown> | null = seedPaper ? {
    portfolioId: 'paper-test',
    name: 'Synthetic local paper',
    mode: 'simulation',
    source: 'backtest_report_replay',
    state: 'paused',
    currency: 'USD',
    latestBalance: null,
    latestNav: null,
    replayEventCount: 1,
    replayComplete: false,
    lastMarkAt: observedAt,
    datasetHash,
    strategyVersionId: 'strategy-version-1',
    riskPolicyVersionId: 'risk-policy-1',
    researchReportId: report.reportId,
    liquidityObserved: false,
  } : null;
  let createdJobs = 0;
  let cancelledJobs = 0;
  let freezeRequests = 0;
  let flattenPreviewRequests = 0;
  let flattenConfirmRequests = 0;
  const brokerHosts: string[] = [];
  const unmatchedApiPaths: string[] = [];

  page.on('request', request => {
    const hostname = new URL(request.url()).hostname;
    if (hostname === 'oanda.com' || hostname.endsWith('.oanda.com')) brokerHosts.push(hostname);
  });
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost') {
      await route.abort('blockedbyclient');
      return;
    }
    await route.continue();
  });
  await page.route('**/api/**', async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();

    if (path === '/api/healthz') return json(route, { status: 'ok' });
    if (path === '/api/v1/auth/setup/status') return json(route, { setupAvailable: false });
    if (path === '/api/v1/auth/me') return json(route, { authenticated, csrfToken: authenticated ? 'synthetic-csrf' : null });
    if (path === '/api/v1/auth/login' && method === 'POST') {
      authenticated = true;
      return json(route, { authenticated: true, csrfToken: 'synthetic-csrf' });
    }
    if (path === '/api/v1/auth/logout' && method === 'POST') {
      authenticated = false;
      return route.fulfill({ status: 204 });
    }
    if (path === '/api/v1/system/status') {
      return json(route, {
        mode,
        state: 'paused',
        practiceCredentialsConfigured: false,
        brokerOrderSubmissionEnabled: false,
        brokerAdapterImplemented: true,
        researchWorkerReady: false,
        paperWorkerReady: false,
        researchQueueState: 'unknown',
        researchQueueQueuedCount: 0,
        researchQueueRunningCount: 0,
        researchQueueStaleCount: 0,
        researchQueueLastProgressAt: null,
        alertsConfigured: false,
        alertMonitorState: 'unavailable',
        alertDeliveryState: 'disabled',
        alertPendingCount: 0,
        alertFailedCount: 0,
        alertLastErrorCode: null,
        alertLastAttemptAt: null,
        alertLastSuccessAt: null,
        updatedAt: observedAt,
      });
    }
    if (path === '/api/v1/engine/status') {
      if (engineStatusOffline) return route.abort('failed');
      if (engineStatusFails) {
        return json(route, {
          code: 'service_unavailable',
          message: 'Engine state cannot be verified',
          requestId: 'synthetic-request',
        }, 503);
      }
      if (engineStatusUnauthorizedNow) {
        authenticated = false;
        return json(route, {
          code: 'unauthorized',
          message: 'Authentication is required or has expired',
          requestId: 'synthetic-request',
        }, 401);
      }
      return json(route, {
        mode,
        state: engineState,
        generation,
        latchReason: engineState === 'fault' ? 'synthetic_test_fault' : null,
        reconciliationHealthy: false,
        lastReconciledAt: null,
        orderSubmissionEnabled: false,
      });
    }
    if (path === '/api/v1/health/ready') {
      return json(route, {
        ready: false,
        state: engineState,
        reasons: ['broker_submission_disabled'],
        brokerOrderSubmissionEnabled: false,
        researchWorkerReady: false,
        paperWorkerReady: false,
      });
    }
    if (path === '/api/v1/engine/account-summary') {
      return json(route, {
        available: false,
        mode,
        source: 'unavailable',
        asOf: null,
        currency: null,
        balance: null,
        nav: null,
        marginAvailable: null,
      });
    }
    if (path === '/api/v1/engine/positions') {
      return json(route, {
        mode: 'practice',
        source: 'practice',
        asOf: observedAt,
        items: mode === 'practice' ? [{
          id: 'position-test',
          instrument: 'EUR_USD',
          signedUnits: '100',
          entryPrice: '1.10000',
          observedAt,
        }] : [],
        nextCursor: null,
      });
    }
    if (path === '/api/v1/datasets') {
      return json(route, {
        mode: 'simulation',
        source: 'dataset_registry',
        asOf: observedAt,
        items: [{
          datasetHash,
          instrument: 'EUR_USD',
          granularity: 'H1',
          candleCount: 120,
          startTime: observedAt,
          endTime: observedAt,
          qualityStatus: 'complete',
          qualityFlags: [],
        }],
        nextCursor: null,
      });
    }
    if (path === '/api/v1/strategies') {
      return json(route, {
        mode: 'simulation',
        source: 'strategy_versions',
        asOf: observedAt,
        items: [{ id: 'strategy-version-1', strategyId: 'no_trade', semanticVersion: '1.0.0', approved: true }],
        nextCursor: null,
      });
    }
    if (path === '/api/v1/risk-policies') {
      return json(route, {
        mode: 'simulation',
        source: 'risk_policy_versions',
        asOf: observedAt,
        items: [{ id: 'risk-policy-1', policyId: 'baseline', semanticVersion: '1.0.0', approved: true }],
        nextCursor: null,
      });
    }
    if (path === '/api/v1/research/jobs' && method === 'GET') {
      return json(route, { mode: 'simulation', source: 'research_jobs', asOf: observedAt, items: jobs, nextCursor: null });
    }
    if (path === '/api/v1/research/jobs' && method === 'POST') {
      createdJobs += 1;
      const job = {
        jobId: 'job-created',
        experimentId: 'experiment-created',
        experimentVersion: 1,
        reportId: null,
        state: 'queued',
        progress: 0,
        stage: 'queued',
        createdAt: observedAt,
        updatedAt: observedAt,
        cancelRequested: false,
        errorCode: null,
      };
      jobs = [job, ...jobs.filter(item => item.jobId !== job.jobId)];
      return json(route, job, 202);
    }
    if (path === '/api/v1/research/jobs/job-created/cancel' && method === 'POST') {
      cancelledJobs += 1;
      const job = jobs.find(item => item.jobId === 'job-created');
      if (job) job.state = 'cancelled';
      return json(route, job ?? { ...completedJob, jobId: 'job-created', state: 'cancelled' }, 202);
    }
    if (path === '/api/v1/research/experiments/experiment-complete/freeze' && method === 'POST') {
      freezeRequests += 1;
      return json(route, {
        experimentId: 'experiment-complete',
        state: 'frozen',
        version: 3,
        trialCount: 1,
        frozenAt: observedAt,
        holdoutReleasedAt: null,
      });
    }
    if (path === '/api/v1/research/reports/report-complete') return json(route, report);
    if (path === '/api/v1/exports/manifest/report-complete') {
      return json(route, {
        exportId: 'export-test',
        kind: 'manifest',
        contentType: 'application/json',
        artifactHash,
        createdAt: observedAt,
        content: JSON.stringify({ holdout_inspected: false, source: 'synthetic_fixture' }),
      });
    }
    if (path === '/api/v1/paper/portfolios' && method === 'GET') {
      return json(route, {
        mode: 'simulation',
        source: 'local_paper',
        asOf: observedAt,
        items: paperPortfolio ? [paperPortfolio] : [],
        nextCursor: null,
      });
    }
    if (path === '/api/v1/paper/portfolios' && method === 'POST') {
      paperPortfolio = {
        portfolioId: 'paper-test',
        name: 'Synthetic local paper',
        mode: 'simulation',
        source: 'backtest_report_replay',
        state: 'paused',
        currency: 'USD',
        latestBalance: null,
        latestNav: null,
        replayEventCount: 0,
        replayComplete: false,
        lastMarkAt: null,
        datasetHash,
        strategyVersionId: 'strategy-version-1',
        riskPolicyVersionId: 'risk-policy-1',
        researchReportId: report.reportId,
        liquidityObserved: false,
      };
      return json(route, paperPortfolio, 201);
    }
    if (path === '/api/v1/paper/portfolios/paper-test/start' && method === 'POST') {
      if (paperPortfolio) paperPortfolio.state = 'running';
      return json(route, { ...paperPortfolio, source: 'local_paper', state: 'running' });
    }
    if (path === '/api/v1/paper/portfolios/paper-test/pause' && method === 'POST') {
      if (paperPortfolio) paperPortfolio.state = 'paused';
      return json(route, { ...paperPortfolio, source: 'local_paper', state: 'paused' });
    }
    if (path === '/api/v1/paper/portfolios/paper-test/events') {
      return json(route, {
        mode: 'simulation',
        source: 'local_paper',
        portfolioId: 'paper-test',
        items: [{
          eventId: 'paper-event-1',
          sequence: 1,
          mode: 'simulation',
          source: 'backtest_report_replay',
          liquidityObserved: false,
          eventType: 'mark',
          decisionId: null,
          riskDecision: null,
          riskReasonCodes: [],
          instrument: 'EUR_USD',
          signedUnits: null,
          price: null,
          fee: null,
          financing: null,
          currency: 'USD',
          observedAt,
          payloadHash: artifactHash,
        }],
        nextBeforeSequence: null,
      });
    }
    if (path === '/api/v1/paper/portfolios/paper-test/audit') {
      return json(route, {
        mode: 'simulation',
        source: 'local_paper',
        asOf: observedAt,
        items: [{
          auditId: 'paper-audit-1',
          portfolioId: 'paper-test',
          eventType: 'state_changed',
          requestId: 'request-test',
          generation: 1,
          createdAt: observedAt,
          actor: 'owner',
        }],
        nextCursor: null,
      });
    }
    if (path === '/api/v1/engine/orders') {
      const nextPage = url.searchParams.get('cursor') === 'orders-next';
      const items = nextPage
        ? [{ id: 'order-page-2', instrument: 'GBP_USD', state: 'cancelled', createdAt: observedAt }]
        : [{ id: 'order-page-1', instrument: 'EUR_USD', state: 'rejected', createdAt: observedAt }];
      return json(route, { mode: 'practice', source: 'practice', asOf: observedAt, items, nextCursor: nextPage ? null : 'orders-next' });
    }
    if (path === '/api/v1/engine/activity' || path === '/api/v1/engine/audit') {
      return json(route, { mode: 'practice', source: 'practice', asOf: observedAt, items: [], nextCursor: null });
    }
    if (path === '/api/v1/engine/flatten/preview' && method === 'POST') {
      flattenPreviewRequests += 1;
      return json(route, {
        id: `${flattenPreviewRequests.toString().padStart(8, '0')}-0000-4000-8000-000000000001`,
        action: 'flatten',
        state: 'previewed',
        targets: [{ kind: 'close_trade', targetId: 'trade-test', signedUnits: '100' }],
        confirmation: 'CONFIRM FLATTEN abcdef1234',
        expiresAt: new Date(Date.now() + (flattenPreviewRequests === 1 ? 2000 : 60_000)).toISOString(),
        mockOnly: true,
      });
    }
    if (path === '/api/v1/engine/flatten/confirm' && method === 'POST') {
      flattenConfirmRequests += 1;
      return json(route, {
        id: '00000002-0000-4000-8000-000000000001',
        action: 'flatten',
        state: 'completed',
        targets: [{ kind: 'close_trade', targetId: 'trade-test', signedUnits: '100' }],
        confirmation: 'CONFIRM FLATTEN abcdef1234',
        expiresAt: new Date(Date.now() + 60_000).toISOString(),
        mockOnly: true,
      });
    }
    if (path.startsWith('/api/v1/engine/')) {
      if (path === '/api/v1/engine/pause' && method === 'POST') engineState = 'paused';
      else if (path === '/api/v1/engine/emergency-stop' && method === 'POST') engineState = 'fault';
      else if (path === '/api/v1/engine/reset-fault' && method === 'POST') engineState = 'paused';
      if (['/api/v1/engine/pause', '/api/v1/engine/emergency-stop', '/api/v1/engine/reset-fault'].includes(path)) {
        generation += 1;
        return json(route, {
          mode,
          state: engineState,
          generation,
          latchReason: engineState === 'fault' ? 'synthetic_test_fault' : null,
          reconciliationHealthy: false,
          lastReconciledAt: null,
          orderSubmissionEnabled: false,
        });
      }
      const empty = { mode: 'practice', source: 'practice', asOf: observedAt, items: [], nextCursor: null };
      return json(route, empty);
    }

    unmatchedApiPaths.push(`${method} ${path}`);
    return json(route, { code: 'not_found', message: 'Not found', requestId: 'synthetic-request' }, 404);
  });

  return {
    get createdJobs() { return createdJobs; },
    get cancelledJobs() { return cancelledJobs; },
    get freezeRequests() { return freezeRequests; },
    get flattenPreviewRequests() { return flattenPreviewRequests; },
    get flattenConfirmRequests() { return flattenConfirmRequests; },
    get brokerHosts() { return brokerHosts; },
    get unmatchedApiPaths() { return unmatchedApiPaths; },
    setEngineStatusFailure(fails: boolean) { engineStatusFails = fails; },
    setEngineStatusUnauthorized(unauthorized: boolean) { engineStatusUnauthorizedNow = unauthorized; },
    setEngineStatusOffline(offline: boolean) { engineStatusOffline = offline; },
  };
}

async function signIn(page: Page) {
  await page.goto('/sign-in');
  await page.getByTestId('input-password').fill('SYNTHETIC-S7-OWNER-PASSWORD');
  await page.getByTestId('button-submit-login').click();
  await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible();
}

test('authenticated dashboard stays source-led and fits the required viewports', async ({ page }) => {
  const api = await installWorkspaceApi(page);
  await page.setViewportSize({ width: 1280, height: 800 });
  await signIn(page);

  await expect(page.getByTestId('text-overview-mode')).toHaveText('SIMULATION');
  await expect(page.getByTestId('status-config-research-worker')).toHaveText('Unavailable');
  await expect(page.getByTestId('status-config-paper-worker')).toHaveText('Unavailable');
  await expect(page.getByTestId('status-config-alerts')).toHaveText('Not configured');
  await expect(page.getByTestId('status-config-alert-monitor')).toHaveText('Unavailable');
  await expect(page.getByTestId('status-config-alert-delivery')).toContainText('Disabled');
  await expect(page.getByText('0 pending · 0 failed')).toBeVisible();
  await expect(page.getByTestId('status-config-alert-error')).toHaveText('None reported');
  await expect(page.getByText('No account summary is available in the current mode.')).toBeVisible();
  await expect(page.getByTestId('account-balance')).toHaveCount(0);
  await expect(page.getByTestId('account-nav')).toHaveCount(0);
  await expect(page.getByText('Risk utilization')).toBeVisible();
  await expect(page.getByText('Unknown', { exact: true }).first()).toBeVisible();

  await page.evaluate(() => document.activeElement instanceof HTMLElement && document.activeElement.blur());
  await page.keyboard.press('Tab');
  await expect(page.getByTestId('link-skip-content')).toBeFocused();

  for (const viewport of [
    { width: 320, height: 568 },
    { width: 390, height: 844 },
    { width: 430, height: 932 },
    { width: 1280, height: 800 },
  ]) {
    await page.setViewportSize(viewport);
    for (const [path, heading] of [
      ['/dashboard', 'Overview'],
      ['/research', 'Research'],
      ['/activity', 'Activity'],
      ['/controls', 'Controls'],
    ]) {
      await page.goto(path);
      await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible();
      if (path === '/research') await expect(page.getByTestId('button-submit-research')).toBeVisible();
      if (path === '/activity') await expect(page.getByTestId('filter-activity-mode')).toBeVisible();
      if (path === '/controls') {
        await expect(page.getByTestId('button-pause')).toBeVisible();
        await expect(page.getByTestId('panel-mock-flatten')).toHaveCount(0);
      }
      const unlabeledControls = await page.locator('button, input, select, textarea').evaluateAll(elements =>
        elements.filter(element => {
          const explicitName = element.getAttribute('aria-label') || element.getAttribute('aria-labelledby');
          const textName = element.textContent?.trim();
          const formName = element instanceof HTMLInputElement || element instanceof HTMLSelectElement || element instanceof HTMLTextAreaElement
            ? element.labels?.length
            : 0;
          return !explicitName && !textName && !formName && element.getAttribute('type') !== 'hidden';
        }).map(element => `${element.tagName.toLowerCase()}[data-testid="${element.getAttribute('data-testid') ?? ''}"]`),
      );
      expect(unlabeledControls, `${path} at ${viewport.width}px has controls without accessible names`).toEqual([]);
      const hasHorizontalOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
      expect(hasHorizontalOverflow, `${path} at ${viewport.width}px`).toBe(false);
    }
    if (viewport.width < 700) {
      const nav = page.getByTestId('link-mobile-overview');
      await expect(nav).toBeVisible();
      expect((await nav.boundingBox())?.height ?? 0).toBeGreaterThanOrEqual(44);
    } else {
      await expect(page.getByTestId('link-sidebar-overview')).toBeVisible();
    }
  }

  await page.evaluate(() => document.documentElement.classList.add('dark'));
  await page.goto('/research');
  const darkBackground = await page.locator('body').evaluate(element => getComputedStyle(element).backgroundColor);
  expect(darkBackground).not.toBe('rgba(0, 0, 0, 0)');
  await page.evaluate(() => { document.documentElement.style.fontSize = '150%'; });
  await expect(page.getByRole('heading', { name: 'Research', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false);
  expect(api.brokerHosts).toEqual([]);
  expect(api.unmatchedApiPaths).toEqual([]);
});

test('research uses persisted job/report identifiers and keeps paper replay separate', async ({ page }) => {
  const api = await installWorkspaceApi(page);
  await signIn(page);
  await page.goto('/research');

  await expect(page.getByTestId('report-card')).toBeVisible();
  await expect(page.getByText('Selected job report ID: report-complete')).toBeVisible();
  await expect(page.getByText('10000 USD')).toHaveCount(0);
  await page.getByTestId('button-freeze-experiment').click();
  await expect(page.getByText('Server experiment state: frozen, version 3.')).toBeVisible();

  await page.getByTestId('select-export-kind').selectOption('manifest');
  await page.getByTestId('button-request-export').click();
  const downloadPromise = page.waitForEvent('download');
  await page.getByTestId('button-download-export').click();
  expect((await downloadPromise).suggestedFilename()).toContain('export-test');

  await page.getByTestId('input-paper-portfolio-name').fill('S7 fixture replay');
  await page.getByTestId('input-paper-window-name').fill('visible-window');
  await page.getByTestId('input-paper-scenario-name').fill('base');
  await page.getByTestId('button-create-paper-portfolio').click();
  await expect(page.getByText(/Local paper portfolio created/)).toBeVisible();
  await expect(page.getByText('Liquidity observed')).toBeVisible();
  await expect(page.getByText('No', { exact: true }).first()).toBeVisible();
  await page.getByTestId('button-start-paper-paper-test').click();
  await expect(page.getByTestId('button-pause-paper-paper-test')).toBeVisible();

  await page.getByTestId('input-research-startingBalance').fill('10000');
  await page.getByTestId('input-research-gapStressPriceBuffer').fill('0.0005');
  await page.getByTestId('input-research-instrumentName').fill('EUR_USD');
  await page.getByTestId('input-research-instrumentType').fill('CURRENCY');
  await page.getByTestId('input-research-displayName').fill('EUR/USD');
  await page.getByTestId('input-research-pipLocation').fill('-4');
  await page.getByTestId('input-research-displayPrecision').fill('5');
  await page.getByTestId('input-research-tradeUnitsPrecision').fill('0');
  await page.getByTestId('input-research-minimumTradeSize').fill('1');
  await page.getByTestId('input-research-marginRate').fill('0.05');
  await page.getByTestId('input-research-accountCurrency').fill('USD');
  await page.getByTestId('input-research-commissionPerUnit').fill('0.00005');
  await page.getByTestId('input-research-slippagePrice').fill('0.00001');
  await page.getByTestId('input-research-financingPerUnitPerBar').fill('0.0000001');
  await page.getByTestId('input-research-assumptionLabel').fill('Synthetic test assumptions only');
  await page.getByTestId(`radio-dataset-${datasetHash}`).check();
  await page.getByTestId('select-research-strategy').selectOption('strategy-version-1');
  await page.getByTestId('select-research-policy').selectOption('risk-policy-1');
  await page.getByTestId('button-submit-research').click();
  await expect(page.getByTestId('button-cancel-job-job-created')).toBeVisible();
  await page.getByTestId('button-cancel-job-job-created').click();
  await expect(page.getByText('Cancellation response: cancelled')).toBeVisible();

  expect(api.createdJobs).toBe(1);
  expect(api.cancelledJobs).toBe(1);
  expect(api.freezeRequests).toBe(1);
  expect(api.brokerHosts).toEqual([]);
  expect(api.unmatchedApiPaths).toEqual([]);
});

test('activity filters page scoped records and separates Practice from local paper', async ({ page }) => {
  const api = await installWorkspaceApi(page, { seedPaper: true });
  await signIn(page);
  await page.goto('/activity');

  await expect(page.getByTestId('activity-record-order-page-1')).toBeVisible();
  await page.getByTestId('filter-activity-time').selectOption('24h');
  await page.getByTestId('filter-activity-search').fill('EUR_USD');
  await expect(page.getByTestId('activity-record-order-page-1')).toBeVisible();
  await page.getByTestId('filter-activity-search').fill('');
  await page.getByTestId('button-activity-next').click();
  await expect(page.getByTestId('activity-record-order-page-2')).toBeVisible();

  await page.getByTestId('filter-activity-mode').selectOption('simulation');
  await expect(page.getByTestId('paper-event-paper-event-1')).toBeVisible();
  await page.getByTestId('filter-activity-strategy').fill('strategy-version-1');
  await expect(page.getByTestId('paper-event-paper-event-1')).toBeVisible();
  await page.getByTestId('button-paper-audit').click();
  await expect(page.getByTestId('paper-audit-paper-audit-1')).toBeVisible();

  expect(api.brokerHosts).toEqual([]);
  expect(api.unmatchedApiPaths).toEqual([]);
});

test('browser back and forward keep authenticated dashboard routes usable', async ({ page }) => {
  const api = await installWorkspaceApi(page);
  await signIn(page);
  await page.goto('/research');
  await page.goto('/activity');
  await page.goBack();
  await expect(page.getByRole('heading', { name: 'Research', exact: true })).toBeVisible();
  await page.goForward();
  await expect(page.getByRole('heading', { name: 'Activity', exact: true })).toBeVisible();
  expect(api.brokerHosts).toEqual([]);
  expect(api.unmatchedApiPaths).toEqual([]);
});

test('unknown engine state disables state-changing controls', async ({ page }) => {
  const api = await installWorkspaceApi(page, { engineUnavailable: true });
  await signIn(page);
  await page.goto('/controls');

  await expect(page.getByTestId('text-engine-control-unknown')).toBeVisible();
  await expect(page.getByTestId('button-pause')).toBeDisabled();
  await expect(page.getByTestId('button-emergency-stop')).toBeDisabled();
  expect(api.brokerHosts).toEqual([]);
  expect(api.unmatchedApiPaths).toEqual([]);
});

test('backend 503 withholds engine authority and keeps controls locked', async ({ page }) => {
  const api = await installWorkspaceApi(page, { engineStatusFailure: true });
  await signIn(page);
  await page.goto('/controls');

  const notice = page.getByTestId('status-controls-engine');
  await expect(notice).toBeVisible();
  await expect(page.getByTestId('button-pause')).toBeDisabled();
  await expect(page.getByTestId('button-emergency-stop')).toBeDisabled();

  api.setEngineStatusFailure(false);
  await page.getByTestId('button-retry-controls-engine').click();
  await expect(page.getByTestId('status-engine-state')).toHaveText('Armed');
  expect(api.brokerHosts).toEqual([]);
  expect(api.unmatchedApiPaths).toEqual([]);
});

test('engine controls recover after a network disconnect', async ({ page }) => {
  const api = await installWorkspaceApi(page);
  await signIn(page);
  await page.goto('/controls');
  api.setEngineStatusOffline(true);
  await page.reload();

  const notice = page.getByTestId('status-controls-engine');
  await expect(notice).toBeVisible();
  await expect(page.getByTestId('button-pause')).toBeDisabled();
  api.setEngineStatusOffline(false);
  await page.getByTestId('button-retry-controls-engine').click();
  await expect(page.getByTestId('status-engine-state')).toHaveText('Armed');
  expect(api.brokerHosts).toEqual([]);
  expect(api.unmatchedApiPaths).toEqual([]);
});

test('expired authenticated requests clear private state and return to sign in', async ({ page }) => {
  const api = await installWorkspaceApi(page);
  await page.addInitScript(() => {
    window.addEventListener('oanda-forex-lab:session-expired', () => {
      document.documentElement.dataset.sessionExpired = 'true';
    });
  });
  const engineStatusResponses: number[] = [];
  page.on('response', response => {
    if (new URL(response.url()).pathname === '/api/v1/engine/status') {
      engineStatusResponses.push(response.status());
    }
  });
  await signIn(page);
  await page.goto('/activity');
  await expect(page.getByRole('heading', { name: 'Activity', exact: true })).toBeVisible();
  await expect(page.getByTestId('activity-record-order-page-1')).toBeVisible();

  api.setEngineStatusUnauthorized(true);
  await page.reload();
  await expect.poll(() => engineStatusResponses).toContain(401);
  await expect.poll(() => page.evaluate(() => document.documentElement.dataset.sessionExpired)).toBe('true');
  await expect(page.getByRole('heading', { name: 'Sign in', exact: true })).toBeVisible();
  await expect(page.getByTestId('activity-record-order-page-1')).toHaveCount(0);
  expect(new URL(page.url()).pathname).toBe('/sign-in');
  expect(api.brokerHosts).toEqual([]);
  expect(api.unmatchedApiPaths).toEqual([]);
});

test('controls preserve server authority and never request broker submissions', async ({ page }) => {
  const api = await installWorkspaceApi(page, { mode: 'practice' });
  await signIn(page);
  await page.goto('/controls');

  await expect(page.getByTestId('status-arm-blocked')).toBeVisible();
  await expect(page.getByTestId('button-arm')).toHaveCount(0);
  await page.getByTestId('button-pause').click();
  await page.getByRole('button', { name: 'Confirm pause' }).click();
  await expect(page.getByTestId('status-result-pause')).toBeVisible();

  await page.getByTestId('button-emergency-stop').click();
  await page.getByTestId('button-confirm-emergency-stop').click();
  await expect(page.getByTestId('status-engine-state')).toContainText('Fault');
  await expect(page.getByTestId('button-reset-fault')).toBeDisabled();
  await expect(page.getByTestId('text-reset-fault-block')).toBeVisible();
  await expect(page.getByTestId('button-arm')).toHaveCount(0);

  await expect(page.getByTestId('panel-mock-flatten')).toBeVisible();
  await page.getByTestId('button-preview-flatten').click();
  await page.getByTestId('input-confirm-flatten').fill('CONFIRM FLATTEN abcdef1234');
  await expect(page.getByTestId('button-confirm-flatten')).toBeEnabled();
  await expect(page.getByTestId('text-flatten-expired')).toBeVisible({ timeout: 4000 });

  await page.getByTestId('button-preview-flatten').click();
  await page.getByTestId('input-confirm-flatten').fill('CONFIRM FLATTEN abcdef1234');
  const confirmButton = page.getByTestId('button-confirm-flatten');
  await expect(confirmButton).toBeEnabled();
  await confirmButton.evaluate(element => {
    element.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    element.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  });
  await expect(page.getByTestId('text-flatten-outcome')).toContainText('Completed');

  expect(api.flattenPreviewRequests).toBe(2);
  expect(api.flattenConfirmRequests).toBe(1);
  expect(api.brokerHosts).toEqual([]);
  expect(api.unmatchedApiPaths).toEqual([]);
}
);
