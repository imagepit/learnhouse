// Run with: node --test scripts/imagepit/upstream-touchpoints.test.mjs
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import {
  checkLedger,
  CATEGORIES,
  trialMerge,
  validateLedger,
} from "./upstream-touchpoints.mjs";

function run(cwd, ...args) {
  return execFileSync("git", args, { cwd, encoding: "utf8" }).trim();
}

function write(cwd, file, content) {
  fs.mkdirSync(path.dirname(path.join(cwd, file)), { recursive: true });
  fs.writeFileSync(path.join(cwd, file), content);
}

function makeRepo(changes) {
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(), "learnhouse-touchpoints-"));
  run(cwd, "init", "-q", "-b", "main");
  run(cwd, "config", "user.email", "test@example.invalid");
  run(cwd, "config", "user.name", "test");
  run(cwd, "config", "commit.gpgsign", "false");
  write(cwd, "upstream/a.ts", "export const a = 1;\n");
  write(cwd, "upstream/b.ts", "export const b = 1;\n");
  run(cwd, "add", "-A");
  run(cwd, "commit", "-q", "-m", "base");
  const base = run(cwd, "rev-parse", "HEAD");
  for (const [file, content] of Object.entries(changes)) {
    write(cwd, file, content);
  }
  run(cwd, "add", "-A");
  run(cwd, "commit", "-q", "--allow-empty", "-m", "fork");
  return { cwd, base };
}

function ledgerFor(base, { modified = [], added = [] } = {}) {
  return { base: { commit: base }, modified, added };
}

const pendingRow = (file) => ({
  path: file,
  feature: "test",
  category: CATEGORIES.pending,
  reason: "test",
});

test("passes when every change is listed", () => {
  const { cwd, base } = makeRepo({
    "upstream/a.ts": "// IMAGEPIT: hook\nexport const a = 2;\n",
    "imagepit/one.ts": "1\n",
    "imagepit/nested/two.ts": "2\n",
    "single.ts": "3\n",
  });
  const result = checkLedger({
    cwd,
    ledger: ledgerFor(base, {
      modified: [{ ...pendingRow("upstream/a.ts"), category: CATEGORIES.hook }],
      added: [
        { path: "imagepit/", feature: "test" },
        { path: "single.ts", feature: "test" },
      ],
    }),
  });
  assert.equal(result.ok, true, JSON.stringify(result));
});

test("reports a modified upstream file missing from the ledger", () => {
  const { cwd, base } = makeRepo({ "upstream/a.ts": "changed\n" });
  const result = checkLedger({ cwd, ledger: ledgerFor(base) });
  assert.equal(result.ok, false);
  assert.deepEqual(result.unlistedModified, ["upstream/a.ts"]);
});

test("reports an added file missing from the ledger", () => {
  const { cwd, base } = makeRepo({ "imagepit/one.ts": "1\n" });
  const result = checkLedger({ cwd, ledger: ledgerFor(base) });
  assert.equal(result.ok, false);
  assert.deepEqual(result.unlistedAdded, ["imagepit/one.ts"]);
});

test("reports ledger rows that no longer match a change", () => {
  const { cwd, base } = makeRepo({ "imagepit/one.ts": "1\n" });
  const result = checkLedger({
    cwd,
    ledger: ledgerFor(base, {
      modified: [pendingRow("upstream/b.ts")],
      added: [
        { path: "imagepit/", feature: "test" },
        { path: "gone.ts", feature: "test" },
        { path: "empty/", feature: "test" },
      ],
    }),
  });
  assert.equal(result.ok, false);
  assert.deepEqual(result.staleRows, ["upstream/b.ts", "gone.ts", "empty/"]);
});

