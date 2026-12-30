import { expect, mock, test } from 'bun:test'
import { canRetryUpload, uploadErrorText } from '../components/Objects/Editor/Blocks/media/uploadMessages'
import ja from '../locales/imagepit/ja.json'

const send = mock()
mock.module('@services/config/config', () => ({ getAPIUrl: () => '/api/v1/' }))
mock.module('@services/utils/ts/requests', () => ({ uploadFormWithProgress: send }))
const { startUpload, discardUpload, getUploadTask } = await import('../components/Objects/Editor/Blocks/media/uploadStore')

const start = (data, onDone = () => {}) => startUpload({
  kind: 'image',
  file: new File([data], 'diagram.drawio.svg', { type: 'image/svg+xml' }),
  activityUuid: 'activity_svg',
  getToken: () => 'token',
  onDone,
})

test('uploads lesson diagrams as SVG without a preview of the unvalidated file', async () => {
  const svg = '<svg><text>教材</text></svg>'
  const block = { content: { file_format: 'svg' } }
  send.mockResolvedValueOnce(block)
  const onDone = mock()
  const id = start(svg, onDone)
  try {
    expect(getUploadTask(id).previewUrl).toBeUndefined()
    const [endpoint, form] = send.mock.lastCall
    expect(endpoint).toBe('/api/v1/blocks/image')
    expect(form.get('activity_uuid')).toBe('activity_svg')
    expect(await form.get('file_object').text()).toBe(svg)
    expect(getUploadTask(id).status).toBe('done')
    expect(onDone.mock.lastCall[0]).toEqual(block)
  } finally {
    discardUpload(id)
  }
})

test('explains how to fix an unsupported or oversized SVG without retrying', async () => {
  const t = (key, params) => ja.imagepit.svg[key.split('.').pop()].replace('{{max}}', params?.max)
  send.mockClear()
  send.mockRejectedValueOnce(Object.assign(new Error('Unsupported SVG'), { status: 415 }))
  const unsupported = start('<svg><foreignObject/></svg>')
  const oversized = start(new Uint8Array(2 * 1024 * 1024 + 1))
  try {
    await Promise.resolve()
    expect(send).toHaveBeenCalledTimes(1)
    for (const [id, expected] of [[unsupported, 'draw.io'], [oversized, '2 MB']]) {
      const { status, errorCode } = getUploadTask(id)
      expect(status).toBe('error')
      expect(canRetryUpload(errorCode)).toBe(false)
      expect(uploadErrorText(t, { code: errorCode })).toContain(expected)
    }
    expect(canRetryUpload('server')).toBe(true)
  } finally {
    discardUpload(unsupported)
    discardUpload(oversized)
  }
})
