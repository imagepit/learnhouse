import { describe, expect, test } from 'bun:test'
import { downloadName } from '../lib/imagepitDownloadName.ts'

const header = (encoded) => `attachment; filename="group-progress.csv"; filename*=UTF-8''${encoded}`

describe('download name', () => {
  test('a Japanese name comes from filename*', () => {
    const name = 'サンプル商事---2027年4月-progress.csv'
    expect(downloadName(header(encodeURIComponent(name)), 'progress.csv')).toBe(name)
  })

  test('an ASCII name is read the same way', () => {
    expect(downloadName(header('group-a-progress.csv'), 'progress.csv')).toBe('group-a-progress.csv')
    expect(downloadName('attachment; filename="group-a-progress.csv"', 'progress.csv')).toBe('group-a-progress.csv')
  })

  test('a broken filename* gives way to filename, then to the fallback', () => {
    expect(downloadName(header('%E3%82'), 'progress.csv')).toBe('group-progress.csv')
    expect(downloadName("attachment; filename*=UTF-8''%E3%82", 'progress.csv')).toBe('progress.csv')
  })

  test('without a readable header the fallback is used', () => {
    for (const missing of [null, '', 'attachment']) expect(downloadName(missing, 'progress.csv')).toBe('progress.csv')
  })
})
