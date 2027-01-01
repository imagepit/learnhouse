import { expect, test } from 'bun:test'
import { learningOpsEnabled, studyViewport } from '../services/imagepitStudy.ts'

test('only the enabled runtime flag turns on learning operations', () => {
  const key = 'NEXT_PUBLIC_LEARNING_OPS_ENABLED'
  const previous = process.env[key]
  try {
    delete process.env[key]
    expect(learningOpsEnabled()).toBe(false)
    for (const value of ['', 'false', '1', 'true']) {
      process.env[key] = value
      expect(learningOpsEnabled()).toBe(value === 'true')
    }
  } finally {
    if (previous === undefined) delete process.env[key]
    else process.env[key] = previous
  }
})

test('the visible range excludes navigation and every clipping ancestor', () => {
  const frame = { top: -120, bottom: 1240 }
  const window = { top: 60, bottom: 820 }
  const editor = { top: 150, bottom: 860 }
  const panel = { top: 90, bottom: 750 }
  const modal = { top: 180, bottom: 760 }
  expect(studyViewport(frame, [window], 1280)).toEqual({ top: 180, bottom: 940, width: 1280 })
  expect(studyViewport(frame, [window, editor, panel, modal], 1280)).toEqual({ top: 300, bottom: 870, width: 1280 })
  expect(studyViewport({ top: 210, bottom: 260 }, [window, panel], 1280)).toEqual({ top: 0, bottom: 50, width: 1280 })
})

test('a frame outside the scroll area has an empty range at its nearest edge', () => {
  const clips = [{ top: 60, bottom: 400 }]
  expect(studyViewport({ top: -90, bottom: 10 }, clips, 1280)).toEqual({ top: 100, bottom: 100, width: 1280 })
  expect(studyViewport({ top: 450, bottom: 500 }, clips, 1280)).toEqual({ top: 0, bottom: 0, width: 1280 })
})

test('the parent width can change while the visible vertical range stays the same', () => {
  const frame = { top: 60, bottom: 1200 }
  const clips = [{ top: 0, bottom: 720 }]
  for (const width of [1280, 390]) {
    expect(studyViewport(frame, clips, width)).toEqual({ top: 0, bottom: 660, width })
  }
})
