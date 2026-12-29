#!/usr/bin/env bash
# Keep the installed CLI version explicit; never download or update tools in a hook.
SPEC_HARNESS_VERSION=v0.4.0
SPEC_HARNESS="/Users/imagepit/github-runners/_tools/spec-harness/$SPEC_HARNESS_VERSION/bin/spec-harness"
LEDGER="scripts/imagepit/upstream-touchpoints.json"
RULES="scripts/imagepit/rules.md"
FEATURES="docs/imagepit/spec.md"
ALLOW_UNTESTED="scripts/imagepit/allow-untested.txt"
set -uo pipefail

hook=false
case "${1:-}" in
  --hook) hook=true; shift ;;
esac
if [ "$#" -ne 0 ]; then
  echo "Usage: $0 [--hook]" >&2
  exit 1
fi
unavailable() {
  echo "imagepit-harness: 未実施: $*" >&2
  if [ "${CI+x}" = x ] || [ "$hook" = false ]; then exit 1; fi
  exit 0
}
root="$(git rev-parse --show-toplevel)" || unavailable 'Gitのルートを取得できません'
cd "$root" || unavailable 'Gitのルートへ移動できません'
command -v python3 >/dev/null 2>&1 || unavailable 'python3がありません'

# -c leaves stdin available for Claude Code Stop JSON (session_id).
exec python3 -c '
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

tool, mode, ledger, rules, allow_untested, features = sys.argv[1:]
hook = mode == "true"
strict = "CI" in os.environ or not hook

def git(*args):
    return subprocess.check_output(["git", *args], text=True, stderr=subprocess.PIPE).strip()

def unavailable(reason):
    print("imagepit-harness: 未実施: " + reason, file=sys.stderr)
    return 1 if strict else 0

def unknown_features():
    """Ledger feature names missing from the first column of the feature table, with their paths."""
    lines = iter(Path(features).read_text(encoding="utf-8").splitlines())
    if "## 独自機能の一覧" not in lines:  # Consumes the lines up to the heading.
        raise ValueError(features + " に「独自機能の一覧」がありません")
    known = set()
    for line in lines:
        if line.startswith("#"):
            break
        if line.startswith("|"):
            known.add(line.split("|")[1].strip())
    known -= {"機能", "---"}
    if not known:
        raise ValueError(features + " の「独自機能の一覧」に機能がありません")
    data = json.loads(Path(ledger).read_text(encoding="utf-8"))
    unknown = {}
    for row in data["modified"] + data["added"]:
        for name in row["feature"].split(" / "):
            if name.strip() not in known:
                unknown.setdefault(name.strip(), []).append(row["path"])
    return unknown

def main():
    session = os.environ.get("CLAUDE_SESSION_ID", "")
    if hook and not sys.stdin.isatty():
        payload = sys.stdin.read()
        if payload.strip():
            try:
                value = json.loads(payload).get("session_id")
                if isinstance(value, str) and value:
                    session = value
            except (ValueError, AttributeError):
                pass  # Missing session IDs must never share a global bypass counter.

    common = Path(git("rev-parse", "--git-common-dir")).resolve() / "imagepit-harness"
    key = hashlib.sha256(session.encode()).hexdigest() if session else None

    def record(violations):
        if not hook:
            return False
        if not violations and (not key or not common.exists()):
            return False
        common.mkdir(parents=True, exist_ok=True)
        # Serialize counter updates and JSONL appends across worktrees/Stop processes.
        with (common / "state.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = common / ("session-" + key + ".json") if key else None
            count = 0
            if state and state.exists():
                try:
                    count = int(json.loads(state.read_text()).get("consecutive", 0))
                except (ValueError, TypeError):
                    count = 0
            attempt = count + 1
            released = bool(key and attempt >= 4)
            if state:
                # A pass, an unavailable check, or the fourth attempt breaks the streak.
                state.write_text(json.dumps({"consecutive": attempt if violations and not released else 0}) + "\n")
            if violations:
                with (common / "rejections.log").open("a") as log:
                    for name, identifiers in violations:
                        log.write(json.dumps({
                            "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                            "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
                            "check": name,
                            "identifiers": identifiers,
                            "session": key,
                            "attempt": attempt if key else None,
                            "action": "released" if released and not strict else "rejected",
                        }, ensure_ascii=False) + "\n")
            return released and not strict

    if not os.access(tool, os.X_OK):
        record([])
        return unavailable("固定CLIが実行できません: " + tool)

    checks = [
        ("fork-touchpoints", ["eval", "fork-touchpoints", "check", "--ledger", ledger] + (["--working-tree"] if hook else [])),
        ("rule-trace", ["eval", "rule-trace", "--rules", rules, "--allow-untested-file", allow_untested]),
    ]
    violations, errors = [], []
    for name, args in checks:
        try:
            result = subprocess.run([tool, *args], capture_output=True, text=True, timeout=45)
        except (OSError, subprocess.TimeoutExpired) as error:
            errors.append(name + ": " + str(error))
            continue
        if result.returncode == 0:
            continue
        reason = result.stderr.strip() or result.stdout.strip() or "理由の出力なし"
        if result.returncode != 2:
            errors.append(f"{name} (exit {result.returncode}): {reason}")
            continue
        print(name + ":\n" + reason, file=sys.stderr)
        identifiers = []
        try:
            data = json.loads(result.stdout)
            if name == "fork-touchpoints":
                for field in ("unlistedModified", "unlistedAdded", "deleted", "staleRows", "missingMarkers"):
                    identifiers.extend(data.get(field, []))
            else:
                identifiers = [row["id"] for row in data["rules"] if row["status"] != "matched" and not row["excluded"]]
        except (ValueError, KeyError, TypeError):
            identifiers = [reason]
        violations.append((name, identifiers or [reason]))
    try:
        unknown = unknown_features()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        errors.append("feature-names: " + str(error))
    else:
        if unknown:
            print("feature-names:\n台帳の機能名が、" + features + " の「独自機能の一覧」にありません。一覧の名前を使うか、新しい機能なら一覧に行を足してください。", file=sys.stderr)
            for name, paths in unknown.items():
                print("  " + name + ": " + ", ".join(paths), file=sys.stderr)
            violations.append(("feature-names", list(unknown)))

    for error in errors:
        print("imagepit-harness: 未実施: " + error, file=sys.stderr)
    released = record(violations)
    if violations:
        if released:
            print("imagepit-harness: 同じセッションの4回目の差し戻しを記録し、今回は停止を許可します。違反は未解消です。", file=sys.stderr)
            return 0
        return 2
    return 1 if errors and strict else 0

try:
    sys.exit(main())
except (OSError, subprocess.SubprocessError) as error:
    sys.exit(unavailable(str(error)))
' "$SPEC_HARNESS" "$hook" "$LEDGER" "$RULES" "$ALLOW_UNTESTED" "$FEATURES"
