#!/bin/sh
# Build Meridian from this worktree's HEAD into OUT, swap it into /Applications and relaunch, printing each step
# (set -x) with timestamps in order. Usage: scripts/probes/build-install.sh OUT BACKUP
set -u
out=$1 backup=$2
set -x
git rev-parse HEAD
git status --short
date '+%Y-%m-%d %H:%M:%S build start'
OUT="$out" ./build.sh > "$out.build.log" 2>&1; echo "build exit=$?"
cat "$out.build.log"
date '+%Y-%m-%d %H:%M:%S build done'
osascript -e 'tell application "Meridian" to quit'
i=0; while pgrep -f /Applications/Meridian.app/Contents/MacOS/Meridian >/dev/null && [ $i -lt 30 ]; do sleep 1; i=$((i + 1)); done
pgrep -f /Applications/Meridian.app/Contents/MacOS/Meridian; echo "still running exit=$? (1 = none)"
date '+%Y-%m-%d %H:%M:%S quit done'
rm -rf "$backup"
mv /Applications/Meridian.app "$backup"; echo "mv exit=$?"
ditto "$out/Meridian.app" /Applications/Meridian.app; echo "ditto exit=$?"
date '+%Y-%m-%d %H:%M:%S swap done'
sleep 1
open /Applications/Meridian.app; echo "open exit=$?"
date '+%Y-%m-%d %H:%M:%S open returned'
sleep 3
ps -o pid,ppid,lstart,command -p "$(pgrep -f /Applications/Meridian.app/Contents/MacOS/Meridian)"
