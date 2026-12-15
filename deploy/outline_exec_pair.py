"""Validate explicitly recorded lesson examples without running their code."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from markdown_it import MarkdownIt


FIELDS = ("id", "language", "source", "stdin", "runtimeVersion", "output")
MARKDOWN = MarkdownIt("commonmark").enable("table")


class ExecPairError(ValueError):
    pass


def unique_fields(items):
    values = {}
    for key, value in items:
        if key in values:
            raise ExecPairError("duplicate JSON field")
        values[key] = value
    return values


def read_pair(raw, *, verify=True):
    try:
        pair = json.loads(raw, object_pairs_hook=unique_fields)
    except json.JSONDecodeError:
        raise ExecPairError("invalid JSON") from None
    expected = set(FIELDS) | ({"sha256"} if verify else set())
    if not isinstance(pair, dict) or set(pair) != expected:
        raise ExecPairError("missing or unexpected fields")
    for key in FIELDS:
        value = pair[key]
        if key == "output" and value is None:
            continue
        if not isinstance(value, str) or re.search(r"[\ud800-\udfff]", value):
            raise ExecPairError(f"{key} must be valid Unicode text")
        pair[key] = value.replace("\r\n", "\n").replace("\r", "\n")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", pair["id"]):
        raise ExecPairError("invalid example ID")
    if not re.fullmatch(r"[a-z][a-z0-9_+-]{0,31}", pair["language"]):
        raise ExecPairError("invalid language token")
    if not pair["source"].strip() or not pair["runtimeVersion"].strip():
        raise ExecPairError("source and runtimeVersion must be nonempty")
    canonical = json.dumps([pair[key] for key in FIELDS], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if verify and pair["sha256"] != digest:
        raise ExecPairError(f"{pair['id']}: SHA-256 does not match the example")
    return {**pair, "sha256": digest}


def read_examples(markdown, tokens=None):
    if tokens is None:
        tokens = MARKDOWN.parse(markdown)
    lines = markdown.split("\n")
    examples = {}
    for token in tokens:
        if token.type != "fence" or token.info.strip().split()[:1] != ["lh-exec"]:
            continue
        start, end = token.map
        try:
            marker = re.escape(token.markup[0])
            closing = rf" {{0,3}}{marker}{{{len(token.markup)},}}[ \t]*"
            if token.level or token.info.strip() != "lh-exec":
                raise ExecPairError("use a standalone lh-exec fence without extra parameters")
            if end <= start + 1 or not re.fullmatch(closing, lines[end - 1]):
                raise ExecPairError("missing closing fence")
            pair = read_pair(token.content)
            if pair["id"] in examples:
                raise ExecPairError(f"duplicate example ID {pair['id']}")
            examples[pair["id"]] = pair
        except ExecPairError as error:
            raise ExecPairError(f"lh-exec line {start + 1}: {error}") from None
    return examples


def main():
    parser = argparse.ArgumentParser(description="Add SHA-256 to an lh-exec example JSON file.")
    parser.add_argument("example", type=Path, help="JSON file with all fields except sha256")
    args = parser.parse_args()
    try:
        pair = read_pair(args.example.read_text(encoding="utf-8"), verify=False)
    except (ExecPairError, OSError, UnicodeError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(pair, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
