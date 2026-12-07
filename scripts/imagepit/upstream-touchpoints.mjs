#!/usr/bin/env node
// Compares the IMAGEPIT upstream-touchpoint ledger with the actual diff
// against the upstream LearnHouse base, and measures merge conflicts against a
// newer upstream ref. Uses only Node built-ins and git so CI can run it
// without installing dependencies.
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const CATEGORIES = Object.freeze({
  hook: "差し込み口",
  upstreamFix: "本家の不具合修正",
  behavior: "挙動の変更",
  pending: "移設予定",
});

const CATEGORY_VALUES = new Set(Object.values(CATEGORIES));
const MARKER = "IMAGEPIT:";
// Files that cannot hold a comment, so they can never be a marked hook.
const UNCOMMENTABLE =
  /(\.json|\.lock|\.png|\.jpe?g|\.gif|\.svg|\.webp|\.ico)$/i;

/**
 * Runs git in the given directory and returns stdout.
 *
 * @param {string} cwd repository directory.
 * @param {string[]} args git arguments.
 * @param {{ allowedStatus?: number[] }} options exit codes treated as success.
 * @returns {{ stdout: string, status: number }}
 */
function git(cwd, args, { allowedStatus = [0] } = {}) {
  try {
    const stdout = execFileSync("git", args, {
      cwd,
      encoding: "utf8",
      maxBuffer: 64 * 1024 * 1024,
      stdio: ["ignore", "pipe", "pipe"],
    });
    return { stdout, status: 0 };
  } catch (error) {
    if (
      typeof error.status === "number" &&
      allowedStatus.includes(error.status)
    ) {
      return { stdout: String(error.stdout ?? ""), status: error.status };
    }
    const stderr = String(error.stderr ?? "").trim();
    throw new Error(`git ${args.join(" ")} failed: ${stderr || error.message}`);
  }
}

/**
 * Reads and validates the ledger file.
 *
 * @param {string} ledgerPath absolute path of the ledger JSON.
 * @returns {object} parsed ledger.
 */
export function readLedger(ledgerPath) {
  const ledger = JSON.parse(fs.readFileSync(ledgerPath, "utf8"));
  const problems = validateLedger(ledger);
  if (problems.length > 0) {
    throw new Error(
      `Invalid ledger ${ledgerPath}:\n- ${problems.join("\n- ")}`
    );
  }
  return ledger;
}

/**
 * Checks the ledger shape and returns human readable problems.
 *
 * @param {object} ledger parsed ledger.
 * @returns {string[]} problems; empty when valid.
 */
export function validateLedger(ledger) {
  const problems = [];
  if (!ledger?.base?.commit || !/^[0-9a-f]{40}$/.test(ledger.base.commit)) {
    problems.push("base.commit must be a full 40-character commit SHA");
  }
  if (!Array.isArray(ledger?.modified)) {
    problems.push("modified must be an array");
  }
  if (!Array.isArray(ledger?.added)) {
    problems.push("added must be an array");
  }
  if (problems.length > 0) {
    return problems;
  }
  const seen = new Set();
  for (const entry of ledger.modified) {
    const where = `modified ${entry?.path ?? "(no path)"}`;
    if (typeof entry?.path !== "string" || entry.path === "") {
      problems.push(`${where}: path is required`);
      continue;
    }
    if (entry.path.endsWith("/")) {
      problems.push(`${where}: folder rows are not allowed for modified files`);
    }
    if (seen.has(`M:${entry.path}`)) {
      problems.push(`${where}: duplicated`);
    }
    seen.add(`M:${entry.path}`);
    for (const field of ["feature", "category", "reason"]) {
      if (typeof entry[field] !== "string" || entry[field] === "") {
        problems.push(`${where}: ${field} is required`);
      }
    }
    if (entry.category && !CATEGORY_VALUES.has(entry.category)) {
      problems.push(`${where}: unknown category ${entry.category}`);
    }
    if (entry.category === CATEGORIES.hook && UNCOMMENTABLE.test(entry.path)) {
      problems.push(
        `${where}: a file that cannot hold a comment cannot be ${CATEGORIES.hook}`
      );
    }
  }
  for (const entry of ledger.added) {
    const where = `added ${entry?.path ?? "(no path)"}`;
    if (typeof entry?.path !== "string" || entry.path === "") {
      problems.push(`${where}: path is required`);
      continue;
    }
    if (seen.has(`A:${entry.path}`)) {
      problems.push(`${where}: duplicated`);
    }
    seen.add(`A:${entry.path}`);
    if (typeof entry.feature !== "string" || entry.feature === "") {
      problems.push(`${where}: feature is required`);
    }
  }
  return problems;
}

