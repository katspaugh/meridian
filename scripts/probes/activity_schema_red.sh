#!/bin/sh
# Run Tests/test_activity_schema.py against the Sources of an earlier commit (default 3f851cd, the parent of
# the change), to show that the tests fail without it. That commit has no activity_schema module, so a stand-in
# supplies only the names the tests use: shutil, sqlite3, trace, LATEST, no migrations, and a step() and a
# migrate() that do nothing. Its database() never calls it.
# Prints each failing test with the last line of its traceback; set FULL=1 for the whole unittest output.
# Usage: scripts/probes/activity_schema_red.sh [COMMIT]
set -u
base=${1:-3f851cd}
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
git archive "$base" Sources | tar -x -C "$dir"
mkdir "$dir/Tests"
cp Tests/test_activity_schema.py Tests/activity_schema_v0.sql "$dir/Tests/"
[ -e "$dir/Sources/activity_schema.py" ] && { echo "$base already has activity_schema.py"; exit 1; }
printf 'import shutil\nimport sqlite3\n\nimport workstream_log as trace\n\nLATEST = 1\nMIGRATIONS = {1: lambda db: None}\n\n\ndef step(name):\n    pass\n\n\ndef migrate(db, path):\n    pass\n' > "$dir/Sources/activity_schema.py"
echo "Sources from $(git rev-parse --short "$base") with a stand-in activity_schema; Tests from the working tree (HEAD $(git rev-parse --short HEAD))"
cd "$dir" && /usr/bin/python3 -m unittest discover -s Tests -p test_activity_schema.py > "$dir/output" 2>&1
code=$?
if [ -n "${FULL:-}" ]; then
    cat "$dir/output"
else
    # A traceback ends with its exception line, just before the next separator or the summary.
    awk '/^(FAIL|ERROR):/ { print; last = "" } /^[A-Za-z0-9_.]*(Error|Exception|Stop)(:|$)/ { last = $0 }
         /^(=+|-+)$/ && last != "" { print "    " last; last = "" } /^(Ran |OK|FAILED)/ { print }' "$dir/output"
fi
echo "exit=$code"
