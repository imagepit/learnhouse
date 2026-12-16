// Keep the ordinary suite's login and self-host bootstrap out of live grading.
import { defineConfig } from '@playwright/test'
import config from '../../playwright.config'

export default defineConfig({
  ...config,
  testDir: './tests',
  testMatch: 'code-blanks.spec.ts',
  outputDir: '../../test-results',
  reporter: 'list',
  retries: 0,
  globalSetup: './code-blanks-runtime.ts',
  globalTeardown: undefined,
})
