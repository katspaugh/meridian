#!/bin/sh
# Build Meridian from this worktree's HEAD into a fresh OUT, swap it into /Applications and relaunch, printing each
# step (set -x) with timestamps in order. Stops before touching /Applications if the build or the quit fails, and
# puts the previous app back if the copy fails. Usage: scripts/probes/build-install.sh OUT BACKUP
set -u
out=$1 backup=$2
app=/Applications/Meridian.app
set -x
git rev-parse HEAD
git status --short
rm -rf "$out"
date '+%Y-%m-%d %H:%M:%S build start'
OUT="$out" ./build.sh > "$out.build.log" 2>&1; status=$?
cat "$out.build.log"
echo "build exit=$status"
[ "$status" -eq 0 ] && [ -x "$out/Meridian.app/Contents/MacOS/Meridian" ] || { echo "build failed: /Applications untouched"; exit 1; }
date '+%Y-%m-%d %H:%M:%S build done'
osascript -e 'tell application "Meridian" to quit'
i=0; while pgrep -f "$app/Contents/MacOS/Meridian" >/dev/null && [ $i -lt 30 ]; do sleep 1; i=$((i + 1)); done
if pgrep -f "$app/Contents/MacOS/Meridian"; then echo "Meridian did not quit: /Applications untouched"; exit 1; fi
date '+%Y-%m-%d %H:%M:%S quit done'
rm -rf "$backup"
mv "$app" "$backup" || { echo "mv failed: /Applications untouched"; open "$app"; exit 1; }
if ! ditto "$out/Meridian.app" "$app"; then
    echo "ditto failed: restoring the previous app"
    rm -rf "$app"; mv "$backup" "$app"; open "$app"; exit 1
fi
date '+%Y-%m-%d %H:%M:%S swap done'
sleep 1
open "$app"; echo "open exit=$?"
date '+%Y-%m-%d %H:%M:%S open returned'
sleep 3
ps -o pid,ppid,lstart,command -p "$(pgrep -f "$app/Contents/MacOS/Meridian")"
