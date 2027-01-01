import { expect, test } from 'bun:test'
import { studyViewport } from '../services/imagepitStudy.ts'

test('the visible range excludes navigation and every clipping ancestor', () => {
  const frame = { top: -120, bottom: 1240 }
  const window = { top: 60, bottom: 820 }
  const editor = { top: 150, bottom: 860 }
  const panel = { top: 90, bottom: 750 }
  const modal = { top: 180, bottom: 760 }
  expect(studyViewport(frame, [window])).toEqual({ top: 180, bottom: 940 })
  expect(studyViewport(frame, [window, editor, panel, modal])).toEqual({ top: 300, bottom: 870 })
  expect(studyViewport({ top: 210, bottom: 260 }, [window, panel])).toEqual({ top: 0, bottom: 50 })
})

test('a frame outside the scroll area has an empty range at its nearest edge', () => {
  const clips = [{ top: 60, bottom: 400 }]
  expect(studyViewport({ top: -90, bottom: 10 }, clips)).toEqual({ top: 100, bottom: 100 })
  expect(studyViewport({ top: 450, bottom: 500 }, clips)).toEqual({ top: 0, bottom: 0 })
})
