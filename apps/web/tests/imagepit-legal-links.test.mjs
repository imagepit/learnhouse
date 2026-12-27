import { afterEach, describe, expect, test } from 'bun:test'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInstance } from 'i18next'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { I18nextProvider } from 'react-i18next'
import { AuthFooter, CopyrightFooter } from '../components/Footers/LegalFooters.tsx'
import { legalLinks } from '../lib/imagepitLegal.ts'

const TERMS = 'https://operator.example/terms'
const PRIVACY = 'https://operator.example/privacy'
const config = (terms, privacy) => ({
  ...(terms === undefined ? {} : { NEXT_PUBLIC_LEARNHOUSE_TERMS_URL: terms }),
  ...(privacy === undefined ? {} : { NEXT_PUBLIC_LEARNHOUSE_PRIVACY_URL: privacy }),
})
const BOTH = config(TERMS, PRIVACY)
const CASES = [
  ['both', BOTH, { terms: TERMS, privacy: PRIVACY }],
  ['neither', {}, null],
  ['only the terms', config(TERMS), null],
  ['only the privacy policy', config(undefined, PRIVACY), null],
  ['an http URL', config('http://operator.example/terms', PRIVACY), null],
  ['a script', config(TERMS, 'javascript:alert(1)'), null],
  ['a path', config('/terms', PRIVACY), null],
]

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8')
const originalWindow = globalThis.window
const inBrowser = (runtimeConfig) => { globalThis.window = { __RUNTIME_CONFIG__: runtimeConfig } }
afterEach(() => {
  if (originalWindow === undefined) delete globalThis.window
  else globalThis.window = originalWindow
})

/** A fresh server process, started the way server-wrapper.js leaves things. */
function onServer(runtimeConfig) {
  const cwd = mkdtempSync(join(tmpdir(), 'imagepit-legal-'))
  try {
    writeFileSync(join(cwd, 'runtime-config.json'), JSON.stringify(runtimeConfig))
    const entry = new URL('../lib/imagepitLegal.ts', import.meta.url).href
    const env = { ...process.env }
    delete env.NEXT_PUBLIC_LEARNHOUSE_TERMS_URL
    delete env.NEXT_PUBLIC_LEARNHOUSE_PRIVACY_URL
    const run = spawnSync(process.execPath, ['-e', `
      const { legalLinks } = await import(${JSON.stringify(entry)})
      console.log(JSON.stringify(legalLinks()))
    `], { cwd, env, encoding: 'utf8' })
    expect(run.stderr).toBe('')
    return JSON.parse(run.stdout)
  } finally {
    rmSync(cwd, { recursive: true })
  }
}

async function render(element, lang = 'en') {
  const i18n = createInstance()
  await i18n.init({
    lng: lang,
    fallbackLng: false,
    defaultNS: 'common',
    interpolation: { escapeValue: false },
    resources: { [lang]: { common: JSON.parse(read(`../locales/${lang}.json`)) } },
  })
  i18n.addResourceBundle(lang, 'common', JSON.parse(read(`../locales/imagepit/${lang}.json`)), true, true)
  return renderToStaticMarkup(createElement(I18nextProvider, { i18n }, element))
}

const hrefs = (html) => [...html.matchAll(/href="([^"]+)"/g)].map((match) => match[1])

describe('legal links', () => {
  test('the browser and the server agree, and need both https URLs', () => {
    for (const [name, runtimeConfig, expected] of CASES) {
      inBrowser(runtimeConfig)
      expect([name, legalLinks()]).toEqual([name, expected])
      expect([name, onServer(runtimeConfig)]).toEqual([name, expected])
    }
  })

  test('the sign-in pages ask for agreement to the operator only', async () => {
    inBrowser(BOTH)
    for (const [lang, sentence] of [
      ['en', 'By continuing, you agree to the Terms of Service and Privacy Policy.'],
      ['ja', '続行すると、利用規約とプライバシーポリシーに同意したことになります。'],
      ['fr', 'En continuant, vous acceptez les Conditions d’utilisation et la Politique de confidentialité.'],
    ]) {
      const html = await render(createElement(AuthFooter), lang)
      expect(html.replace(/<[^>]+>/g, '')).toBe(sentence)
      expect(hrefs(html)).toEqual([TERMS, PRIVACY])
    }
    inBrowser(config(TERMS))
    expect(await render(createElement(AuthFooter))).toBe('')
  })

  test('the copyright line stays when the links are hidden', async () => {
    const footer = createElement(CopyrightFooter, { year: 2027 })
    inBrowser(BOTH)
    const shown = await render(footer)
    expect(shown).toContain('© 2027')
    expect(hrefs(shown)).toEqual([TERMS, PRIVACY])
    inBrowser({})
    const hidden = await render(footer)
    expect(hidden).toContain('© 2027')
    expect(hrefs(hidden)).toEqual([])
  })

  test('nothing points at the upstream terms', () => {
    const source = read('../components/Footers/LegalFooters.tsx')
    for (const upstream of ['learnhouse.io', 'getPlatformUrl', 'auth.terms_text']) expect(source).not.toContain(upstream)
  })
})
