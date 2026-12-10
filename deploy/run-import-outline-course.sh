#!/bin/sh
# Keep the token out of shell traces as well as the child's argument list.
set +x
set -eu

service=learnhouse-outline-import-token
account=$(id -un)
if ! LEARNHOUSE_API_TOKEN=$(security find-generic-password -s "$service" -a "$account" -w 2>/dev/null) ||
  [ -z "$LEARNHOUSE_API_TOKEN" ]; then
  printf 'Keychain: %s\n' "$service" >&2
  exit 1
fi
export LEARNHOUSE_API_TOKEN

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec uv run --no-project --script "$script_dir/import-outline-course.py" "$@"
