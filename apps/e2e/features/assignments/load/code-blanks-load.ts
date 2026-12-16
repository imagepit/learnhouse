import { chromium, type BrowserContext, type Page, type Request } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { ADMIN_EMAIL, ADMIN_PASSWORD, makeStudent } from '../../../core/instance'
import { getOrg, login, seedAssignment } from '../api'
import type { SeededAssignment, TaskSpec } from '../api'
import { allowCourses, assertIsolatedRuntime, dbAcquisitions, dbQuery, gradingConnections, guardContext, loginContext, seedLearners } from '../code-blanks-runtime'
import { AssignmentPage } from '../pages/student'

const casesByChapter = { 10: 3, 12: 2 } as const
const chapters = [10, 12] as const
const maxGrade = 100
const attemptNumber = 1

class LoadFailure extends Error {}

export function chapterTask(chapter: 10 | 12): {
  task: TaskSpec
  correct: Record<string, string>
  wrong: Record<string, string>
} {
  const languageId = process.env.E2E_CODE_BLANKS_LIVE === '1'
    ? 74
    : Number(process.env.E2E_CODE_BLANKS_LANGUAGE_ID ?? 74)
  if (!Number.isSafeInteger(languageId) || languageId < 1 || languageId > 2_147_483_647) {
    throw new LoadFailure('Invalid fixture language ID')
  }

  const narrowing = {
    title: 'Chapter 10: Narrow an unknown value',
    template: `const value: {{type}} = JSON.parse(require("fs").readFileSync(0, "utf8"));
let result: string | number;
if (typeof value === "string") result = value.toUpperCase();
else if (typeof value === "number") result = value * 2;
else result = "unsupported";
console.log({{output}});`,
    exact: { type: 'unknown' },
    tests: [
      { id: 'text', stdin: '"hello"', expectedStdout: 'HELLO' },
      { id: 'number', stdin: '21', expectedStdout: '42', hidden: true },
      { id: 'fallback', stdin: 'true', expectedStdout: 'unsupported', hidden: true },
    ],
  }
  const exceptions = {
    title: 'Chapter 12: Handle a rejected promise',
    template: `const mode = require("fs").readFileSync(0, "utf8").trim();
async function run() {
  let result: string;
  {{start}} {
    result = {{wait}} (mode === "ok" ? Promise.resolve("done") : Promise.reject(new Error("example")));
  } {{handler}} {
    result = "handled";
  }
  console.log({{output}});
}
void run();`,
    exact: { start: 'try', wait: 'await', handler: 'catch' },
    tests: [
      { id: 'resolved', stdin: 'ok', expectedStdout: 'done' },
      { id: 'rejected', stdin: 'fail', expectedStdout: 'handled', hidden: true },
    ],
  }
  const { title, template, exact, tests } = chapter === 10 ? narrowing : exceptions
  const fixedAnswers: Record<string, string> = exact
  const output = 'String(result)'
  return {
    task: {
      title,
      assignment_type: 'CODE',
      max_grade_value: maxGrade,
      contents: {
        format: 'code_blanks', language_id: languageId, template,
        grading_mode: 'binary', allow_student_run: false, run_on_student_pc: false,
        blanks: [
          ...Object.entries(fixedAnswers).map(([id, answer]) => ({ id, mode: 'exact', answer })),
          { id: 'output', mode: 'behavior', answer: output },
        ],
        test_cases: tests,
      },
    },
    correct: { ...fixedAnswers, output },
    wrong: { ...fixedAnswers, output: 'JSON.stringify([result])' },
  }
}

type Learner = { id: number; context: BrowserContext }
type Submission = {
  posts: number
  startedAt?: number
  completedAt?: number
  httpStatus?: number
  displayedGrade?: number
  submitToDisplayMs?: number
}

function positiveId(id: number): number {
  if (!Number.isSafeInteger(id) || id <= 0) throw new LoadFailure('Invalid fixture ID')
  return id
}