/**
 * Lists the files changed between the base and HEAD.
 *
 * @param {string} cwd repository directory.
 * @param {string} base base commit.
 * @returns {{ modified: string[], added: string[], deleted: string[] }}
 */
export function diffAgainstBase(cwd, base) {
  const { stdout } = git(cwd, [
    "diff",
    "--no-renames",
    "--name-status",
    "-z",
    base,
    "HEAD",
  ]);
  const parts = stdout.split("\0").filter((part) => part !== "");
  const result = { modified: [], added: [], deleted: [] };
  for (let index = 0; index < parts.length; index += 2) {
    const status = parts[index];
    const file = parts[index + 1];
    if (status === "A") {
      result.added.push(file);
    } else if (status === "D") {
      result.deleted.push(file);
    } else {
      result.modified.push(file);
    }
  }
  return result;
}

/**
 * Compares the ledger with the diff and the marker comments.
 *
 * @param {{ cwd: string, ledger: object }} input repository and ledger.
 * @returns {object} check result; `ok` is false when anything is reported.
 */
export function checkLedger({ cwd, ledger }) {
  const ancestor = git(
    cwd,
    ["merge-base", "--is-ancestor", ledger.base.commit, "HEAD"],
    { allowedStatus: [0, 1] }
  );
  if (ancestor.status !== 0) {
    throw new Error(
      `base.commit (${ledger.base.commit}) is not an ancestor of HEAD. Update base in scripts/imagepit/upstream-touchpoints.json.`
    );
  }
  const diff = diffAgainstBase(cwd, ledger.base.commit);
  const modifiedRows = new Map(
    ledger.modified.map((entry) => [entry.path, entry])
  );
  const fileRows = new Set(
    ledger.added
      .filter((entry) => !entry.path.endsWith("/"))
      .map((entry) => entry.path)
  );
  const folderRows = ledger.added
    .filter((entry) => entry.path.endsWith("/"))
    .map((entry) => entry.path);
  const folderOrder = [...folderRows].sort(
    (left, right) => right.length - left.length
  );

  const unlistedModified = diff.modified.filter(
    (file) => !modifiedRows.has(file)
  );
  const usedFiles = new Set();
  const usedFolders = new Set();
  const unlistedAdded = [];
  for (const file of diff.added) {
    if (fileRows.has(file)) {
      usedFiles.add(file);
      continue;
    }
    const folder = folderOrder.find((row) => file.startsWith(row));
    if (folder) {
      usedFolders.add(folder);
    } else {
      unlistedAdded.push(file);
    }
  }
  const changed = new Set(diff.modified);
  const staleRows = [
    ...ledger.modified
      .filter((entry) => !changed.has(entry.path))
      .map((entry) => entry.path),
    ...[...fileRows].filter((file) => !usedFiles.has(file)),
    ...folderRows.filter((folder) => !usedFolders.has(folder)),
  ];
  const missingMarkers = ledger.modified
    .filter(
      (entry) => entry.category === CATEGORIES.hook && changed.has(entry.path)
    )
    .filter((entry) => {
      const content = fs.readFileSync(path.join(cwd, entry.path), "utf8");
      return !content.includes(MARKER);
    })
    .map((entry) => entry.path);

  return {
    ok:
      unlistedModified.length === 0 &&
      unlistedAdded.length === 0 &&
      staleRows.length === 0 &&
      missingMarkers.length === 0 &&
      diff.deleted.length === 0,
    counts: { modified: diff.modified.length, added: diff.added.length },
    unlistedModified,
    unlistedAdded,
    deleted: diff.deleted,
    staleRows,
    missingMarkers,
  };
}

/**
 * Counts ledger rows by category and feature, expanding folder rows into the
 * added files they cover.
 *
 * @param {{ cwd: string, ledger: object }} input repository and ledger.
 * @returns {object} report.
 */
