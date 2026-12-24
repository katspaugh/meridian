#!/bin/sh
# Compare the two ways to replace a running host on macOS: exec in place, or a successor process.
# For each it prints which process macOS holds responsible for the host and for a program started before and one
# started after the replacement. Usage: scripts/probes/session-host/replace-ways/run.sh
set -eu
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d /tmp/mhost-ways-XXXXXX)
trap 'rm -rf "$work"' EXIT
clang -O1 -o "$work/old" "$here/way.c"
clang -O1 -o "$work/new" "$here/way.c"
codesign -f -s - -i local.probe.host-old "$work/old" 2>/dev/null
codesign -f -s - -i local.probe.host-new "$work/new" 2>/dev/null
echo "this shell: $("$work/old" who $$)"
for way in exec successor; do
    mkdir "$work/$way"
    ( "$work/old" "$way" "$work/new" "$work/$way" & wait ) &
    sleep 1.2
    echo "== $way"
    for name in host-before program-before host-after program-after; do
        pid=$(cat "$work/$way/$name")
        printf '%-15s %s; parent %s; signed as %s\n' "$name" "$("$work/old" who "$pid" 2>/dev/null || echo "pid $pid gone")" \
            "$(ps -o ppid= -p "$pid" | tr -d ' ')" "$(codesign -dv "$pid" 2>&1 | sed -n 's/^Identifier=//p')"
    done
    for name in program-before host-after program-after; do kill "$(cat "$work/$way/$name")" 2>/dev/null || true; done
    wait 2>/dev/null || true
done
