#!/usr/bin/env bash
# Fails only for a known hole this change adds: scans the base commit and the
# head, and compares. A hole already on the base branch never blocks. A scanner
# that crashes fails the step; it never reads as a pass.
set -euo pipefail

folder=".github/repo-checks"
work="${RUNNER_TEMP:?}/osv"
mkdir -p "${work}"

docker build --quiet --tag osv-scanner "${folder}" >/dev/null

scan() {
  local dir="$1" out="$2" code=0
  docker run --rm --volume "${dir}:/src" --workdir /src osv-scanner \
    scan source --recursive --format json . >"${out}" 2>"${out}.log" || code=$?
  case "${code}" in
    0 | 1) ;;
    128) echo '{"results":[]}' >"${out}" ;;
    *)
      cat "${out}.log" >&2
      echo "osv-scanner crashed with exit ${code}" >&2
      exit 1
      ;;
  esac
}

base="${BASE_SHA:-}"
if [ -z "${base//0/}" ]; then
  base="$(git rev-parse --verify --quiet HEAD^ || true)"
fi

if [ -n "${base}" ]; then
  git worktree add --detach "${work}/base" "${base}" >/dev/null
  scan "${work}/base" "${work}/base.json"
else
  echo '{"results":[]}' >"${work}/base.json"
fi
scan "${PWD}" "${work}/head.json"

python3 "${folder}/report.py" new-vulns "${work}/base.json" "${work}/head.json"
