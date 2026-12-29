import { expect, test } from 'bun:test'
import { readFileSync } from 'node:fs'
import { canReopenSubmission } from '../components/Objects/Activities/Assignment/assignmentUI'

const file = { assignment_type: 'FILE_SUBMISSION' }
const text = { assignment_type: 'SHORT_ANSWER' }
const waiting = { status: 'SUBMITTED', ungraded: false, pastDue: false, tasks: [text, file] }

test('offers a new hand-in only while a graded assignment with a file waits', () => {
  expect(canReopenSubmission(waiting)).toBe(true)
  for (const change of [
    { status: 'GRADED' }, { status: 'PENDING' }, { status: null },
    { ungraded: true }, { pastDue: true }, { tasks: [text] }, { tasks: undefined },
  ]) expect(canReopenSubmission({ ...waiting, ...change })).toBe(false)
})

test('every message exists in the languages IMAGEPIT maintains', () => {
  const keys = lang => Object.entries(JSON.parse(
    readFileSync(new URL(`../locales/imagepit/${lang}.json`, import.meta.url), 'utf8')
  ).assignments.reopen).filter(([, text]) => text.trim()).map(([key]) => key).sort()
  for (const lang of ['en', 'fr']) expect(keys(lang)).toEqual(keys('ja'))
})
