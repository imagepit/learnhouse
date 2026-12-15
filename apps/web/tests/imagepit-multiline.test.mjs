import { expect, test } from 'bun:test'
import { canConfigureMultiline, showMultilineAnswer } from '../lib/assignments/imagepitMultiline'

const manual = { auto_grading: false, ai_grading_mode: 'SUGGEST', ungraded: false }
const enabled = { imagepit_multiline: true }

test('only explicitly enabled manually graded answers accept multiple lines', () => {
  expect(showMultilineAnswer(manual, enabled, '')).toBe(true)
  expect(showMultilineAnswer({ ...manual, ai_grading_mode: 'OFF' }, enabled, '')).toBe(true)
  for (const flag of [undefined, false, 'true', 1]) {
    expect(showMultilineAnswer(manual, { imagepit_multiline: flag }, '')).toBe(false)
  }
  for (const settings of [
    undefined, {}, { ...manual, auto_grading: true },
    { ...manual, ungraded: true }, { ...manual, ai_grading_mode: 'AUTO' },
  ]) {
    expect(canConfigureMultiline(settings)).toBe(false)
    expect(showMultilineAnswer(settings, enabled, '')).toBe(false)
  }
})

test('an editable draft with line breaks survives a change to single line input', () => {
  for (const settings of [
    manual, { ...manual, auto_grading: true }, { ...manual, ai_grading_mode: 'AUTO' }, { ...manual, ungraded: true },
  ]) {
    expect(showMultilineAnswer(settings, undefined, '対象\n条件\n結果')).toBe(true)
    expect(showMultilineAnswer(settings, undefined, '短答')).toBe(false)
  }
})

test('submitted line breaks remain visible after the teacher changes the input setting', () => {
  const auto = { ...manual, auto_grading: true }
  expect(showMultilineAnswer(manual, {}, '従来の回答')).toBe(false)
  expect(showMultilineAnswer(manual, {}, '対象\n条件\n結果')).toBe(true)
  expect(showMultilineAnswer(auto, enabled, '対象\r\n条件')).toBe(true)
})