function checkFixture(seeded: SeededAssignment, task: TaskSpec, cases: number) {
  const stored = dbQuery(`
    SELECT t.max_grade_value, t.contents->>'format', t.contents->>'language_id', t.contents->>'grading_mode',
           json_array_length(t.contents->'test_cases'),
           (NOT EXISTS (SELECT 1 FROM assignmentusersubmission s WHERE s.assignment_id = a.id))::int
    FROM assignment a JOIN assignmenttask t ON t.assignment_id = a.id
    WHERE a.activity_id = ${positiveId(seeded.activityId)} AND a.course_id = ${positiveId(seeded.courseId)}
  `).trim()
  if (stored !== [maxGrade, 'code_blanks', task.contents.language_id, 'binary', cases, 1].join('\t')) {
    throw new LoadFailure('Stored task, case count, or initial submission state differs from the fixture')
  }
}

function checkStoredGrades(seeded: SeededAssignment, learners: Learner[]) {
  const stored = dbQuery(`
    SELECT s.user_id, s.attempt_number, s.submission_status, s.grade,
           (ts.task_submission->>'grading_pending_reason' IS NOT NULL)::int,
           COALESCE((ts.grade = ${maxGrade} AND NOT ts.manually_graded
             AND ts.task_submission->>'version' = t.contents->>'version'
             AND s.grade_snapshot->'versions'->>t.assignment_task_uuid = t.contents->>'version'
             AND (s.grade_snapshot->'grade'->>'grade')::numeric = ${maxGrade}
             AND (s.grade_snapshot->'grade'->>'max_grade')::numeric = ${maxGrade}
             AND (s.grade_snapshot->'grade'->>'percentage')::numeric = 100
             AND EXISTS (SELECT 1 FROM trailstep step
               WHERE step.activity_id = a.activity_id AND step.user_id = s.user_id AND step.complete)
           )::int, 0)
    FROM assignment a
    JOIN assignmenttask t ON t.assignment_id = a.id
    JOIN assignmentusersubmission s ON s.assignment_id = a.id
    LEFT JOIN assignmenttasksubmission ts ON ts.assignment_task_id = t.id AND ts.user_id = s.user_id
    WHERE a.activity_id = ${positiveId(seeded.activityId)} AND a.course_id = ${positiveId(seeded.courseId)}
  `).trim()
  const expectedIds = new Set(learners.map(learner => learner.id))
  const rows = stored ? stored.split('\n') : []
  let matching = 0
  let pending = 0
  for (const row of rows) {
    const [userId, attempt, status, grade, pendingReason, snapshotMatches] = row.split('\t')
    if (status === 'SUBMITTED' || pendingReason === '1') pending++
    if (expectedIds.delete(Number(userId)) && Number(attempt) === attemptNumber && status === 'GRADED' &&
        Number(grade) === maxGrade && pendingReason === '0' && snapshotMatches === '1') matching++
  }
  return { rows: rows.length, matching, pending }
}

async function prepare(page: Page, seeded: SeededAssignment, answers: Record<string, string>) {
  await new AssignmentPage(page).open(seeded.courseUuid.replace(/^course_/, ''), seeded.activityUuid.replace(/^activity_/, ''))
  for (const [id, value] of Object.entries(answers)) {
    await page.getByRole('textbox', { name: `Blank ${id}`, exact: true }).fill(value)
  }
  await page.getByText('Saved', { exact: true }).waitFor({ state: 'visible', timeout: 20_000 })
  await page.getByRole('button', { name: /^Submit for grading\b/ }).first().click()
  await page.getByRole('button', { name: 'Submit Assignment', exact: true }).waitFor({ state: 'visible' })
}

// Clicking at once is insufficient: draft saves can delay individual POSTs.
// Hold each browser's original request until every learner has reached it.
export function submissionBarrier(size: number, timeoutMs = 25_000) {
  let arrived = 0
  let release: (ready: boolean) => void
  const ready = new Promise<boolean>(resolve => { release = resolve })
  const timer = setTimeout(() => release(false), timeoutMs)
  return () => {
    if (++arrived === size) {
      clearTimeout(timer)
      release(true)
    }
    return ready
  }
}

