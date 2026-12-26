#!/bin/sh
# Every Python test file, several at a time, each in its own process. Logs stay in LOGS.
#   scripts/run-python-tests.sh [LOGS]
# JOBS sets how many run at once (default 5).
# One run at a time on this Mac: agents in several worktrees test at once, and together they made it crawl.
set -u
if [ -z "${MERIDIAN_TESTS_LOCKED:-}" ]; then
    lock=/tmp/meridian-python-tests-$(id -u).lock
    /usr/bin/lockf -s -k -t 0 "$lock" true || echo "Waiting for another test run to finish…"
    MERIDIAN_TESTS_LOCKED=1 exec /usr/bin/lockf -k "$lock" "$0" "$@"
fi
cd "$(dirname "$0")/.." || exit 1
LOGS=${1:-$(mktemp -d)}
export LOGS
mkdir -p "$LOGS"
rm -f "$LOGS"/test_*.log "$LOGS"/test_*.failed
# Built once here, and no module builds again beside the others (Tests/core_binary.py). 75: there is no cargo.
unset MERIDIAN_TESTS_BUILT
/usr/bin/python3 Tests/core_binary.py
case $? in
    0) export MERIDIAN_TESTS_BUILT=1 ;;
    75) ;;
    *) exit 1 ;;
esac
# The largest files take longest, so they start first.
ls -S Tests | grep '^test_.*\.py$' | xargs -P "${JOBS:-5}" -n 1 sh -c '
    /usr/bin/python3 -m unittest discover -s Tests -p "$0" > "$LOGS/$0.log" 2>&1 || : > "$LOGS/$0.failed"' || {
    echo "The test run was cut short. Logs: $LOGS"; exit 1; }
cat "$LOGS"/test_*.log | awk '/^Ran /{ran += $2} match($0, /skipped=[0-9]+/){skipped += substr($0, RSTART + 8, RLENGTH - 8)}
    END {print ran + 0 " tests ran, " skipped + 0 " skipped"}'
for failed in "$LOGS"/test_*.failed; do
    [ -e "$failed" ] || { echo "All files passed. Logs: $LOGS"; exit 0; }
    echo "FAILED: $(basename "$failed" .failed)"
done
echo "Logs: $LOGS"
exit 1
