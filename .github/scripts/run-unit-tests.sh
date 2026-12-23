#!/bin/bash
# Runs a build of Dolphin's unit tests and adds the result to the run's summary page.
# Usage: run-unit-tests.sh <label> <path to the tests program>
set -uo pipefail

LOG=$(mktemp)
"$2" --gtest_brief=1 2>&1 | tee "${LOG}"
STATUS=${PIPESTATUS[0]}

{
  echo "**$1 unit tests** (exit code ${STATUS})"
  echo '```'
  grep -E '^\[(==========|  PASSED  |  FAILED  |  SKIPPED )\]' "${LOG}" | tr -d '\r'
  echo '```'
} >> "${GITHUB_STEP_SUMMARY:-/dev/null}"

# A program that starts, does nothing and exits cleanly would otherwise pass.
if [ "${STATUS}" -eq 0 ] && ! grep -qE '^\[  PASSED  \] [1-9][0-9]* test' "${LOG}"; then
  echo "::error::$1: no tests ran"
  exit 1
fi
exit "${STATUS}"
