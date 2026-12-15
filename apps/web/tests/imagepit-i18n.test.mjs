import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'
import { createInstance } from 'i18next'
import { applyImagepitBaseLocale, applyImagepitLocale } from '../lib/imagepitI18n.ts'

function readJson(relPath) {
  return JSON.parse(fs.readFileSync(new URL(relPath, import.meta.url), 'utf8'))
}

async function translations(lang) {
  const instance = createInstance()
  await instance.init({
    lng: lang,
    fallbackLng: false,
    defaultNS: 'common',
    resources: { [lang]: { common: readJson(`../locales/${lang}.json`) } },
  })
  if (lang === 'en') applyImagepitBaseLocale(instance)
  else await applyImagepitLocale(instance, lang)
  return instance.t.bind(instance)
}

test('IMAGEPIT locale overlays contain expected custom keys and merge cleanly', async () => {
  for (const lang of ['en', 'ja', 'fr']) {
    const t = await translations(lang)
    assert.ok(t('assignments.quiz_solution_title', { defaultValue: '' }))
    if (lang !== 'fr') assert.ok(t('editor.blocks.image_block.image_url', { defaultValue: '' }))
  }
})

test('learner translations distinguish accepted submissions from instructor grading', async () => {
  const ja = await translations('ja')
  const en = await translations('en')
  for (const [key, japanese, english] of [
    ['lesson_example.replay', '実行例を再生', 'Replay recorded example'],
    ['activities.mark_as_complete', '完了にする', 'Mark as complete'],
    ['assignments.submit_for_grading', '採点を依頼', 'Submit for grading'],
    ['assignments.grading_in_progress', '採点待ち', 'Grading in progress'],
    ['code_blanks.contact_instructor', '提出を受け付けました。講師の採点をお待ちください。',
      'Your submission was received. Please wait for your instructor to grade it.'],
  ]) {
    assert.equal(ja(key), japanese)
    assert.equal(en(key), english)
  }
  assert.equal(ja('assignments.awaiting_grade_body'), '講師が採点すると、ここに点数が表示されます。')
  assert.equal(ja('code_blanks.manual_review'), '提出時の回答を確認して点数を付けてください。')
})
