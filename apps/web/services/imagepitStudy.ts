const api = '/learning-ops/api/'

export async function learningOpsInfo(path: 'plans' | 'reports' | 'session'): Promise<unknown> {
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

export async function studyLinks() {
  const [plans, reports] = await Promise.all([learningOpsInfo('plans'), learningOpsInfo('reports')])
  if (!Array.isArray(plans) || !Array.isArray(reports)) return null
  return { plan: plans.length > 0, report: reports.length > 0 }
}

export async function recordStudySection(visit: { activity_uuid: string; section_id: string; finished: boolean }) {
  await fetch(api + 'sections', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(visit),
    keepalive: true,
  })
}
