import { expect, test, type Page } from '@playwright/test';

const ownerPassword = 'SYNTHETIC-S7-FULLSTACK-OWNER-PASSWORD';

async function signIn(page: Page) {
  await page.goto('/sign-in');
  await page.getByTestId('input-password').fill(ownerPassword);
  await page.getByTestId('button-submit-login').click();
  await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible();
}

test('authenticated screens use the same-origin FastAPI service without broker credentials', async ({ page }) => {
  const brokerRequests: string[] = [];
  const apiResponses: Array<{ path: string; status: number }> = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.hostname === 'oanda.com' || url.hostname.endsWith('.oanda.com')) {
      brokerRequests.push(url.hostname);
    }
  });
  page.on('response', response => {
    const url = new URL(response.url());
    if (url.pathname.startsWith('/api/')) {
      apiResponses.push({ path: url.pathname, status: response.status() });
    }
  });
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost') {
      await route.abort('blockedbyclient');
      return;
    }
    await route.continue();
  });

  await page.setViewportSize({ width: 320, height: 568 });
  await signIn(page);
  await expect(page.getByTestId('text-overview-mode')).toHaveText('SIMULATION');
  await expect(page.getByTestId('status-config-alerts')).toHaveText('Not configured');
  await expect(page.getByTestId('status-config-alert-monitor')).toHaveText('Unavailable');
  await expect(page.getByTestId('status-config-alert-delivery')).toHaveText('Disabled');
  await expect(page.getByTestId('status-config-research-worker')).toHaveText('Unavailable');
  await expect(page.getByTestId('status-config-research-queue')).toHaveText('Idle');
  await expect(page.getByText('0 queued · 0 running · 0 stale')).toBeVisible();
  await expect(page.getByText('0 pending · 0 failed')).toBeVisible();
  await expect(page.getByText('No account summary is available in the current mode.')).toBeVisible();
  await expect(page.getByTestId('account-balance')).toHaveCount(0);

  const screens = [
    ['/dashboard', 'Overview'],
    ['/research', 'Research'],
    ['/activity', 'Activity'],
    ['/controls', 'Controls'],
  ] as const;
  for (const viewport of [
    { width: 320, height: 568 },
    { width: 390, height: 844 },
    { width: 430, height: 932 },
    { width: 1280, height: 800 },
  ]) {
    await page.setViewportSize(viewport);
    for (const [path, heading] of screens) {
      await page.goto(path);
      await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
      expect(overflow, `${path} at ${viewport.width}px`).toBe(false);
    }
  }

  await page.goto('/controls');
  await expect(page.getByTestId('status-engine-state')).toHaveText('Paused');
  await expect(page.getByText('Order submission', { exact: true })).toBeVisible();
  await expect(page.getByText('Disabled on server', { exact: true })).toBeVisible();
  await expect(page.getByTestId('button-arm')).toHaveCount(0);
  await expect(page.getByTestId('button-pause')).toBeDisabled();
  await page.getByTestId('button-emergency-stop').click();
  await page.getByTestId('button-confirm-emergency-stop').click();
  await expect(page.getByTestId('status-engine-state')).toContainText('Fault');
  await expect(page.getByTestId('button-reset-fault')).toBeDisabled();
  await expect(page.getByTestId('text-reset-fault-block')).toBeVisible();
  await page.reload();
  await expect(page.getByTestId('status-engine-state')).toContainText('Fault');
  await expect(page.getByTestId('button-reset-fault')).toBeDisabled();

  expect(apiResponses.some(item => item.path === '/api/v1/auth/login' && item.status === 200)).toBe(true);
  expect(apiResponses.some(item => item.path === '/api/v1/engine/status' && item.status === 200)).toBe(true);
  expect(apiResponses.some(item => item.path === '/api/v1/system/status' && item.status === 200)).toBe(true);
  expect(apiResponses).toContainEqual({ path: '/api/v1/engine/emergency-stop', status: 200 });
  expect(apiResponses.some(item => item.path === '/api/v1/engine/reset-fault')).toBe(false);
  expect(brokerRequests).toEqual([]);
});
