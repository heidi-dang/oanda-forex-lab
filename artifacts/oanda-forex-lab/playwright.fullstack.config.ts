import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './tests/e2e',
  testMatch: '**/s7-fullstack.spec.ts',
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: 'list',
  outputDir: 'test-results/fullstack',
  use: {
    baseURL: 'http://127.0.0.1:4174',
    launchOptions: process.env.REPL_ID ? { executablePath: '/repl/tools/bin/chromium' } : undefined,
    trace: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium-fullstack',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: {
    command: 'bash ../../scripts/run-fullstack-e2e.sh',
    url: 'http://127.0.0.1:4174',
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
