import { expect, test } from 'bun:test'
import { fieldSize } from '../app/orgs/[orgslug]/dash/assignments/[assignmentuuid]/_components/TaskEditor/Subs/TaskTypes/CodeBlanks.tsx'

test('a blank grows to show a whole line that contains Japanese text', () => {
  expect(fieldSize('')).toBe(12)
  expect(fieldSize('class')).toBe(12)
  expect(fieldSize('System.out.println("ok");')).toBe(27)
  expect(fieldSize('System.out.println("水を飲みましょう");')).toBe(41)
  expect(fieldSize('x'.repeat(256))).toBe(80)
})
