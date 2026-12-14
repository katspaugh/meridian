#!/bin/sh
# Live proof for the ready-to-merge signal and Retro on the installed app. Run from the worktree the app was
# built from. Usage: scripts/probes/live-ready-proof.sh BUILD_APP [WITHDRAW_URL KEEP_URL] [retro]
#   BUILD_APP      the Meridian.app that build.sh produced and that was copied to /Applications
#   WITHDRAW_URL   a pull request whose ready card this probe takes down for one poll: it runs the installed
#                  `streams.py pulls KEEP_URL` alone, so every other linked pull request has no details this poll
#                  and its card is withdrawn; the app's next minute poll restores it.
#   retro          also run `streams.py bot-run retro manual`, which consults the Retro agent once.
# Read-only otherwise. Prints each command (set -x) and its unedited output.
set -u
build=$1
app=/Applications/Meridian.app
py=/Applications/Xcode.app/Contents/Developer/usr/bin/python3
bridge=$app/Contents/Resources/streams.py
db="$HOME/Library/Application Support/Meridian/activity.sqlite"
cards() {
    "$py" "$bridge" manager-state 2>/dev/null | "$py" -c '
import datetime, json, sys
for m in json.load(sys.stdin)["messages"]:
    if m["kind"] == "ready":
        print(m["id"], m["stream"], "rev", m["revision"], "head", m.get("head"), "posted",
              datetime.datetime.fromtimestamp(m["time"]).isoformat(timespec="seconds"), m["text"],
              [b["label"] for b in m["buttons"]])'
    echo "cards listed at $(date '+%H:%M:%S')"
}
set -x
git rev-parse HEAD
git status --short
shasum -a 256 "$build/Contents/MacOS/Meridian" "$app/Contents/MacOS/Meridian"
cmp "$build/Contents/MacOS/Meridian" "$app/Contents/MacOS/Meridian"; echo "exit=$?"
diff -r "$build/Contents/Resources" "$app/Contents/Resources"; echo "exit=$?"
for f in manager.py workstream_review.py retro.py streams.py; do cmp "Sources/$f" "$app/Contents/Resources/$f" || echo "differs: $f"; done
stat -f '%Sm %N' -t '%Y-%m-%d %H:%M:%S' "$app" "$app/Contents/MacOS/Meridian"
app_pid=$(pgrep -f "$app/Contents/MacOS/Meridian")
ps -o pid,ppid,lstart,command -p "$app_pid"
codesign -dv "$app" 2>&1
sqlite3 -readonly "$db" "SELECT key,value FROM manager_settings WHERE key LIKE 'pr_ready:%' OR key LIKE 'pr_withdrawn:%' OR key IN ('ready_migrated','paused') ORDER BY key"
cards
# The gate on real rows, through the installed modules the app's bridge imports.
"$py" - "$app/Contents/Resources" <<'EOF' 2>&1 | grep -v '^bd used'
import sys
sys.path.insert(0, sys.argv[1])
import streams as bridge, workstream_review as review, manager
for row in bridge.streams():
    if row.get("parentStream"):
        continue
    hist = row.get("reviewHistory") or []
    latest = hist[0] if hist else {}
    for link in row.get("links", []):
        if link.get("kind") != "pr":
            continue
        url = link["url"]
        pull = bridge.links.pull_details([url], {}).get(url)
        if not pull or pull.get("state") != "OPEN":
            continue
        head = pull.get("head", "")
        passed = latest.get("status") == "Passed"
        cur = review.current_revision(bridge, row["id"]) if passed else "-"
        tree = review.head_tree(bridge, row["id"], head) if passed else "-"
        note = manager.ready_note(row, pull, lambda: review.current_revision(bridge, row["id"]),
                                  lambda: review.head_tree(bridge, row["id"], head))
        print(row["id"], url.rsplit("/", 1)[-1], row.get("state"), "review", latest.get("status"),
              (latest.get("revision") or "")[:12], "worktree", cur[:12], "head", head[:12],
              "head+evidence tree", tree[:12] or "''", "->", note)
EOF
if [ $# -ge 3 ]; then
    withdraw=$2 keep=$3
    "$py" "$bridge" pulls "$keep" > /dev/null; echo "exit=$?"
    cards
    sqlite3 -readonly "$db" "SELECT key,value FROM manager_settings WHERE key LIKE 'pr_withdrawn:%' AND value!=''"
    set +x
    i=0 seen=
    while [ $i -lt 900 ] && ! cards | grep -q " #${withdraw##*/} "; do
        p=$(pgrep -f "streams.py pulls" | head -1)
        if [ -n "$p" ] && [ "$p" != "$seen" ]; then
            seen=$p; echo "app poll caught:"; ps -o pid,ppid,lstart,command -p "$p" | cut -c1-140
        fi
        sleep 0.2; i=$((i + 1))
    done
    set -x
    cards
    sqlite3 -readonly "$db" "SELECT key,value FROM manager_settings WHERE key LIKE 'pr_withdrawn:%' AND value!=''"
fi
if [ "${4:-}" = retro ]; then
    sqlite3 -readonly "$db" "SELECT review,time FROM retro_assessed WHERE review=23"
    "$py" "$bridge" bot-run retro manual; echo "exit=$?"
    sqlite3 -readonly "$db" "SELECT time,summary,detail FROM manager_events WHERE summary LIKE 'Retro%' ORDER BY time DESC LIMIT 2"
    sqlite3 -readonly "$db" "SELECT review,time FROM retro_assessed WHERE review=23"
    date +%s
fi
