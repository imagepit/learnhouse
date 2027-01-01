import { expect, test } from 'bun:test'
import { readFileSync } from 'node:fs'
import { introFileError } from '../lib/paths/imagepitIntroVideo'

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8')

test('a file the API would refuse is stopped before the upload', () => {
  expect(introFileError('video', { name: 'Intro.MP4', size: 100_000_000 })).toBeNull()
  expect(introFileError('video', { name: 'intro.mp4', size: 100_000_001 })).toBe('too_large')
  expect(introFileError('video', { name: 'intro.webm', size: 1 })).toBe('invalid_file')
  expect(introFileError('captions', { name: 'ja.vtt', size: 1_000_000 })).toBeNull()
  expect(introFileError('captions', { name: 'ja.vtt', size: 1_000_001 })).toBe('too_large')
  expect(introFileError('captions', { name: 'ja.srt', size: 1 })).toBe('invalid_file')

  const api = read('../../api/src/services/paths/imagepit_intro_video.py')
  expect(api).toContain('MAX_VIDEO_BYTES = 100_000_000')
  expect(api).toContain('MAX_CAPTIONS_BYTES = 1_000_000')
})

test('Japanese and English carry the same introduction video texts', () => {
  const [ja, en] = ['ja', 'en'].map((lang) => JSON.parse(read(`../locales/imagepit/${lang}.json`)).imagepit.path_intro)
  expect(Object.keys(ja)).toEqual(Object.keys(en))
  const used = read('../components/Dashboard/Pages/Path/ImagepitPathIntroVideoCard.tsx')
  for (const [, key] of used.matchAll(/imagepit\.path_intro\.([a-z_]+)'/g)) expect(ja[key]).toBeTruthy()
})
