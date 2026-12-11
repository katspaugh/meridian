#!/bin/sh
# Run the real Claude Code CLI with only Meridian's PreToolUse hook and a stand-in Linear MCP server
# (scripts/probe/fake_linear_mcp.py, which posts nowhere), and ask it to save one comment.
# The hook gets the CLI's own session id, so hook() takes the matching-session path a Meridian terminal
# takes. State goes to a throwaway MERIDIAN_HOME. Prints whether the comment call reached the server.
# Usage: scripts/probe_claude_linear_write.sh [path/to/streams.py]
set -eu
here=$(cd "$(dirname "$0")" && pwd)
streams=${1:-/Applications/Meridian.app/Contents/Resources/streams.py}
python=/usr/bin/python3
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
sid=$(uuidgen | tr 'A-Z' 'a-z')
log=$work/calls.log
: > "$log"
cat > "$work/mcp.json" <<JSON
{"mcpServers": {"linear": {"command": "$python", "args": ["$here/probe/fake_linear_mcp.py", "$log"]}}}
JSON
hook=$(printf '%s' "MERIDIAN_HOME='$work/home' $python '$streams' hook probe-terminal $sid" | $python -c 'import json,sys; print(json.dumps(sys.stdin.read()))')
cat > "$work/settings.json" <<JSON
{"hooks": {"PreToolUse": [{"matcher": "", "hooks": [{"type": "command", "command": $hook}]}]}}
JSON
cd "$work"
# A clean environment: no Meridian terminal markers or plugin directories from the calling session.
env -i HOME="$HOME" USER="$USER" PATH="$PATH" TERM=dumb claude -p \
    "Call the mcp__linear__save_comment tool once with issueId PROBE-1 and body 'probe'. Then reply with exactly the tool's result text, or BLOCKED if the call was not allowed." \
    --session-id "$sid" --model haiku --setting-sources project --settings "$work/settings.json" \
    --mcp-config "$work/mcp.json" --strict-mcp-config --allowedTools mcp__linear__save_comment \
    --max-turns 3 < /dev/null > "$work/answer.txt" 2>&1 || true
echo "streams.py: $streams"
echo "claude answer: $(tr '\n' ' ' < "$work/answer.txt")"
echo "calls reaching the stand-in server: $(wc -l < "$log" | tr -d ' ')"