async function submit(page: Page, assignmentUuid: string, timeout: number, join: () => Promise<boolean>): Promise<Submission> {
  const pathname = `/api/v1/assignments/${assignmentUuid}/submissions`
  const isSubmission = (request: Request) => request.method() === 'POST' && new URL(request.url()).pathname === pathname
  const observed: Submission = { posts: 0 }
  await page.route(url => url.pathname === pathname, async route => {
    if (!isSubmission(route.request())) return route.fallback()
    if (++observed.posts !== 1 || !await join()) return route.abort('failed')
    observed.startedAt = performance.now()
    // Delegate to the context's same-origin and redirect checks.
    return route.fallback()
  })
  const clickedAt = performance.now()
  try {
    const [reply, click] = await Promise.allSettled([
      page.waitForResponse(response => isSubmission(response.request()), { timeout }),
      page.getByRole('button', { name: 'Submit Assignment', exact: true }).click(),
    ])
    if (reply.status === 'rejected') return observed
    const response = reply.value
    observed.httpStatus = response.status()
    if (await response.finished()) return observed
    observed.completedAt = performance.now()
    if (!response.ok() || click.status === 'rejected') return observed

    // The per-task badge can still show the draft grade while the task
    // query refreshes. Read the final assignment grade in the status bar.
    const score = page.locator('button').filter({ hasText: /Graded\s*\d+\/100\b/i }).filter({ visible: true }).first()
    const pending = page.getByRole('status').filter({ hasText: /grading server could not run the tests/i }).filter({ visible: true }).first()
    await score.or(pending).first().waitFor({ state: 'visible', timeout: 20_000 })
    if (await score.isVisible()) {
      observed.displayedGrade = Number((await score.textContent())?.match(/(\d+)\/100\b/)?.[1])
      observed.submitToDisplayMs = Math.round(performance.now() - clickedAt)
    }
  } catch {
    // Keep partial measurements and let the batch fail after all learners settle.
  }
  return observed
}

function summarize(values: number[]) {
  if (!values.length) return null
  values.sort((a, b) => a - b)
  return {
    samples: values.length,
    p50: values[Math.ceil(values.length * 0.5) - 1],
    p95: values[Math.ceil(values.length * 0.95) - 1],
    max: values[values.length - 1],
  }
}

function peakOverlappingPosts(posts: Array<{ start: number; end: number }>) {
  return posts.length ? Math.max(...posts.map(({ start }) => (
    posts.filter(post => post.start <= start && start < post.end).length
  ))) : null
}

