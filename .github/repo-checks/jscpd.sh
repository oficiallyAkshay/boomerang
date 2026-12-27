#!/usr/bin/env bash
# Lists the copied code in the run summary. It warns; the workflow marks the
# step continue-on-error. The tool is installed outside the tree so its own
# files are never scanned.
set -euo pipefail

folder=".github/repo-checks"
tool="${RUNNER_TEMP:?}/jscpd-tool"
out="${RUNNER_TEMP}/jscpd"
mkdir -p "${tool}" "${out}"

cp "${folder}/package.json" "${folder}/package-lock.json" "${tool}/"
npm ci --ignore-scripts --no-audit --no-fund --prefix "${tool}"

"${tool}/node_modules/.bin/jscpd" --silent --reporters json --output "${out}" \
  --ignore "**/.git/**,**/node_modules/**,**/package-lock.json" .

base="${BASE_SHA:-}"
if [ -z "${base//0/}" ]; then
  base="$(git rev-parse --verify --quiet HEAD^ || true)"
fi
if [ -n "${base}" ]; then
  git diff --name-only "${base}" HEAD >"${out}/changed.txt"
else
  : >"${out}/changed.txt"
fi

python3 "${folder}/report.py" clones "${out}/jscpd-report.json" "${out}/changed.txt" \
  | tee --append "${GITHUB_STEP_SUMMARY:-/dev/null}"
