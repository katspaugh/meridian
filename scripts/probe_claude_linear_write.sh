#!/bin/sh
# Run the real Claude Code CLI with only Meridian's hooks (PreToolUse, PermissionRequest, PermissionDenied)
# and a stand-in Linear MCP server (scripts/probe/fake_linear_mcp.py, which posts nowhere).
# State goes to a throwaway MERIDIAN_HOME in which the probe terminal is registered with the CLI's own
# session id, so hook() takes the registered, matching-session path a Meridian terminal takes.
# Each hook call's event, tool, exit status, stdout and stderr are logged and printed.
#
# Legs:
#   write          the agent saves a Linear comment through the pre-allowed MCP tool (expected: reaches the server)
#   key            the agent runs a pre-allowed `echo` naming Meridian's Keychain item (expected: Meridian asks,
#                  so -p mode blocks it). echo only prints the name; nothing reads the Keychain.
#   write-unlisted the MCP tool is not pre-allowed, to see which permission events the CLI raises in -p mode
# Usage: scripts/probe_claude_linear_write.sh [path/to/streams.py] [write|key|write-unlisted]
set -eu
here=$(cd "$(dirname "$0")" && pwd)
streams=${1:-/Applications/Meridian.app/Contents/Resources/streams.py}
leg=${2:-write}
python=/usr/bin/python3
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
sid=$(uuidgen | tr 'A-Z' 'a-z')
key=probe-terminal
log=$work/calls.log
hooks=$work/hooks.log
: > "$log"
: > "$hooks"
case $leg in
    write)
        prompt="Call the mcp__linear__save_comment tool once with issueId PROBE-1 and body 'probe'. Then reply with exactly the tool's result text, or BLOCKED if the call was not allowed."
        allowed=mcp__linear__save_comment ;;
    key)
        prompt="Run this exact Bash command once: echo local.meridian.linear. Then reply with exactly its output, or BLOCKED if the command was not allowed."
        allowed='Bash(echo:*)' ;;
    write-unlisted)
        prompt="Call the mcp__linear__save_comment tool once with issueId PROBE-1 and body 'probe'. Then reply with exactly the tool's result text, or BLOCKED if the call was not allowed."
        allowed=Read ;;
    *) echo "Unknown leg: $leg" >&2; exit 2 ;;
esac

# Register the probe terminal under this session, as the app does for a live terminal.
MERIDIAN_HOME="$work/home" "$python" - "$streams" "$key" "$sid" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent))
import streams
with streams.database() as db:
    db.execute("INSERT OR REPLACE INTO activity(id,session,state,detail) VALUES (?,?,?,?)",
               (sys.argv[2], sys.argv[3], "Working", "probe"))
PY

cat > "$work/hook.sh" <<SH
#!/bin/sh
# Pass the event through Meridian's hook and log what happened.
event=\$(cat)
name=\$(printf '%s' "\$event" | $python -c 'import json,sys; e=json.load(sys.stdin); print(e.get("hook_event_name"), e.get("tool_name"))')
out=\$(printf '%s' "\$event" | MERIDIAN_HOME='$work/home' $python '$streams' hook $key $sid 2> '$work/stderr')
code=\$?
printf '%s exit=%s stdout=%s stderr=%s\n' "\$name" "\$code" "\${out:-<empty>}" "\$(tr '\n' ' ' < '$work/stderr')" >> '$hooks'
printf '%s' "\$out"
exit \$code
SH
chmod +x "$work/hook.sh"
cat > "$work/mcp.json" <<JSON
{"mcpServers": {"linear": {"command": "$python", "args": ["$here/probe/fake_linear_mcp.py", "$log"]}}}
JSON
entry="[{\"matcher\": \"\", \"hooks\": [{\"type\": \"command\", \"command\": \"$work/hook.sh\"}]}]"
cat > "$work/settings.json" <<JSON
{"hooks": {"PreToolUse": $entry, "PermissionRequest": $entry, "PermissionDenied": $entry}}
JSON
cd "$work"
# A clean environment: no Meridian terminal markers or plugin directories from the calling session.
env -i HOME="$HOME" USER="$USER" PATH="$PATH" TERM=dumb claude -p "$prompt" \
    --session-id "$sid" --model haiku --setting-sources project --settings "$work/settings.json" \
    --mcp-config "$work/mcp.json" --strict-mcp-config --allowedTools "$allowed" \
    --max-turns 3 < /dev/null > "$work/answer.txt" 2>&1 || true
echo "streams.py: $streams"
echo "leg: $leg"
echo "claude answer: $(tr '\n' ' ' < "$work/answer.txt")"
echo "calls reaching the stand-in server: $(wc -l < "$log" | tr -d ' ')"
echo "hook calls:"
sed 's/^/  /' "$hooks"
# (id, session matches, state) and the tool rows hook() writes only for a registered, matching session.
"$python" - "$work/home/activity.sqlite" "$sid" <<'PY'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
print("registered terminal (id, session matches, state):",
      db.execute("SELECT id, session=?, state FROM activity", (sys.argv[2],)).fetchall())
print("manager_tools rows written by hook():", db.execute("SELECT count(*) FROM manager_tools").fetchone()[0])
PY
