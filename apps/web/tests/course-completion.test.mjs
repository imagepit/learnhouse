// Synthetic trail shapes mirror TrailRunRead / TrailStep.

import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { beginActivityCompletionChange, didCompleteLegacyCourse, isCourseComplete, willCompleteCourse } from "../lib/courses/completion.ts";

const course = {
  course_uuid: "course_abc",
  chapters: [
    { activities: [{ id: 1 }, { id: 2 }] },
    { activities: [{ id: 3 }] },
  ],
};
const trail = (ids, uuid = "course_abc") => ({
  runs: [
    { course: { course_uuid: "course_other" }, steps: [{ activity_id: 1, complete: true }] },
    { course: { course_uuid: uuid }, steps: ids.map((id) => ({ activity_id: id, complete: true })) },
  ],
});

describe("willCompleteCourse", () => {
  test("true when the activity is the last one open, in any order", () => {
    expect(willCompleteCourse(trail([1, 3]), course, 2)).toBe(true);
    expect(willCompleteCourse(trail([2, 3]), course, 1)).toBe(true);
  });

  test("false while other activities are open", () => {
    expect(willCompleteCourse(trail([1]), course, 2)).toBe(false);
    expect(willCompleteCourse(undefined, course, 2)).toBe(false);
  });

  test("matches runs with or without the course_ prefix", () => {
    expect(willCompleteCourse(trail([1, 3], "abc"), course, 2)).toBe(true);
  });

  test("ignores incomplete steps and activities outside the course", () => {
    const t = { runs: [{ course: { course_uuid: "course_abc" }, steps: [{ activity_id: 1, complete: false }, { activity_id: 3, complete: true }] }] };
    expect(willCompleteCourse(t, course, 2)).toBe(false);
    expect(willCompleteCourse(trail([1, 2, 3]), course, 99)).toBe(false);
  });

  test("a one-activity course completes even with no run yet", () => {
    expect(willCompleteCourse({ runs: [] }, { course_uuid: "c", chapters: [{ activities: [{ id: 7 }] }] }, 7)).toBe(true);
  });

  test("predicts the move to results while a required assignment still needs grading", () => {
    const before = trail([1, 3]);
    before.runs[1].completion = { completed: false, reasons: ["incomplete", "pending"] };
    const after = trail([1, 2, 3]);
    after.runs[1].completion = { completed: false, reasons: ["pending"] };
    expect(willCompleteCourse(before, course, 2)).toBe(true);
    expect(isCourseComplete(after, course)).toBe(false);
  });
});

describe("isCourseComplete", () => {
  test("needs every activity complete", () => {
    expect(isCourseComplete(trail([1, 2, 3]), course)).toBe(true);
    expect(isCourseComplete(trail([1, 2]), course)).toBe(false);
    expect(isCourseComplete(trail([1, 2, 3]), { course_uuid: "x", chapters: [] })).toBe(false);
    expect(isCourseComplete(null, course)).toBe(false);
  });
});

describe("legacy browser completion event", () => {
  test("requires a confirmed new completion in a legacy course", () => {
    const before = trail([1, 3]);
    const after = trail([1, 2, 3]);
    expect(didCompleteLegacyCourse(before, after, course, 2)).toBe(true);
    expect(didCompleteLegacyCourse(after, after, course, 2)).toBe(false);
    expect(didCompleteLegacyCourse(before, before, course, 2)).toBe(false);
    expect(didCompleteLegacyCourse(before, undefined, course, 2)).toBe(false);
    expect(didCompleteLegacyCourse(undefined, after, course, 2)).toBe(false);
  });

  test("lets the server publish a configured course completion", () => {
    const before = trail([1, 3]);
    for (const completion of [{ completed: true, reasons: [] }, { completed: false, reasons: ["failed"] }]) {
      const after = trail([1, 2, 3]);
      after.runs[1].completion = completion;
      expect(didCompleteLegacyCourse(before, after, course, 2)).toBe(false);
    }
  });
});

test("the same activity cannot be changed twice concurrently in one browser cache", () => {
  const cache = {};
  const release = beginActivityCompletionChange(cache, "activity_1");
  expect(typeof release).toBe("function");
  expect(beginActivityCompletionChange(cache, "activity_1")).toBeNull();
  expect(typeof beginActivityCompletionChange(cache, "activity_2")).toBe("function");
  expect(typeof beginActivityCompletionChange({}, "activity_1")).toBe("function");
  release();
  expect(typeof beginActivityCompletionChange(cache, "activity_1")).toBe("function");
});

describe("call sites", () => {
  test("both controls gate the legacy event on the server response", () => {
    const page = readFileSync(new URL("../app/orgs/[orgslug]/(withmenu)/course/[courseuuid]/activity/[activityid]/activity.tsx", import.meta.url), "utf8");
    const session = readFileSync(new URL("../components/Objects/Activities/ActivitySession/SessionCompletion.tsx", import.meta.url), "utf8");
    expect(page).toMatch(/if \(didCompleteLegacyCourse[^\n]+\n\s+track\(AnalyticsEvent.CourseCompleted/);
    expect(session).toMatch(/if \(didCompleteLegacyCourse[^\n]+\n\s+track\(AnalyticsEvent.CourseCompleted/);
  });
});
