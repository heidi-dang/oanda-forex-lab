import { defineConfig, devices } from '@playwright/test';

const replitChromium = process.env.REPL_ID ? '/repl/tools/bin/chromium' : undefined;

export default defineConfig({
  testDir: './tests/e2e',
  testIgnore: '**/s7-fullstack.spec.ts',
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: 'list',
  outputDir: 'test-results',
  use: {
    baseURL: 'http://127.0.0.1:4173',
    launchOptions: replitChromium ? { executablePath: replitChromium } : undefined,
    trace: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: {
    command: 'PORT=4173 BASE_PATH=/ pnpm run serve -- --port 4173 --host 127.0.0.1',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
  },
});
