#!/bin/bash
# Shows with the real agent programs, hosts and bridge that a change of a terminal which is not a hook reaches the event
# log: opens a terminal of each provider, answers Antigravity's trust question, ends Claude and Codex so that shells take
# their place, closes a terminal at work, and checks that the lines join up with each other and with the rows.
#
# Usage: scripts/probes/recorded_changes_live.sh     (about a minute; needs the installed Meridian's helpers)
# KEEP_EVENTS=FOLDER keeps the log there, in FOLDER/events, for replay or for the core's shadow with that MERIDIAN_HOME.
# Everything runs in a new MERIDIAN_HOME and HOME, so no agent is logged in, and none gets a prompt: Codex shows its login
# screen, and the probe starts an empty thread for its observer to find. It ends only processes it started itself.
set -u
source_root=$(cd "$(dirname "$0")/../.." && pwd)
probe=$(mktemp -d /tmp/recorded-changes.XXXXXX)
for name in $(env | grep -oE '^(MERIDIAN|BEADS|CLAUDE|CODEX|OPENCODE)[A-Z_]*'); do unset "$name"; done
export MERIDIAN_HOME=$probe/home HOME=$probe/user SHELL=/bin/sh
export PATH=/Applications/Meridian.app/Contents/Helpers:$PATH
mkdir -p "$MERIDIAN_HOME" "$HOME" "$probe/work"
cp -R "$source_root/Sources" "$probe/bridge" && cp -R "$source_root/Assets/agent-view" "$probe/bridge/agent-view"
git -C "$probe/work" init -q
git -C "$probe/work" -c user.email=t@example.invalid -c user.name=T -c commit.gpgsign=false commit -qm start --allow-empty

bridge() { /usr/bin/python3 "$probe/bridge/streams.py" "$@"; }
rows() { /usr/bin/sqlite3 "$MERIDIAN_HOME/activity.sqlite" "$1"; }
end_agent() { # The agent is the child of the terminal's supervisor, which is the child of its host.
    # With the probe's own path: another Meridian's terminal can have the same short ID.
    for pid in $(pgrep -f "$(basename "$probe")/bridge/streams.py terminal-run $1 "); do
        [ "$(ps -o ppid= -p "$pid" | tr -d ' ')" != 1 ] && pgrep -P "$pid" | head -1 | xargs kill
    done
}

stream=$(bridge create "Live probe" "$probe/work" "" codex)
bridge open "$stream"
declare -a opened=("$stream")
for provider in shell opencode claude agy claude; do opened+=("$(bridge add-terminal "$stream" "$provider")"); done
sleep 10
/usr/bin/python3 - "$HOME/.gemini/antigravity-cli/settings.json" "$(rows "SELECT folder FROM agy_terminals")" <<'P'
import json, pathlib, sys
path = pathlib.Path(sys.argv[1])
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps(dict(trustedWorkspaces=[sys.argv[2]])))
P
PYTHONPATH=$probe/bridge /usr/bin/python3 - "$stream" "$probe/work" <<'P'
import sys, time
import codex_session, streams
client = codex_session.Client(codex_session.endpoint(streams.terminal_directory(), sys.argv[1]))
client.call("thread/start", dict(cwd=sys.argv[2]))
time.sleep(4)
P
end_agent "$stream"
end_agent "${opened[3]}"
working=${opened[5]}
session=$(rows "SELECT session FROM activity WHERE id='$working'")
echo "{\"hook_event_name\":\"UserPromptSubmit\",\"session_id\":\"$session\",\"prompt\":\"s3cret\"}" |
    bridge hook "$working" "$session" > /dev/null
bridge close-terminal "$working"
sleep 6
bridge list > /dev/null
/usr/bin/python3 - "$MERIDIAN_HOME" <<'P'
import json, pathlib, sqlite3, sys
home, last, joined = pathlib.Path(sys.argv[1]), {}, True
text = "".join(path.read_text() for path in sorted((home / "events").glob("*.jsonl")))
db = sqlite3.connect(home / "activity.sqlite")
names = dict(db.execute("SELECT id, title FROM workstream_terminals"))
for line in map(json.loads, text.splitlines()):
    key, sides = line["terminal"], [{name: line[side][name] for name in ("activity", "reason", "tool")}
                                    for side in ("before", "after")]
    joins = sides[0] == last.get(key, dict(activity=None, reason=None, tool=None))
    joined, last[key] = joined and joins, sides[1]
    print(f"{line.get('source') or line['provider'] + ' event':16}{names.get(key, key):14}"
          f"{'joins' if joins else 'DOES NOT JOIN'}  {sides[1]['activity'][1]}: {sides[1]['activity'][2][:58]}")
same = all(last.get(row[0], {}).get("activity") == list(row[1:]) for row in db.execute("SELECT * FROM activity"))
found = {json.loads(line).get("source") for line in text.splitlines()}
expected = {"open-terminal", "opencode", "codex", "agy", "exit-terminal", "vanished"}
print("every line joins:", joined, "| the last lines equal the rows:", same, "| the prompt is in the log:", "s3cret" in text,
      "| writers missing:", expected - found or "none")
sys.exit(not (joined and same and expected <= found and "s3cret" not in text))
P
code=$?
for key in "${opened[@]}"; do bridge close-terminal "$key" 2> /dev/null; done
[ -z "${KEEP_EVENTS:-}" ] || { mkdir -p "$KEEP_EVENTS" && cp -R "$MERIDIAN_HOME/events" "$KEEP_EVENTS/"; }
rm -rf "$probe"
exit $code