export function reportLedger({ cwd, ledger }) {
  const diff = diffAgainstBase(cwd, ledger.base.commit);
  const byCategory = {};
  const modifiedByFeature = {};
  for (const entry of ledger.modified) {
    byCategory[entry.category] = (byCategory[entry.category] ?? 0) + 1;
    modifiedByFeature[entry.feature] =
      (modifiedByFeature[entry.feature] ?? 0) + 1;
  }
  const addedByFeature = {};
  const folderRows = ledger.added
    .filter((entry) => entry.path.endsWith("/"))
    .sort((left, right) => right.path.length - left.length);
  for (const file of diff.added) {
    const row =
      ledger.added.find((entry) => entry.path === file) ??
      folderRows.find((entry) => file.startsWith(entry.path));
    const feature = row?.feature ?? "(台帳にない)";
    addedByFeature[feature] = (addedByFeature[feature] ?? 0) + 1;
  }
  return {
    base: ledger.base.commit,
    modified: ledger.modified.length,
    added: diff.added.length,
    byCategory,
    modifiedByFeature,
    addedByFeature,
  };
}

/**
 * Counts the files that would conflict when merging `ref` into HEAD, without
 * touching the working tree, index or refs.
 *
 * @param {{ cwd: string, ref: string }} input repository and upstream ref.
 * @returns {{ ref: string, conflicts: string[] }}
 */
export function trialMerge({ cwd, ref }) {
  const exists = git(
    cwd,
    ["rev-parse", "--verify", "--quiet", `${ref}^{commit}`],
    {
      allowedStatus: [0, 1],
    }
  );
  if (exists.status !== 0) {
    throw new Error(`${ref} was not found. Run "git fetch upstream --tags" first.`);
  }
  const { stdout, status } = git(
    cwd,
    ["-c", "core.quotePath=false", "merge-tree", "--write-tree", "--name-only", "HEAD", ref],
    { allowedStatus: [0, 1] }
  );
  if (status === 0) {
    return { ref, conflicts: [] };
  }
  const lines = stdout.split("\n");
  const conflicts = [];
  for (const line of lines.slice(1)) {
    if (line === "") {
      break;
    }
    conflicts.push(line);
  }
  return { ref, conflicts: [...new Set(conflicts)] };
}

/**
 * Formats a check result for the console.
 *
 * @param {object} result output of checkLedger.
 * @returns {string} text.
 */
export function formatCheck(result) {
  const lines = [
    `Base diff: ${result.counts.modified} modified, ${result.counts.added} added`,
  ];
  const sections = [
    [
      "Modified upstream files missing from the ledger",
      result.unlistedModified,
    ],
    ["Added files missing from the ledger", result.unlistedAdded],
    ["Deleted upstream files (not supported by the ledger)", result.deleted],
    ["Ledger rows with no matching change", result.staleRows],
    [`Hook files without an "${MARKER}" comment`, result.missingMarkers],
  ];
  for (const [title, items] of sections) {
    if (items.length > 0) {
      lines.push(
        `${title} (${items.length}):`,
        ...items.map((item) => `  - ${item}`)
      );
    }
  }
  lines.push(
    result.ok
      ? "OK: the ledger matches the diff."
      : "FAILED: update scripts/imagepit/upstream-touchpoints.json."
  );
  return lines.join("\n");
}

function repositoryRoot(cwd) {
  return git(cwd, ["rev-parse", "--show-toplevel"]).stdout.trim();
}

function main(argv) {
  const [command, ...rest] = argv;
  const cwd = repositoryRoot(process.cwd());
  const ledgerPath = path.join(
    cwd,
    "scripts/imagepit/upstream-touchpoints.json"
  );
  if (command === "check") {
    const result = checkLedger({ cwd, ledger: readLedger(ledgerPath) });
    console.log(formatCheck(result));
    return result.ok ? 0 : 1;
  }
  if (command === "report") {
    console.log(
      JSON.stringify(
        reportLedger({ cwd, ledger: readLedger(ledgerPath) }),
        null,
        2
      )
    );
    return 0;
  }
  if (command === "trial-merge") {
    const ref = rest[0];
    if (!ref) {
      console.error("Usage: upstream-touchpoints.mjs trial-merge <ref>");
      return 2;
    }
    const result = trialMerge({ cwd, ref });
    console.log(
      `Conflicting files when merging ${ref}: ${result.conflicts.length}`
    );
    for (const file of result.conflicts) {
      console.log(`  - ${file}`);
    }
    return 0;
  }
  console.error(
    "Usage: upstream-touchpoints.mjs <check|report|trial-merge <ref>>"
  );
  return 2;
}

if (
  process.argv[1] &&
  fileURLToPath(import.meta.url) === path.resolve(process.argv[1])
) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
