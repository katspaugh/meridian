#!/bin/sh
# Feed Meridian's Claude hook a synthetic tool call and print its decision.
# The session id never matches a live terminal, so the hook stops before any review or state change,
# and nothing reaches Linear or the Keychain.
# Usage: scripts/probe_linear_hook.sh [path/to/streams.py] [write|key|bridge]
#   write   a Claude Linear MCP comment (expected: no prompt)
#   key     a shell read of Meridian's Linear Keychain item (expected: ask)
#   bridge  an agent running the bridge's posting command (expected: ask)
set -eu
streams=${1:-/Applications/Meridian.app/Contents/Resources/streams.py}
mode=${2:-write}
case $mode in
    write) call='"tool_name":"mcp__plugin_linear_linear__save_comment","tool_input":{"issueId":"ABC-1","body":"probe"}' ;;
    key) call='"tool_name":"Bash","tool_input":{"command":"security find-generic-password -s local.meridian.linear -a comments -w"}' ;;
    bridge) call='"tool_name":"Bash","tool_input":{"command":"env -u MERIDIAN_TERMINAL python3 streams.py linear-ask mx-1 4"}' ;;
    *) echo "Unknown mode: $mode" >&2; exit 2 ;;
esac
event="{\"hook_event_name\":\"PreToolUse\",\"session_id\":\"probe-no-such-session\",$call}"
out=$(printf '%s' "$event" | /Applications/Xcode.app/Contents/Developer/usr/bin/python3 "$streams" hook probe-terminal probe-session)
echo "streams.py: $streams ($mode)"
echo "hook output: ${out:-<empty: no permission prompt>}"
