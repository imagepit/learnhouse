#!/bin/sh
# Keep credentials out of shell traces as well as the child's argument list.
set +x
set -eu

account=$(id -un)
load_keychain() {
  if ! credential=$(security find-generic-password -s "$2" -a "$account" -w 2>/dev/null) ||
    [ -z "$credential" ]; then
    printf '%s\n' "$2" >&2
    exit 1
  fi
  export "$1=$credential"
  unset credential
}

load_keychain LEARNHOUSE_API_TOKEN learnhouse-outline-import-token
load_keychain OUTLINE_API_TOKEN outline-import-read-token
load_keychain LEARNHOUSE_OUTLINE_R2_ACCESS_KEY_ID learnhouse-outline-r2-access-key-id
load_keychain LEARNHOUSE_OUTLINE_R2_SECRET_ACCESS_KEY learnhouse-outline-r2-secret-access-key

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec uv run --no-project --script "$script_dir/import-outline-course.py" "$@"