async function runTrial(admin: string, org: SeededAssignment['org'], learners: Learner[], chapter: 10 | 12, trial: number) {
  const run = `code-blanks-c${chapter}-n${learners.length}-t${trial}-${randomUUID().slice(0, 8)}`
  const cases = casesByChapter[chapter]
  const { task, correct } = chapterTask(chapter)
  const pages: Page[] = []
  let stage = 'fixture setup'
  try {
    const seeded = await seedAssignment(admin, org, {
      courseName: run, assignmentTitle: task.title, tasks: [task], autoGrading: true,
      showCorrectAnswers: false, allowRetries: false,
    })
    checkFixture(seeded, task, cases)
    stage = 'learner preparation'
    const ready = await Promise.allSettled(learners.map(async learner => {
      const page = await learner.context.newPage()
      pages.push(page)
      await prepare(page, seeded, correct)
      // Correlate the measured submit with the API's isolated DB acquisition logs.
      await page.setExtraHTTPHeaders({ 'x-learnhouse-load-run': run })
    }))
    if (ready.some(result => result.status === 'rejected')) throw new LoadFailure('A learner did not reach submission confirmation')

    stage = 'grading'
    allowCourses([seeded])
    const connectionsBefore = gradingConnections()
    // The POST waits for the case executions and the grading commit. Join all
    // responses and read the stored results before allowing the next course.
    const join = submissionBarrier(pages.length)
    const observations = await Promise.all(pages.map(page => submit(page, seeded.assignmentUuid, cases * 30_000 + 30_000, join)))
    const tcpConnections = gradingConnections() - connectionsBefore

    stage = 'DB reconciliation'
    const db = checkStoredGrades(seeded, learners)
    const timings = dbAcquisitions(run)
    const dbErrors = timings.filter(sample => sample.result !== 'ok').length
    const completed = observations.filter(row => row.posts === 1 && row.completedAt !== undefined &&
      row.httpStatus !== undefined && row.httpStatus >= 200 && row.httpStatus < 300).length
    const fullGradesShown = observations.filter(row => row.displayedGrade === maxGrade).length
    const starts = observations.flatMap(row => row.startedAt ?? [])
    const posts = observations.flatMap(row => row.startedAt !== undefined && row.completedAt !== undefined
      ? [{ start: row.startedAt, end: row.completedAt }] : [])
    const overlap = peakOverlappingPosts(posts)
    const passed = overlap === learners.length && dbErrors === 0 && timings.length >= learners.length &&
      completed === learners.length && fullGradesShown === learners.length &&
      db.rows === learners.length && db.matching === learners.length && db.pending === 0
    console.log(JSON.stringify({
      run, chapter, trial, attemptNumber, learners: learners.length,
      expectedExecutions: learners.length * cases, tcpConnections, completed, fullGradesShown, db, passed,
      dbAcquireMs: summarize(timings.map(sample => sample.ms)), dbErrors,
      maxCheckedOut: Math.max(...timings.map(sample => sample.checkedOut)),
      postStartSpreadMs: starts.length > 1 ? Math.round(Math.max(...starts) - Math.min(...starts)) : null,
      peakOverlappingPosts: overlap,
      postMs: summarize(posts.map(({ start, end }) => Math.round(end - start))),
      submitToDisplayMs: summarize(observations.flatMap(row => row.submitToDisplayMs ?? [])),
    }))
    if (!passed) throw new LoadFailure('Submit response, grade display, or DB result failed verification')
  } catch (error) {
    const detail = error instanceof LoadFailure ? ` (${error.message})` : ''
    throw new LoadFailure(`${run} failed during ${stage}${detail}`)
  } finally {
    const closed = await Promise.allSettled(pages.map(page => page.close()))
    allowCourses([])
    if (closed.some(result => result.status === 'rejected')) throw new LoadFailure(`${run} could not close every learner page`)
  }
}

// Run under the isolated local runtime with Bun. Pass --smoke for two learners
// in each chapter once. Each trial emits aggregate JSON and stops on failure.
async function runLoad(args: string[]) {
  if (args.length && (args.length !== 1 || args[0] !== '--smoke')) throw new LoadFailure('Usage: bun code-blanks-load.ts [--smoke]')
  const sizes = args.length ? [2] : [5, 10, 20]
  const repetitions = args.length ? 1 : 3
  try {
    assertIsolatedRuntime()
    if (dbQuery('SELECT 1').trim() !== '1') throw new LoadFailure('Unexpected DB response')
    allowCourses([])
  } catch {
    throw new LoadFailure('Isolated runtime verification failed before login')
  }

  const browser = await chromium.launch({ channel: process.env.E2E_CHROME === '1' ? 'chrome' : undefined })
  try {
    const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
    const org = await getOrg()
    const learners: Learner[] = []
    // Reuse the authenticated learners, with one browser context per learner,
    // so all groups stay under the login rate limit and don't share cookies.
    const students = Array.from({ length: Math.max(...sizes) }, (_, i) => makeStudent(`code-blanks-load-${i + 1}`))
    const ids = seedLearners(org.id, students)
    for (const [i, student] of students.entries()) {
      const id = positiveId(ids[i])
      const context = await browser.newContext({ locale: 'en-US', serviceWorkers: 'block' })
      await guardContext(context)
      await loginContext(context, student.email, student.password)
      learners.push({ id, context })
    }
    if (new Set(learners.map(learner => learner.id)).size !== learners.length) throw new LoadFailure('Learner IDs are duplicated')

    for (const chapter of chapters) {
      for (const size of sizes) {
        for (let trial = 1; trial <= repetitions; trial++) {
          await runTrial(admin, org, learners.slice(0, size), chapter, trial)
        }
      }
    }
  } finally {
    await browser.close()
  }
}

if (import.meta.main) {
  try {
    await runLoad(process.argv.slice(2))
  } catch (error) {
    // Shared API and browser errors can include request bodies or URLs.
    console.error(error instanceof LoadFailure ? error.message : 'Code blanks load test failed during setup or cleanup')
    process.exitCode = 1
  }
}
