#!/bin/zsh
# Probes for the ready-to-merge signal. Each runs on a throwaway copy of the tree, never the worktree.
#   red      HEAD's tests against the base revision's Sources: the new tests must fail.
#   reoffer  HEAD with substreams.reoffer re-arming the old pr_green key: the denied-merge test must fail.
#   gated    HEAD with accept_messages ignoring the internal gated argument: the ready-card tests must fail.
#   cached   HEAD's tests against fcb69b6's manager.py, which skipped git for a verified head: the two
#            recheck tests must fail.
#   notify   HEAD with notifyReady's old-key carry-over and on-screen trimming removed: the upgrade and
#            trimming Swift tests must fail. The copy clones .build so packages resolve offline.
# Usage: scripts/probes/ready-to-merge.sh red|reoffer|gated|cached|notify [base]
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
  cached)
    git archive HEAD Sources Tests | tar -x -C "$copy"
    git show fcb69b6:Sources/manager.py > "$copy/Sources/manager.py"
    cd "$copy" && python3 -m unittest \
      Tests.test_proactive_manager.ProactiveTests.test_revision_is_rechecked_on_every_poll_of_a_signalled_head \
      Tests.test_workstream_review.ReviewerTests.test_pull_messages_reads_a_real_stream_row ;;
  notify)
    git archive HEAD | tar -x -C "$copy"
    cp -cR .build "$copy/.build"
    sed -i '' -e 's|if let head = message.head, !head.isEmpty, presented.contains("ready/\\(message.id)/\\(message.revision)") {|if false {|' \
      -e 's|return Array(rest.suffix(max(0, limit - kept.count))) + kept|return Array(presented.suffix(limit))|' \
      "$copy/Sources/AttentionNotifications.swift"
    diff <(git show HEAD:Sources/AttentionNotifications.swift) "$copy/Sources/AttentionNotifications.swift"
    cd "$copy" && swift test --filter ReadyNotificationTests 2>&1 | grep -E '^(✔|✘) Test' ;;
  *) echo "Unknown probe: $probe" >&2; exit 2 ;;
esac
