// The first-load JS budget covers the routes learners and admins hit most, and
// the check fails if any of them lacks a positive budget.

import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

const budget = JSON.parse(readFileSync(new URL("../scripts/js-budget.json", import.meta.url), "utf8"));
const { TRACKED_ROUTES, measure } = await import("../scripts/check-js-budget.mjs");

describe("first-load JS budget", () => {
  test("every tracked route has a budget", () => {
    for (const route of TRACKED_ROUTES) expect(budget[route]).toBeGreaterThan(0);
  });

  test("budgets stay in a sane range (KB gzip)", () => {
    for (const kb of Object.values(budget)) {
      expect(kb).toBeGreaterThan(100);
      expect(kb).toBeLessThan(3000);
    }
  });
});

describe("first-load JS measurement", () => {
  const [missing, route] = TRACKED_ROUTES;
  let dir, manifest;

  beforeEach(() => {
    dir = mkdtempSync(join(tmpdir(), "js-budget-"));
    manifest = join(dir, "server/app", `${route}_client-reference-manifest.js`);
    mkdirSync(dirname(manifest), { recursive: true });
    writeFileSync(join(dir, "build-manifest.json"), JSON.stringify({
      rootMainFiles: ["root.js"], polyfillFiles: ["polyfill.js"],
    }));
    // Each file compresses to just over 1 KB.
    const chunk = " ".repeat(1024 * 1024);
    for (const file of ["root.js", "polyfill.js", "global.js", "seo.js", "layout.js", "page.js"]) {
      writeFileSync(join(dir, file), chunk);
    }
    writeFileSync(manifest, `(() => {
      const s = ["global.js", "seo.js", "layout.js", "page.js"];
      const r = (start, count) => s.slice(start, start + count);
      const m = { entryJSFiles: {
        "[project]/app/global-error": r(0, 1),
        "[project]/app/orgs/[orgslug]/@seo/error": r(1, 1),
        "[project]/app/layout": r(2, 1),
        "[project]/app${route}": r(2, 2)
      } };
      (globalThis.__RSC_MANIFEST ??= {})["${route}"] = m;
    })();`);
  });

  afterEach(() => rmSync(dir, { recursive: true }));

  test("counts all entries and shared files once even after a missing manifest", () => {
    const { sizes, errors } = measure(dir);
    expect(errors[missing]).toContain("client-reference-manifest.js");
    expect(sizes).toEqual({ [route]: 6 });
  });

  test("reports manifest execution failures", () => {
    writeFileSync(manifest, 'throw new Error("broken manifest")');
    expect(measure(dir).errors[route]).toContain("broken manifest");
  });

  test("requires a non-empty entry for the page itself", () => {
    for (const page of [{}, { [`[project]/app${route}`]: [] }]) {
      const entryJSFiles = { "[project]/app/layout": ["root.js"], ...page };
      writeFileSync(manifest, `globalThis.__RSC_MANIFEST = ${JSON.stringify({ [route]: { entryJSFiles } })}`);
      expect(measure(dir).errors[route]).toContain("entryJSFiles");
    }
  });

  test("requires non-empty rootMainFiles", () => {
    for (const build of [{}, { rootMainFiles: [] }]) {
      writeFileSync(join(dir, "build-manifest.json"), JSON.stringify(build));
      expect(measure(dir).errors[route]).toContain("rootMainFiles");
    }
  });

  test("reports missing chunks even if a previous build had them", () => {
    expect(measure(dir).sizes[route]).toBe(6);
    renameSync(join(dir, "seo.js"), join(dir, "moved.js"));
    const { sizes, errors } = measure(dir);
    expect(errors[route]).toContain("seo.js");
    expect(sizes[route]).toBeUndefined();
  });
});