test("a folder row covers added files but never modified upstream files", () => {
  const { cwd, base } = makeRepo({
    "upstream/a.ts": "changed\n",
    "upstream/new.ts": "new\n",
  });
  const result = checkLedger({
    cwd,
    ledger: ledgerFor(base, {
      added: [{ path: "upstream/", feature: "test" }],
    }),
  });
  assert.equal(result.ok, false);
  assert.deepEqual(result.unlistedModified, ["upstream/a.ts"]);
  assert.deepEqual(result.unlistedAdded, []);
});

test("reports a hook file without the IMAGEPIT: marker", () => {
  const { cwd, base } = makeRepo({ "upstream/a.ts": "changed\n" });
  const result = checkLedger({
    cwd,
    ledger: ledgerFor(base, {
      modified: [{ ...pendingRow("upstream/a.ts"), category: CATEGORIES.hook }],
    }),
  });
  assert.equal(result.ok, false);
  assert.deepEqual(result.missingMarkers, ["upstream/a.ts"]);
});

test("rejects malformed ledgers", () => {
  assert.deepEqual(
    validateLedger({ base: { commit: "abc" }, modified: [], added: [] }),
    ["base.commit must be a full 40-character commit SHA"]
  );
  const problems = validateLedger({
    base: { commit: "0".repeat(40) },
    modified: [
      { path: "dir/", feature: "x", category: CATEGORIES.pending, reason: "x" },
      {
        path: "package.json",
        feature: "x",
        category: CATEGORIES.hook,
        reason: "x",
      },
      { path: "a.ts", feature: "x", category: "unknown", reason: "x" },
    ],
    added: [{ path: "b.ts" }],
  });
  assert.equal(problems.length, 4, problems.join("\n"));
});

test("trial merge lists conflicts without touching the work tree", () => {
  const { cwd, base } = makeRepo({ "upstream/a.ts": "fork\n" });
  const forkHead = run(cwd, "rev-parse", "HEAD");
  run(cwd, "branch", "upstream-next", base);
  run(cwd, "switch", "-q", "upstream-next");
  write(cwd, "upstream/a.ts", "upstream\n");
  write(cwd, "upstream/b.ts", "upstream b\n");
  run(cwd, "commit", "-q", "-am", "upstream");
  run(cwd, "switch", "-q", "main");
  const result = trialMerge({ cwd, ref: "upstream-next" });
  assert.deepEqual(result.conflicts, ["upstream/a.ts"]);
  assert.equal(run(cwd, "rev-parse", "HEAD"), forkHead);
  assert.equal(run(cwd, "status", "--porcelain"), "");
});

test("trial merge explains a missing ref", () => {
  const { cwd } = makeRepo({});
  assert.throws(() => trialMerge({ cwd, ref: "9.9.9" }), /git fetch upstream --tags/);
});

test("trial merge does not quote non-ASCII conflict paths", () => {
  const { cwd, base } = makeRepo({ "upstream/日本語.txt": "fork\n" });
  run(cwd, "branch", "upstream-next", base);
  run(cwd, "switch", "-q", "upstream-next");
  write(cwd, "upstream/日本語.txt", "upstream\n");
  run(cwd, "add", "-A");
  run(cwd, "commit", "-q", "-m", "upstream");
  run(cwd, "switch", "-q", "main");
  const result = trialMerge({ cwd, ref: "upstream-next" });
  assert.deepEqual(result.conflicts, ["upstream/日本語.txt"]);
});

test("checkLedger throws when base.commit is not an ancestor of HEAD", () => {
  const { cwd } = makeRepo({});
  run(cwd, "checkout", "-q", "--orphan", "other-base");
  write(cwd, "other.txt", "x\n");
  run(cwd, "add", "-A");
  run(cwd, "commit", "-q", "-m", "orphan");
  const orphanBase = run(cwd, "rev-parse", "HEAD");
  run(cwd, "switch", "-q", "main");
  assert.throws(
    () => checkLedger({ cwd, ledger: ledgerFor(orphanBase) }),
    /is not an ancestor of HEAD/
  );
});
