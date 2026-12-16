import { describe, expect, test } from "bun:test";
import { completionHeading, getCourseCompletion } from "../lib/courses/imagepitCompletion.ts";
import { summarizeRuns } from "../components/Pages/Trail/trailStats.ts";

describe("learner course completion", () => {
  test("uses the enrollment status or read error before in-progress labels", () => {
    const status = (...reasons) => getCourseCompletion({ completion: { completed: !reasons.length, reasons } }, true);
    expect(completionHeading(status("incomplete", "paused"))).toBe("paused");
    expect(completionHeading(status("cancelled", "pending"))).toBe("cancelled");
    expect(completionHeading(status("failed", "unavailable"))).toBe("unavailable");
    expect(completionHeading(getCourseCompletion(null, true, true))).toBe("unavailable");
    expect(completionHeading(status("pending"))).toBe("inProgress");
    expect(completionHeading(status())).toBe("complete");
  });

  test("preserves every reason with all lessons done", () => {
    const reasons = ["incomplete", "not_submitted", "retrying", "pending", "failed", "unavailable", "paused", "cancelled"];
    const run = { completion: { completed: false, reasons } };
    expect(getCourseCompletion(run, true)).toEqual({ completed: false, reasons, source: "configured" });
  });

  test("displays the server's completed result even when local lesson counts differ", () => {
    const run = { completion: { completed: true, reasons: [] } };
    expect(getCourseCompletion(run, false)).toEqual({ completed: true, reasons: [], source: "configured" });
  });

  test("hides cached completion when reading the trail fails", () => {
    const run = { completion: { completed: true, reasons: [] } };
    expect(getCourseCompletion(run, true, true)).toEqual({
      completed: false, reasons: ["unavailable"], source: "unavailable",
    });
    expect(getCourseCompletion(null, true, true).completed).toBe(false);
  });

  test("retains legacy behavior for omitted and null completion", () => {
    expect(getCourseCompletion({}, true)).toEqual({ completed: true, reasons: [], source: "legacy" });
    expect(getCourseCompletion({ completion: null }, false)).toEqual({ completed: false, reasons: [], source: "legacy" });
  });

  test("treats invalid results and unrecognized reasons as needing confirmation", () => {
    expect(getCourseCompletion({ completion: {} }, true).completed).toBe(false);
    const run = { completion: { completed: false, reasons: ["pending", "future_reason", "pending"] } };
    expect(getCourseCompletion(run, true).reasons).toEqual(["pending", "unavailable"]);
  });

  test("keeps the trail's lesson counts while classifying a course with server completion", () => {
    const run = {
      course: { course_uuid: "course_abc" },
      course_total_steps: 2,
      steps: [{ complete: true }, { complete: true }],
    };
    const configured = { ...run, completion: { completed: false, reasons: ["pending"] } };
    expect(summarizeRuns({ runs: [configured] })[0]).toMatchObject({
      done: 2, total: 2, percent: 100, completed: false,
    });
    expect(summarizeRuns({ runs: [run] })[0].completed).toBe(true);
    expect(summarizeRuns({ runs: [run] }, true)[0].completed).toBe(false);
  });
});
