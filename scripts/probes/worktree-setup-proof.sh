#!/bin/sh
# Live proof for worktree setup. Usage: [APP=...] [EXPECT=file] scripts/probes/worktree-setup-proof.sh FOLDER
# FOLDER is a checkout or a subfolder of one. APP selects the Meridian.app whose bridge runs (default: the
# installed one). EXPECT is a file from worktree-setup-scratch-repo.sh; without it the probe expects origin's
# default branch tip as origin reports it now, no note, and a link for each ignored node_modules folder and .env
# file of the checkout whose folder the worktree has. The probe:
#   1. runs the bridge call the New workstream sheet makes: `streams.py create "" FOLDER "" claude`;
#   2. checks the worktree's base, note, links (each a symlink to the same path in the checkout), clean
#      Git status, and shows its info/exclude entries;
#   3. starts the agent terminal with the bridge call the app makes (`streams.py open KEY`), checks the hook
#      Meridian configured for it, answers Claude Code's folder-trust question by typing Enter into the terminal,
#      types a prompt asking for the Meridian lines of its session context, and checks both the output of
#      Meridian's SessionStart hook as Claude Code recorded it in the transcript and the agent's reply;
#   4. always cleans up, also after a failure: closes the terminal and the workstream, removes the worktree
#      and deletes its branch only when Git lists that worktree on that branch, and shows the checkout's own
#      files are untouched.
# Exits non-zero at the first failed check, after cleanup.
set -euf
folder=$1
app=${APP:-/Applications/Meridian.app}
py=/Applications/Xcode.app/Contents/Developer/usr/bin/python3
bridge=$app/Contents/Resources/streams.py
bd=$app/Contents/Helpers/bd
dtach=$app/Contents/Helpers/dtach
home="$HOME/Library/Application Support/Meridian"
export BEADS_DIR="$home/.beads"
repo=$(git -C "$folder" rev-parse --show-toplevel)
key="" root="" branch="" base="" recorded=""
say() { printf '\n$ %s\n' "$*"; }
fail() { echo "CHECK FAILED: $*"; exit 1; }
meta() { "$bd" show "$key" --json 2>/dev/null | "$py" -c "import json,sys; m=json.load(sys.stdin)[0]['metadata']; print($1)"; }
shared() { git -C "$repo" ls-files --others --ignored --exclude-standard --directory | grep -E '(^|/)(node_modules/?|\.env(\.[^/]*)?)$' | sed 's|/$||' || true; }

cleanup() {
    status=$?
    set +e
    if [ -n "$key" ]; then
        say "cleanup"
        "$py" "$bridge" close-terminal "$key" >/dev/null 2>&1
        "$py" "$bridge" close "$key" --reason "Worktree setup live proof; not a real task." >/dev/null
        echo "terminal and workstream $key closed"
        if [ -n "$root" ] && git -C "$repo" worktree list --porcelain \
                | grep -A2 -Fx "worktree $root" | grep -qFx "branch refs/heads/$branch"; then
            git -C "$repo" worktree remove "$root" && echo "worktree removed"
            git -C "$repo" update-ref -d "refs/heads/$branch" "$base" && echo "branch $branch deleted"
        else
            echo "left alone: Git does not list worktree '$root' on branch '$branch'"
        fi
        say "checkout files after cleanup"
        for name in ${recorded:-$(shared)}; do ls -ld "$repo/$name" | sed "s|$repo/||"; done
    fi
    echo
    [ "$status" -eq 0 ] && echo "PROBE PASSED" || echo "PROBE FAILED (exit $status)"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

say "bridge: $bridge"
shasum -a 256 "$app/Contents/MacOS/Meridian" "$bridge" "$app/Contents/Resources/worktree_setup.py"
say "checkout $repo: branch, HEAD, origin URL"
git -C "$repo" branch --show-current
git -C "$repo" rev-parse HEAD
git -C "$repo" remote get-url origin 2>&1 || true
if [ -n "${EXPECT:-}" ]; then
    . "$EXPECT"
else
    say "git ls-remote --symref origin HEAD  # origin's default branch and its tip right now"
    git -C "$repo" ls-remote --symref origin HEAD
    expect_base=$(git -C "$repo" ls-remote origin HEAD | cut -f1)
    expect_note=""
    expect_links=""
fi

start=$(date +%s)
say "$py $bridge create '' $folder '' claude"
key=$("$py" "$bridge" create "" "$folder" "" claude)
echo "$key (create took $(( $(date +%s) - start ))s)"
case $key in mx-*) ;; *) bad=$key; key=""; fail "unexpected key: $bad" ;; esac
say "workstream metadata"
meta 'json.dumps(m, indent=1)'
root=$(meta 'm["worktreeRoot"]')
branch=$(meta 'm["worktreeBranch"]')
case $root in "$home/worktrees/"?*) ;; *) fail "unexpected worktree root: $root" ;; esac
case $branch in meridian/?*) ;; *) fail "unexpected branch: $branch" ;; esac
base=$(git -C "$root" rev-parse HEAD)
[ "$(git -C "$root" branch --show-current)" = "$branch" ] || fail "worktree is not on $branch"

