#!/usr/bin/env bash
# Single verification entry point, shared by local runs and CI: same commands,
# same tool versions (pinned in pyproject.toml, locked in uv.lock).
#
# Usage: scripts/dev/check.sh [all|lint|types|test] [pytest args...]
#
#   lint   ruff + bash -n + shellcheck over every *.sh
#   types  mypy over the workflow step and the Python scripts
#   test   pytest (extra arguments go to pytest; default: tests/)
#   all    lint, types, then test (default)
set -euo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$root"

command -v uv >/dev/null 2>&1 || {
  echo "error: uv is required (https://docs.astral.sh/uv/getting-started/installation/)" >&2
  exit 1
}

run() { uv run --locked -- "$@"; }

lint() {
  echo "==> lint"
  run ruff check .
  local scripts=()
  mapfile -t scripts < <(find . \( -path ./.git -o -path ./.venv \) -prune -o -type f -name '*.sh' -print | sort)
  local script
  for script in "${scripts[@]}"; do
    bash -n "$script"
  done
  run shellcheck "${scripts[@]}"
}

types() {
  echo "==> types"
  run mypy step/multirepo_implement scripts/python
}

tests() {
  echo "==> test"
  run python -m pytest "$@"
}

target="${1:-all}"
[ $# -gt 0 ] && shift
case "$target" in
  lint) lint ;;
  types) types ;;
  test) tests "$@" ;;
  all) lint && types && tests "$@" ;;
  *)
    echo "usage: $0 [all|lint|types|test] [pytest args...]" >&2
    exit 2
    ;;
esac
