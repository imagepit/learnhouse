import { expect, test } from 'bun:test'
import { readFileSync } from 'node:fs'
import { uploadErrorKey } from '../components/Objects/Activities/Assignment/assignmentUI'

const messages = lang => JSON.parse(
  readFileSync(new URL(`../locales/imagepit/${lang}.json`, import.meta.url), 'utf8')
).assignments.upload_error

test('a refused file is explained in the language of the learner', () => {
  for (const [response, reason] of [
    [{ status: 415, data: { detail: 'File appears to be corrupted or invalid' } }, 'corrupted'],
    [{ status: 415, data: { detail: 'File type not allowed. Allowed: .zip' } }, 'type_not_allowed'],
    [{ status: 413, data: null }, 'too_large'], // A proxy may answer without JSON.
    [{ status: 429, data: { detail: { retry_after: 60 } } }, 'too_many'], // Not a text.
    [{ status: 403, data: { detail: 'Assignment deadline has passed' } }, 'past_due'],
    [{ status: 500, data: null }, 'failed'],
    [{}, 'failed'],
  ]) {
    expect(uploadErrorKey(response)).toBe(`assignments.upload_error.${reason}`)
    for (const lang of ['ja', 'en', 'fr']) expect(messages(lang)[reason]).toBeTruthy()
  }
})

test('the corrupted check still matches the text of the server', () => {
  const server = readFileSync(new URL('../../api/src/security/file_validation.py', import.meta.url), 'utf8')
  expect(server).toContain('detail="File appears to be corrupted or invalid"')
})
