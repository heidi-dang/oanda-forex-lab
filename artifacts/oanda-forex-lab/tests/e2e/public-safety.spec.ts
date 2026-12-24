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
      },
      '/api/v1/system/status': {
        mode: 'simulation',
        state: 'paused',
        practiceCredentialsConfigured: false,
        brokerOrderSubmissionEnabled: false,
        brokerAdapterImplemented: true,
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
