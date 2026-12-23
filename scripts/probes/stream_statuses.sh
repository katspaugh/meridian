#!/bin/bash
# What the sidebar shows for every open workstream, decided by this checkout's Swift code from live data.
#
# Usage: scripts/probes/stream_statuses.sh [streams.py]
#   Reads rows and pull requests through the given bridge (default: the installed app's), as the app does.
set -euo pipefail
BRIDGE=${1:-/Applications/Meridian.app/Contents/Resources/streams.py}
cd "$(dirname "$0")/../.."
snapshot=$(mktemp -d)
trap 'rm -rf "$snapshot"' EXIT
/usr/bin/python3 "$BRIDGE" list > "$snapshot/rows.json"
/usr/bin/python3 - "$snapshot/rows.json" > "$snapshot/urls" <<'PY'
import json, sys
urls = [l["url"] for r in json.load(open(sys.argv[1])) if r["state"] != "Done" for l in r["links"] if l["kind"] == "pr"]
print("\n".join(dict.fromkeys(urls)))
PY
/usr/bin/python3 -c 'import json, sys; sys.path.insert(0, sys.argv[1]); import workstream_links
print(json.dumps(workstream_links.pull_details(open(sys.argv[2]).read().split())))' \
    "$(dirname "$BRIDGE")" "$snapshot/urls" > "$snapshot/pulls.json"
MERIDIAN_STATUS_SNAPSHOT=$snapshot swift test --filter liveStreamStatuses 2>&1 | grep '^STATUS' | sort
