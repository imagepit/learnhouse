import { getConfig } from './config/config'

export function learningOpsEnabled() {
  return getConfig('NEXT_PUBLIC_LEARNING_OPS_ENABLED') === 'true'
}

export type StudySection = 'plan' | 'report'
export type StudyDestination =
  | { section: StudySection }
  | { groupId: number }
  | { learnerId: number }
  | { courseUuid: string }

export function studyFrameUrl(destination: StudyDestination, language: string) {
  const query = new URLSearchParams({ embed: '1', lang: language })
  let path = ''
  if ('section' in destination) query.set('section', destination.section)
  else if ('groupId' in destination) path = `groups/${destination.groupId}`
  else if ('learnerId' in destination) path = `learners/${destination.learnerId}`
  else path = `courses/${encodeURIComponent(destination.courseUuid)}/gradebook`
  return `/learning-ops/${path}?${query}`
}

type Bounds = { top: number; bottom: number }

// ウィンドウとスクロール領域の共通部分を、枠の上端からの距離に直す。
export function studyViewport(frame: Bounds, clips: Bounds[], width: number) {
  let top = frame.top
  let bottom = frame.bottom
  for (const clip of clips) {
    top = Math.max(top, clip.top)
    bottom = Math.min(bottom, clip.bottom)
  }
  top = Math.min(top, frame.bottom)
  return { top: top - frame.top, bottom: Math.max(top, bottom) - frame.top, width }
}

const api = '/learning-ops/api/'

async function learningOpsInfo(path: 'plans' | 'reports'): Promise<unknown> {
  const response = await fetch(api + path, {
    credentials: 'same-origin',
    cache: 'no-store',
    signal: AbortSignal.timeout(5000),
  })
  if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) {
    throw new Error('Learning service unavailable')
  }
  return response.json()
}

export async function studyTabs() {
  const [plans, reports] = await Promise.all([learningOpsInfo('plans'), learningOpsInfo('reports')])
  if (!Array.isArray(plans) || !Array.isArray(reports)) return null
  return { plan: plans.length > 0, report: reports.length > 0 }
}

export async function recordStudySection(visit: { activity_uuid: string; section_id: string; finished: boolean }) {
  if (!learningOpsEnabled()) return
  await fetch(api + 'sections', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(visit),
    keepalive: true,
  })
}
