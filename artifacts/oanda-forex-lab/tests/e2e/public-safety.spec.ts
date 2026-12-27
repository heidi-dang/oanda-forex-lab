import { expect, test } from '@playwright/test';

test('public landing page reports the fail-closed safety state without broker egress', async ({
  page,
}) => {
  const brokerRequests: string[] = [];
  page.on('request', (browserRequest) => {
    const hostname = new URL(browserRequest.url()).hostname;
    if (hostname === 'oanda.com' || hostname.endsWith('.oanda.com')) {
      brokerRequests.push(hostname);
    }
  });

  await page.route('**/*', async (route) => {
    const hostname = new URL(route.request().url()).hostname;
    if (hostname !== '127.0.0.1' && hostname !== 'localhost') {
      await route.abort('blockedbyclient');
      return;
    }
    await route.continue();
  });

  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const responses: Record<string, object> = {
      '/api/healthz': { status: 'ok' },
      '/api/v1/health/ready': {
        ready: false,
        state: 'paused',
        reasons: ['owner_auth_not_configured'],
        brokerOrderSubmissionEnabled: false,
        researchWorkerReady: false,
        paperWorkerReady: false,
      },
      '/api/v1/system/status': {
        mode: 'simulation',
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
        updatedAt: '2026-12-25T00:00:00Z',
      },
    };
    const body = responses[path];
    await route.fulfill({
      status: body ? 200 : 404,
      contentType: 'application/json',
      body: JSON.stringify(body ?? { error: 'not_found' }),
    });
  });

  await page.goto('/');

  await expect(page.getByRole('heading', { level: 1 })).toContainText('Observe first.');
  await expect(page.getByTestId('status-public-submission')).toHaveText('Disabled');
  await expect(page.getByText('PAUSED BY DEFAULT')).toBeVisible();
  expect(brokerRequests).toEqual([]);
});

test('failed sign-in clears the password field after the server response', async ({ page }) => {
  const syntheticPassword = 'SYNTHETIC-AUTH-TEST-ONLY';
  await page.route('**/api/v1/auth/setup/status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ setupAvailable: false }),
    });
  });
  await page.route('**/api/v1/auth/me', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ authenticated: false, csrfToken: null }),
    });
  });
  await page.route('**/api/v1/auth/login', async (route) => {
    expect(route.request().postDataJSON()).toEqual({ password: syntheticPassword });
    await route.fulfill({
      status: 401,
      contentType: 'application/json',
      body: JSON.stringify({
        code: 'unauthorized',
        message: 'Authentication is required or has expired',
        requestId: '00000000-0000-4000-8000-000000000001',
      }),
    });
  });

  await page.goto('/sign-in');
  const password = page.getByTestId('input-password');
  await password.fill(syntheticPassword);
  await page.getByTestId('button-submit-login').click();
  await expect(password).toHaveValue('');
  await expect(page.getByRole('alert')).toContainText('Sign in was not completed');
});

test('one-time owner setup appears only when the API enables it', async ({ page }) => {
  const setupToken = 'SYNTHETIC-OWNER-SETUP-TOKEN-ONLY-FOR-THIS-TEST';
  const newPassword = 'SYNTHETIC-NEW-OWNER-PASSWORD-ONLY-FOR-THIS-TEST';
  let authenticated = false;

  await page.route('**/api/v1/auth/setup/status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ setupAvailable: true }),
    });
  });
  await page.route('**/api/v1/auth/me', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        authenticated,
        csrfToken: authenticated ? 'synthetic-owner-setup-csrf' : null,
      }),
    });
  });
  await page.route('**/api/v1/auth/setup', async (route) => {
    expect(route.request().postDataJSON()).toEqual({
      setupToken,
      password: newPassword,
    });
    authenticated = true;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        authenticated: true,
        csrfToken: 'synthetic-owner-setup-csrf',
      }),
    });
  });

  await page.goto('/sign-in');
  await expect(page.getByRole('heading', { name: 'Set up owner access' })).toBeVisible();
  await page.getByTestId('input-setup-token').fill(setupToken);
  await page.getByTestId('input-password').fill(newPassword);
  await page.getByTestId('button-submit-owner-setup').click();
  await expect(page).toHaveURL(/\/dashboard$/);
});

test('logout and re-login do not display the previous authenticated cache', async ({ page }) => {
  let authenticated = false;
  let loginCount = 0;
  const previousSessionMarker = 'SYNTHETIC_OLD_SESSION_CACHE';
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/v1/auth/setup/status') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ setupAvailable: false }),
      });
    }
    if (path === '/api/v1/auth/me') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ authenticated, csrfToken: authenticated ? 'synthetic-csrf' : null }),
      });
      return;
    }
    if (path === '/api/v1/auth/login' && request.method() === 'POST') {
      authenticated = true;
      loginCount += 1;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ authenticated: true, csrfToken: 'synthetic-csrf' }),
      });
      return;
    }
    if (path === '/api/v1/auth/logout' && request.method() === 'POST') {
      authenticated = false;
      await route.fulfill({ status: 204 });
      return;
    }
    if (path === '/api/v1/system/status') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          mode: 'simulation',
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
          updatedAt: '2026-12-25T00:00:00Z',
        }),
      });
      return;
    }
    if (path === '/api/v1/engine/status') {
      const hasPreviousSessionData = loginCount === 1;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          mode: 'simulation',
          state: hasPreviousSessionData ? 'fault' : 'paused',
          generation: hasPreviousSessionData ? 1 : 2,
          latchReason: hasPreviousSessionData ? previousSessionMarker : null,
          reconciliationHealthy: false,
          lastReconciledAt: null,
          orderSubmissionEnabled: false,
        }),
      });
      return;
    }
    if (path === '/api/v1/engine/activity' || path === '/api/v1/engine/audit') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          mode: 'practice',
          source: 'practice',
          asOf: '2026-12-25T00:00:00Z',
          items: [],
          nextOffset: null,
        }),
      });
      return;
    }
    if (path === '/api/v1/engine/account-summary') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          available: false,
          mode: 'simulation',
          source: 'unavailable',
          asOf: null,
          currency: null,
          balance: null,
          nav: null,
          marginAvailable: null,
        }),
      });
      return;
    }
    if (path === '/api/v1/health/ready') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ready: false,
          state: 'paused',
          reasons: ['synthetic_test'],
          brokerOrderSubmissionEnabled: false,
          researchWorkerReady: false,
          paperWorkerReady: false,
        }),
      });
      return;
    }
    if (path === '/api/healthz') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'ok' }),
      });
      return;
    }
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({
        code: 'not_found',
        message: 'Not found',
        requestId: '00000000-0000-4000-8000-000000000002',
      }),
    });
  });

  await page.goto('/sign-in');
  await page.getByTestId('input-password').fill('SYNTHETIC-FIRST-LOGIN');
  await page.getByTestId('button-submit-login').click();
  await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible();

  await page.getByTestId('link-sidebar-activity').click();
  await expect(page.getByText('SYNTHETIC OLD SESSION CACHE')).toBeVisible();
  await page.getByTestId('button-logout').click();
  await expect(page.getByTestId('status-public-submission')).toHaveText('Disabled');

  await page.getByTestId('link-sign-in-nav').click();
  await page.getByTestId('input-password').fill('SYNTHETIC-SECOND-LOGIN');
  await page.getByTestId('button-submit-login').click();
  await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible();
  await page.getByTestId('link-sidebar-activity').click();
  await expect(page.getByText('None reported')).toBeVisible();
  await expect(page.getByText(previousSessionMarker)).toHaveCount(0);
});
