#!/bin/bash
# Runs this checkout's watch tests against the base branch, 3f851cd, to show which fail there and why. The work
# started on 236dc56; the base moved to 3f851cd, which changes only substreams.py. Sources/watch.py is copied in, so
# the old streams.py, manager.py, retro.py, subagents.py and workstream_review.py are what differ. It prints each
# test's result line and each failure's first error line, not the tracebacks. Takes about 3 minutes.
# Usage: scripts/probes/watch_base_check.sh, from the root of the checkout.
set -u
B=$(mktemp -d /tmp/mwb.XXXX)
trap 'rm -rf "$B"' EXIT
git archive 3f851cd Sources Tests | tar -x -C "$B"
cp Tests/test_watch.py Tests/test_workstream_terminals.py "$B/Tests/"
cp Sources/watch.py "$B/Sources/"
cd "$B" && /usr/bin/python3 -m unittest -v Tests.test_watch Tests.test_workstream_terminals.RefreshLockTests \
    Tests.test_workstream_terminals.WorkstreamTerminalsTests.test_prompt_skips_blockers_the_app_has_not_refreshed_lately 2>&1 |
    grep -E " \.\.\. |^(FAIL|ERROR):|^[A-Za-z]*Error: |^Ran |^FAILED|^OK" | cut -c1-250
