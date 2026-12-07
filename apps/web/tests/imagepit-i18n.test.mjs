import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'

function readJson(relPath) {
  return JSON.parse(fs.readFileSync(new URL(relPath, import.meta.url), 'utf8'))
}

function deepMerge(base, overlay) {
  const out = { ...base }
  for (const [key, value] of Object.entries(overlay)) {
    if (value && typeof value === 'object' && !Array.isArray(value) && out[key] && typeof out[key] === 'object') {
      out[key] = deepMerge(out[key], value)
    } else {
      out[key] = value
    }
  }
  return out
}

test('IMAGEPIT locale overlays contain expected custom keys and merge cleanly', () => {
  for (const lang of ['en', 'ja', 'fr']) {
    const base = readJson(`../locales/${lang}.json`)
    const overlay = readJson(`../locales/imagepit/${lang}.json`)
    const merged = deepMerge(base, overlay)
    assert.equal(typeof merged.assignments.quiz_solution_title, 'string')
    assert.ok(merged.assignments.quiz_solution_title.length > 0)
  }
  const enMerged = deepMerge(readJson('../locales/en.json'), readJson('../locales/imagepit/en.json'))
  const jaMerged = deepMerge(readJson('../locales/ja.json'), readJson('../locales/imagepit/ja.json'))
  assert.ok(enMerged.editor.blocks.image_block.image_url)
  assert.ok(jaMerged.editor.blocks.image_block.image_url)
})
