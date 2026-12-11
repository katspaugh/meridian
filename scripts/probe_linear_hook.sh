#!/bin/sh
# Feed Meridian's Claude hook a synthetic Linear write and print its decision.
# The session id never matches a live terminal, so the hook stops before any review or state change,
# and nothing reaches Linear. Usage: scripts/probe_linear_hook.sh [path/to/streams.py]
set -eu
streams=${1:-/Applications/Meridian.app/Contents/Resources/streams.py}
event='{"hook_event_name":"PreToolUse","session_id":"probe-no-such-session","tool_name":"mcp__plugin_linear_linear__save_comment","tool_input":{"issueId":"ABC-1","body":"probe"}}'
out=$(printf '%s' "$event" | /Applications/Xcode.app/Contents/Developer/usr/bin/python3 "$streams" hook probe-terminal probe-session)
echo "streams.py: $streams"
echo "hook output: ${out:-<empty: no permission prompt>}"
