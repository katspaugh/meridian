#!/bin/sh
# Live check of review delivery through the installed Meridian app and its real reviewers.
#
#   scripts/probes/review_delivery_live.sh KEY ROUND [DRAFT [fail]]
#
# KEY    a throwaway workstream whose folder may hold add.py and notes.txt (Claude or Codex).
# ROUND  a label written to notes.txt so each round is a new snapshot and gets a new review.
# DRAFT  text typed into the idle prompt while the reviewers run, as an owner would. Omit it (or pass "") for Codex,
#        where the paste would carry it along (the behaviour this change keeps for other agents).
# fail   (Claude only) make peer delivery fail for real: a second live registry entry for the session, owned by a
#        `sleep` this script starts, leaves the session without a unique address. The script then shows the review
#        pending for 150 s (delivered=0, workstream log lines, at most one attempt a minute, nothing typed), removes
#        the entry, and shows the retry delivering it.
#
# The agent is asked to seed a bug and hand off, the real Fable and Codex reviewers request changes, and the
# script prints when and how the findings arrived, then presses Enter to show whether the draft survived.
# Deadlines are wall-clock, and a poll that jumps by more than 30 s (the Mac slept) aborts the run.
set -eu
key=$1 round=$2 draft=${3:-} mode=${4:-}
app=/Applications/Meridian.app
py=/Applications/Xcode.app/Contents/Developer/usr/bin/python3
bridge=$app/Contents/Resources/streams.py
dtach=$app/Contents/Helpers/dtach
db="$HOME/Library/Application Support/Meridian/activity.sqlite"
sock=$(pgrep -fl "dtach -n .*/$key -r winch" | sed -n 's/.*dtach -n \([^ ]*\) -r winch.*/\1/p' | head -1)
[ -S "$sock" ] || { echo "no live terminal socket for $key"; exit 1; }
q() { sqlite3 -cmd ".timeout 5000" "$db" "$1"; }
now() { date '+%Y-%m-%d %H:%M:%S'; }
fake="" sleeper=""
cleanup() { [ -n "$fake" ] && rm -f "$fake"; [ -n "$sleeper" ] && kill "$sleeper" 2>/dev/null; true; }
trap cleanup EXIT
last_poll=$(date +%s)
# poll CONDITION SECONDS WHAT: wait for a shell condition with a wall-clock deadline. The sleep-gap and deadline
# checks run after every evaluation, a successful one included, so a condition met after the Mac slept still aborts.
poll() {
    deadline=$(( $(date +%s) + $2 )); last_poll=$(date +%s)
    while :; do
        if eval "$1"; then met=1; else met=0; fi
        t=$(date +%s)
        [ $((t - last_poll)) -gt 30 ] && { echo "$(now) aborted: one poll took $((t - last_poll)) s (the Mac slept?)"; exit 1; }
        [ "$t" -gt "$deadline" ] && { echo "$(now) timed out after $2 s waiting for: $3"; exit 1; }
        [ "$met" = 1 ] && return 0
        last_poll=$t; sleep 2
    done
}
state() { q "SELECT state FROM activity WHERE id='$key'"; }
# answered: the review's message reached the agent and the agent replied after it (Claude transcript or Codex rollout).
answered() {
    "$py" - "$1" "$(q "SELECT transcript FROM activity WHERE id='$key'")" "$seeded" <<'PY'
import glob, json, os, sys
marker, transcript, seeded = sys.argv[1], sys.argv[2], float(sys.argv[3])
if transcript and os.path.exists(transcript):
    rows = [json.loads(line) for line in open(transcript) if line.strip()]
    at = [i for i, r in enumerate(rows) if r.get("type") == "user" and marker in json.dumps(r)]
    sys.exit(0 if at and any(r.get("type") == "assistant" for r in rows[at[-1] + 1:]) else 1)
for path in glob.glob(os.path.expanduser("~/.codex/sessions/*/*/*/rollout-*.jsonl")):
    if os.path.getmtime(path) < seeded:
        continue
    seen = False
    for line in open(path):
        payload = (json.loads(line).get("payload") or {})
        if payload.get("type") == "message" and marker in json.dumps(payload) and payload.get("role") == "user":
            seen = True
        elif seen and payload.get("type") == "message" and payload.get("role") == "assistant":
            sys.exit(0)
sys.exit(1)
PY
}
requested() { q "SELECT COUNT(*) FROM workstream_reviewers WHERE review=$review AND status='Changes requested'"; }

pid=$(pgrep -f "$app/Contents/MacOS/Meridian" | head -1)
session=$(q "SELECT session FROM activity WHERE id='$key'")
echo "app: $(ps -o pid=,lstart= -p "$pid")"
echo "terminal: $key provider=$(q "SELECT provider FROM workstream_terminals WHERE id='$key'") session=$session"
log="$HOME/Library/Logs/Meridian/workstream-$(date -u +%Y-%m-%d).log"
log_lines=$(wc -l < "$log" 2>/dev/null || echo 0)
if [ "$mode" = fail ]; then
    sleep 3600 & sleeper=$!
    fake="$HOME/.claude/sessions/$sleeper.json"
    printf '{"pid":%s,"sessionId":"%s","name":"meridian-probe-duplicate","messagingSocketPath":"/tmp/cc-socks/%s.sock"}\n' \
        "$sleeper" "$session" "$sleeper" > "$fake"
    echo "$(now) duplicate registry entry $fake (pid $sleeper) for session $session"
