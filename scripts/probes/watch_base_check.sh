#!/bin/bash
# Runs this checkout's watch tests against the commit before watch, 236dc56, to show which fail there and why.
# Sources/watch.py is copied in, so only the old streams.py, manager.py and retro.py differ. Takes about 3 minutes.
# Usage: scripts/probes/watch_base_check.sh, from the root of the checkout.
set -u
B=$(mktemp -d /tmp/mwb.XXXX)
trap 'rm -rf "$B"' EXIT
git archive 236dc56 Sources Tests | tar -x -C "$B"
cp Tests/test_watch.py Tests/test_workstream_terminals.py "$B/Tests/"
cp Sources/watch.py "$B/Sources/"
cd "$B" && /usr/bin/python3 -m unittest -v Tests.test_watch Tests.test_workstream_terminals.RefreshLockTests \
    Tests.test_workstream_terminals.WorkstreamTerminalsTests.test_prompt_skips_blockers_the_app_has_not_refreshed_lately 2>&1 |
    grep -E " \.\.\. |^(FAIL|ERROR):|^[A-Za-z]*Error: |^Ran |^FAILED|^OK" | cut -c1-250
