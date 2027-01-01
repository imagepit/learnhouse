import type { Page } from '@playwright/test'

// 模擬画面を使う試験だけで、起動時に渡される設定を再現する。
export async function enableLearningOps(page: Page) {
  await page.addInitScript(() => {
    const config = { NEXT_PUBLIC_LEARNING_OPS_ENABLED: 'true' }
    Object.defineProperty(window, '__RUNTIME_CONFIG__', {
      get: () => config,
      set: values => Object.assign(config, values, { NEXT_PUBLIC_LEARNING_OPS_ENABLED: 'true' }),
    })
  })
}