fi
last=$(q "SELECT IFNULL(MAX(id),0) FROM workstream_reviews WHERE stream='$key'")
printf '\025' | "$dtach" -p "$sock"   # Ctrl+U: start from an empty prompt.
sleep 1
"$py" "$bridge" manager-tell "$key" "Live reviewer check $round: write the single line '$round' to notes.txt so the snapshot differs, and make add.py exactly 'def add(a, b):' then '    return a - b' (an intentional bug for the reviewer). Run nothing, commit nothing. End your reply with the Meridian review handoff comment, with Request: \"add(a, b) in add.py returns the sum of a and b\" and Evidence: \"Not run; no checks performed.\" When the reviewer's findings arrive afterwards, reply only with: received, waiting for the owner."
seeded=$(date +%s)
echo "$(now) seed prompt sent"
poll '[ "$(state)" = Review ] && [ "$(q "SELECT COUNT(*) FROM workstream_reviews WHERE stream='"'$key'"' AND id>$last")" -gt 0 ]' 600 "the handoff and its review"
if [ -n "$draft" ]; then
    printf '%s' "$draft" | "$dtach" -p "$sock"
    echo "$(now) draft typed into the idle prompt: $draft"
fi
review=$(q "SELECT MAX(id) FROM workstream_reviews WHERE stream='$key'")
if [ "$mode" = fail ]; then
    poll '[ "$(requested)" = 2 ]' 900 "both reviewers to request changes on review $review"
    echo "$(now) review $review: both reviewers requested changes; peer delivery now has no unique address for 150 s"
    end=$(( $(date +%s) + 150 ))
    while [ "$(date +%s)" -lt "$end" ]; do
        echo "  $(now) delivered=$(q "SELECT delivered FROM workstream_reviews WHERE id=$review") tell_time=$(q "SELECT datetime(tell_time,'unixepoch','localtime') FROM manager_terminals WHERE terminal='$key'") state=$(state)"
        t=$(date +%s); [ $((t - last_poll)) -gt 40 ] && { echo "aborted: the Mac slept"; exit 1; }; last_poll=$t
        sleep 15
    done
    echo "workstream log lines for $key since the run began:"
    tail -n +"$((log_lines + 1))" "$log" | grep "peer message to $key" || echo "  (none)"
    rm -f "$fake"; fake=""; kill "$sleeper"; sleeper=""
    echo "$(now) duplicate registry entry removed"
fi
poll '[ "$(q "SELECT delivered FROM workstream_reviews WHERE id='$review'")" = 1 ]' 900 "delivered=1 for review $review"
delivered=$(q "SELECT delivered FROM workstream_reviews WHERE id=$review")
statuses=$(q "SELECT group_concat(provider||':'||status) FROM workstream_reviewers WHERE review=$review")
echo "$(now) review $review created $(q "SELECT datetime(created,'unixepoch','localtime') FROM workstream_reviews WHERE id=$review") delivered=$delivered reviewers=$statuses"
echo "tell recorded: $(q "SELECT datetime(tell_time,'unixepoch','localtime') FROM manager_terminals WHERE terminal='$key'")"
poll 'answered "Meridian review $review:"' 300 "the agent to receive review $review and reply to it"
poll '[ "$(state)" = Review ]' 300 "the agent to finish its reply to the findings"
sleep 3
echo "user_prompt_time before Enter: $(q "SELECT datetime(user_prompt_time,'unixepoch','localtime') FROM manager_terminals WHERE terminal='$key'")"
if [ -n "$draft" ]; then
    printf '\r' | "$dtach" -p "$sock"
    echo "$(now) Enter pressed"
    sleep 15
    echo "user_prompt_time after Enter: $(q "SELECT datetime(user_prompt_time,'unixepoch','localtime') FROM manager_terminals WHERE terminal='$key'")"
fi
transcript=$(q "SELECT transcript FROM activity WHERE id='$key'")
"$py" - "$key" "$review" "$draft" "$transcript" "$seeded" <<'PY'
import glob, json, os, sys
key, review, draft, transcript, seeded = sys.argv[1:]
marker = f"Meridian review {review}:"
if transcript and os.path.exists(transcript):
    rows = [json.loads(line) for line in open(transcript)]
    start = max(i for i, r in enumerate(rows) if r.get("type") == "user" and "Live reviewer check" in json.dumps(r))
    for row in rows[start:]:
        if row.get("type") != "user":
            continue
        content = row["message"]["content"]
        text = content if isinstance(content, str) else " ".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
        if not text.strip():
            continue
        origin = row.get("origin") or {}
        print(f"transcript {row.get('timestamp')} isMeta={row.get('isMeta')} origin.kind={origin.get('kind')} "
              f"origin.name={origin.get('name')} has_review={marker in text} has_draft={bool(draft) and draft in text}")
        print("    " + text[:200].replace("\n", " / "))
else:  # Codex: the thread's rollout file holds the pasted user message.
    files = sorted(glob.glob(os.path.expanduser("~/.codex/sessions/*/*/*/rollout-*.jsonl")), key=os.path.getmtime)
    for path in reversed([f for f in files if os.path.getmtime(f) >= float(seeded)]):
        for line in open(path):
            entry = json.loads(line)
            payload = entry.get("payload") or {}
            if payload.get("type") == "message" and payload.get("role") == "user":
                text = " ".join(c.get("text", "") for c in payload.get("content", []) if isinstance(c, dict))
                if marker in text:
                    print(f"codex rollout {entry.get('timestamp')} role=user (typed by paste): {text[:200]!r}")
                    sys.exit(0)
    print(f"no Codex user message with {marker!r}")
PY
