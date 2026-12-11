#!/bin/zsh
# Probes for the ready-to-merge signal. Each runs on a throwaway copy of the tree, never the worktree.
#   red      HEAD's tests against the base revision's Sources: the new tests must fail.
#   reoffer  HEAD with substreams.reoffer re-arming the old pr_green key: the denied-merge test must fail.
#   gated    HEAD with accept_messages ignoring the internal gated argument: the ready-card tests must fail.
# Usage: scripts/probes/ready-to-merge.sh red|reoffer|gated [base]
set -u
probe=$1 base=${2:-1fee65a}
root=$(git rev-parse --show-toplevel)
copy=$(mktemp -d)
trap 'rm -rf "$copy"' EXIT
cd "$root"
case $probe in
  red)
    git archive "$base" Sources | tar -x -C "$copy"
    git archive HEAD Tests | tar -x -C "$copy"
    cd "$copy" && python3 -m unittest Tests.test_proactive_manager ;;
  reoffer)
    git archive HEAD Sources Tests | tar -x -C "$copy"
    sed -i '' 's/f"pr_ready:{stream}:{url}", "0"/f"pr_green:{stream}:{url}", "0"/' "$copy/Sources/substreams.py"
    diff <(git show HEAD:Sources/substreams.py) "$copy/Sources/substreams.py"
    cd "$copy" && python3 -m unittest Tests.test_substreams ;;
  gated)
    git archive HEAD Sources Tests | tar -x -C "$copy"
    sed -i '' "s/allowed = ('ready',) if gated else ('status', 'next', 'reminder', 'rule')/allowed = ('status', 'next', 'reminder', 'rule', 'ready')/" "$copy/Sources/manager.py"
    diff <(git show HEAD:Sources/manager.py) "$copy/Sources/manager.py"
    cd "$copy" && python3 -m unittest Tests.test_proactive_manager ;;
  *) echo "Unknown probe: $probe" >&2; exit 2 ;;
esac
