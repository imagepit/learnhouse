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

if [ "$#" -ne 2 ] || { [ "$1" != --check-r2-object ] && [ "$1" != --diagnose-r2-object ]; }; then
  load_keychain LEARNHOUSE_API_TOKEN learnhouse-outline-import-token
  migration=0
  for argument in "$@"; do
    case "$argument" in
      --migrate-image-catalog|--migrate-image-catalog=*)
        migration=1
        break
        ;;
    esac
  done
  if [ "$migration" -eq 0 ]; then
    load_keychain OUTLINE_API_TOKEN outline-import-read-token
  fi
fi

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec uv run --no-project --script "$script_dir/import-outline-course.py" "$@"