say "check: base"
git -C "$root" log -1 --format='%H %cd %s' --date=iso
[ "$base" = "$expect_base" ] || fail "base $base, expected $expect_base"
echo "base equals expected $expect_base"
say "check: note"
note=$(meta 'm.get("worktreeSetupNote", "")')
echo "${note:-(no note)}"
case $note in "$expect_note"*) ;; *) fail "note does not start with: $expect_note" ;; esac
[ -n "$expect_note" ] || [ -z "$note" ] || fail "unexpected note"

say "check: links"
recorded=$(meta '" ".join(m.get("sharedLinks", []))')
if [ -z "${EXPECT:-}" ]; then
    for name in $(shared); do
        [ -d "$root/$(dirname "$name")" ] && expect_links="$expect_links $name"
    done
    expect_links=$(echo $expect_links | tr ' ' '\n' | sort | tr '\n' ' ' | sed 's/ $//')
fi
echo "recorded: $recorded"
echo "expected: $expect_links"
[ "$recorded" = "$expect_links" ] || fail "recorded links differ from expected"
for name in $recorded; do
    target=$(readlink "$root/$name") || fail "$name is not a symlink"
    [ "$target" = "$repo/$name" ] || fail "$name points at $target"
    ls -ld "$root/$name" | sed "s|$root/||"
done

say "check: git status --porcelain in the worktree is empty"
changes=$(git -C "$root" status --porcelain)
[ -z "$changes" ] || fail "status shows: $changes"
echo "(empty)"
say "Meridian lines in info/exclude"
grep -E '^/' "$(git -C "$root" rev-parse --path-format=absolute --git-path info/exclude)" || echo "(none)"

say "$py $bridge open $key  # starts Claude Code in the workstream terminal"
"$py" "$bridge" open "$key"
session=""
for _ in $(seq 1 60); do
    session=$(sqlite3 -readonly "$home/activity.sqlite" "SELECT session FROM activity WHERE id='$key'" 2>/dev/null || true)
    [ -n "$session" ] && break
    sleep 1
done
[ -n "$session" ] || fail "no session registered"
echo "session $session"
say "check: the launched Claude Code runs this bridge's hook for SessionStart"
pid=$(pgrep -f -- "--session-id $session" | head -1) || fail "no Claude Code process for $session"
hook=$(ps -ww -o command= -p "$pid" | grep -o '"SessionStart": \[{"hooks": \[{"type": "command", "command": "[^"]*"') \
    || fail "launch command has no SessionStart hook"
echo "$hook"
case $hook in *"streams.py' hook $key $session\""|*"streams.py hook $key $session\"") ;; *) fail "hook is not this stream's" ;; esac

socket=$("$py" -c "import sys; sys.path.insert(0, sys.argv[1]); import meridian_paths as m; r, p = m.data_root(); print(m.terminal_paths(r, p)[1] / sys.argv[2])" \
    "$app/Contents/Resources" "$key")
ask="Reply with only the lines of your session context that start with 'Meridian linked' or 'Could not', verbatim. If there are none, reply NONE. Do not run any tools."
say "answer the folder-trust question (Down to 'Yes, I trust this folder', Enter), then type the prompt: $ask"
sleep 10
printf '\033[B' | "$dtach" -p "$socket"
sleep 1
printf '\r' | "$dtach" -p "$socket"
sleep 8
printf '%s' "$ask" | "$dtach" -p "$socket"
sleep 1
printf '\r' | "$dtach" -p "$socket"
transcript=""
for _ in $(seq 1 120); do
    transcript=$(find "$HOME/.claude/projects" -name "$session.jsonl" 2>/dev/null | head -1)
    [ -n "$transcript" ] && grep '"type":"assistant"' "$transcript" | grep -q '"type":"text"' && break
    sleep 1
done
[ -n "$transcript" ] || fail "Claude Code wrote no transcript for $session"
echo "transcript $transcript"
say "check: SessionStart hook output that Claude Code recorded, then the agent's reply"
"$py" - "$transcript" "$expect_links" "$expect_note" <<'PY'
import json, sys
path, links, note = sys.argv[1], sys.argv[2], sys.argv[3]
WANTED = ("Meridian linked", "Could not")


hook, reply = [], []
for line in open(path):
    entry = json.loads(line)
    attachment = entry.get("attachment") or {}
    # Only the record of the hook Meridian configured, as Claude Code ran it, not other plugins' hooks.
    if (attachment.get("type") == "hook_success" and attachment.get("hookEvent") == "SessionStart"
            and "streams.py" in attachment.get("command", "") and " hook mx-" in attachment.get("command", "")):
        context = json.loads(attachment["stdout"])["hookSpecificOutput"]["additionalContext"]
        hook += [l for l in context.splitlines() if l.startswith(WANTED)]
    if entry.get("type") == "assistant":
        for block in entry["message"].get("content") or []:
            if block.get("type") == "text":
                reply += block["text"].splitlines()
for l in hook:
    print("hook  |", l)
for l in reply:
    print("agent |", l)
problems = []
if links and not any(l.startswith("Meridian linked") for l in hook):
    problems.append("hook output has no link line")
if note and not any(l.startswith(note) for l in hook):
    problems.append("hook output has no note")
if not links and not note and hook:
    problems.append("hook output has Meridian lines though nothing was linked or noted")
if links and not any("Meridian linked" in l for l in reply):
    problems.append("agent reply does not repeat the link line")
if note and not any(note in l for l in reply):
    problems.append("agent reply does not repeat the note")
if problems:
    print("CHECK FAILED: " + "; ".join(problems))
    sys.exit(1)
PY
