#!/bin/bash
# Shows watch in the real app: an idle app starts no list or manager-state; the loop's sub-workstream tick still runs;
# killing watch makes the app fall back to list and manager-state and then return to a new watch; and watch ends when
# the app quits normally and when the app is killed with SIGKILL. Takes about a minute and a half.
# Usage: scripts/probes/watch_app.sh BUILD_APP
#   BUILD_APP   a Meridian.app that build.sh produced. The probe runs a copy with its own bundle ID, preferences, home
#               folder and an empty Beads store holding two workstreams of its own, so it can reach no real worktree,
#               pull request or Linear thread. The copy shows no window, never takes focus and asks for no
#               notifications. Its streams.py is a wrapper that logs each call, with its parent and the time, before it
#               runs the bundle's real streams.py, so the counts are exact.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
build=$(cd "$1" && pwd)
id=local.meridian.watch-probe
real=$HOME
T=$(cd "$(mktemp -d /tmp/mwp.XXXX)" && pwd -P)
app=
finish() {
    [ -z "$app" ] || kill -9 "$app" 2>/dev/null || true
    sleep 1
    pkill -9 -f "$T/" 2>/dev/null || true
    rm -rf "$T"
    HOME=$real defaults delete $id 2>/dev/null || true
}
trap finish EXIT
mkdir "$T/bin" "$T/user" "$T/work"
cat > "$T/bin/claude" <<'P'
#!/bin/sh
[ "$*" = "auth status" ] && echo '{"loggedIn": true}' && exit
exit 1
P
chmod +x "$T/bin/claude"
echo "commit $(git -C "$here" rev-parse HEAD), uncommitted files: $(git -C "$here" status --short | wc -l | tr -d ' ')"
for file in "$here"/../../Sources/*.py; do cmp "$file" "$build/Contents/Resources/$(basename "$file")"; done
echo "bundle Python modules match Sources, watch.py included: $(basename "$(ls "$build/Contents/Resources/watch.py")")"
cp -R "$build" "$T/Meridian.app"
resources="$T/Meridian.app/Contents/Resources"
mv "$resources/streams.py" "$resources/streams_real.py"
cat > "$resources/streams.py" <<P
import os, sys, time
with open("$T/calls", "a") as log:
    log.write(f"{time.time():.3f} {os.getppid()} {(sys.argv[1:] or ['-'])[0]}\\n")
os.execv(sys.executable, [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "streams_real.py")]
         + sys.argv[1:])
P
/usr/libexec/PlistBuddy -c "Set CFBundleIdentifier $id" "$T/Meridian.app/Contents/Info.plist"
codesign --force --sign - "$T/Meridian.app" 2>/dev/null
cp "$build/Contents/MacOS/Meridian" "$T/built"
cp "$T/Meridian.app/Contents/MacOS/Meridian" "$T/launched"
codesign --remove-signature "$T/built" "$T/launched"
codesign --sign - --identifier compare "$T/built" "$T/launched" 2>/dev/null
cmp "$T/built" "$T/launched"
echo "the launched executable equals the build's apart from its signature"
clang -fobjc-arc -dynamiclib -framework Cocoa -framework UserNotifications "$here/WatchAppProbe.m" -o "$T/probe.dylib"
unset BEADS_DIR MERIDIAN_TERMINAL MERIDIAN_ISSUE MERIDIAN_VIEW_DIR CODEX_HOME CLAUDECODE CLAUDE_CODE_ENTRYPOINT PYTHONPATH \
    LINEAR_API_KEY GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN
export HOME="$T/user" MERIDIAN_HOME="$T/data" SHELL=/bin/sh PATH="$T/bin:/usr/bin:/bin"
# The bridge adds /opt/homebrew/bin and others to PATH, so gh may be found; with this HOME it has no account. The
# Linear key and git's credentials live in the login keychain, which this HOME's keychain list does not hold.
! /usr/bin/security find-generic-password -s local.meridian.linear -a comments >/dev/null 2>&1 || { echo "FAIL the copy could read the Linear key"; exit 1; }
for gh in /opt/homebrew/bin/gh /usr/local/bin/gh "$T/user/.local/bin/gh"; do
    [ ! -x "$gh" ] || ! "$gh" auth status >/dev/null 2>&1 || { echo "FAIL $gh is signed in with this HOME"; exit 1; }
done
echo "isolated: no Linear key or GitHub account reachable with this HOME; Beads store is new and empty"
mkdir -m 700 "$T/data"
bd() { (cd "$T/data" && HOME="$T/data" BEADS_DIR="$T/data/.beads" "$T/Meridian.app/Contents/Helpers/bd" "$@" 2>/dev/null); }
bd init --quiet --stealth --prefix mx
parent=$(bd create --silent --title "Probe parent" --metadata "{\"folder\": \"$T/work\", \"provider\": \"shell\"}")
child=$(bd create --silent --title "Probe sub-workstream" \
    --metadata "{\"folder\": \"$T/work\", \"provider\": \"shell\", \"parentStream\": \"$parent\"}")
echo "scratch store: $parent and its sub-workstream $child"

launch() {
    DYLD_INSERT_LIBRARIES="$T/probe.dylib" "$T/Meridian.app/Contents/MacOS/Meridian" -didMigrateBrandPreferences YES \
        2>>"$T/app.log" &
    app=$!
    disown "$app"
    sleep 1
    echo "app pid $app runs $(ps -o comm= -p "$app" | sed "s|$T|COPY|")"
}
# The wrapper hands over to streams_real.py in the same process. watch runs under `meridian feed`, the app's child.
calls() { pgrep -P "$app$(pgrep -P "$app" -f "/Contents/Helpers/meridian feed" | sed 's/^/,/' | tr -d '\n')" -f "$T/Meridian.app/Contents/Resources/streams_real.py $1\$" || true; }
alive() { kill -0 "$1" 2>/dev/null && ! ps -o stat= -p "$1" | grep -q Z; }
wait_watch() {
    local limit=$((SECONDS + 90)) pid
    while pid=$(calls watch); [ -z "$pid" ]; do
        [ $SECONDS -lt $limit ] || { echo "FAIL no watch within 90 s"; cat "$T/app.log"; exit 1; }
        sleep 0.2
    done
    echo "$pid"
}
# Counts the bridge calls the app starts during $1 seconds, from the wrapper's log.
sample() {
    local from to
    from=$(now)
    sleep "$1"
    to=$(now)
    for action in list manager-state substream-tick watch; do
        printf '%s=%s ' "$action" "$(awk -v app="$app" -v from="$from" -v to="$to" -v action="$action" \
            '$2 == app && $1 >= from && $1 < to && $3 == action' "$T/calls" | wc -l | tr -d ' ')"
    done
    echo
}
ok=yes
now() { /usr/bin/python3 -c 'import time; print(time.time())'; }
since() { /usr/bin/python3 -c "import sys, time; print(f'{time.time() - float(sys.argv[1]):.2f}')" "$1"; }
expect() { if eval "$1"; then echo "  ok: $2"; else echo "  FAIL: $2"; ok=no; fi; }
mark() { echo "$(now) - [$1]" >> "$T/calls"; }

echo "== idle, on the feed"
mark "first launch"
launch
watch=$(wait_watch)
echo "watch pid $watch, parent $(ps -o ppid= -p "$watch" | tr -d ' '): $(ps -o args= -p "$watch" | sed "s|$T|COPY|")"
sleep 8  # Past the first snapshot.
counts=$(sample 15)
echo "over 15 s: $counts"
expect '[[ $counts == *"list=0 manager-state=0 "* ]]' "no list or manager-state while watch runs"
expect '[[ ! $counts =~ substream-tick=[01]\  ]]' "the 3-second loop still ticks sub-workstreams from the feed's rows"

echo "== watch killed, and each new one too, for 12 s"
# The app restarts watch after 1, 2, 4 and 8 s. Killing each new one keeps the app on its fallback for a while.
mark "watch killed, and each new one for 12 s"
kill -9 "$watch"
killed=$watch
( until=$((SECONDS + 12)); while [ $SECONDS -lt $until ]; do
      for pid in $(calls watch); do kill -9 "$pid" 2>/dev/null && echo "$pid" >> "$T/killed"; done; sleep 0.1
  done ) &
counts=$(sample 12)
wait
echo "over those 12 s: $counts; watch processes killed: $killed $(tr '\n' ' ' < "$T/killed")"
expect '[[ ! $counts =~ list=0\  ]] && [[ ! $counts =~ manager-state=0\  ]]' "list and manager-state ran while watch was down"
stopped=$(now)
mark "killing stopped"
while new=$(calls watch); [ -z "$new" ] && [ "$(since "$stopped" | cut -d. -f1)" -lt 30 ]; do sleep 0.1; done
expect '[ -n "$new" ]' "a new watch $new started $(since "$stopped") s after the killing stopped"
mark "new watch $new up"
sleep 5
counts=$(sample 12)
echo "over the next 12 s: $counts"
expect '[[ $counts == *"list=0 manager-state=0 "* ]]' "back on the feed: no list or manager-state"

echo "== the app quits"
watch=$(calls watch)
mark "asked to quit"
kill -USR1 "$app"
quit=$(now) limit=$((SECONDS + 15))
while alive "$watch" && [ $SECONDS -lt $limit ]; do sleep 0.05; done
expect '! alive "$watch"' "watch $watch exited $(since "$quit") s after the app was asked to quit"
limit=$((SECONDS + 15))
while alive "$app" && [ $SECONDS -lt $limit ]; do sleep 0.1; done
expect '! alive "$app"' "the app exited"
expect 'grep -q "PROBE applicationWillTerminate" "$T/app.log"' "it quit through applicationWillTerminate"
app=

echo "== the app is killed with SIGKILL"
mark "second launch"
launch
watch=$(wait_watch)
sleep 3
kill -9 "$app"
killed=$(now) limit=$((SECONDS + 15))
while alive "$watch" && [ $SECONDS -lt $limit ]; do sleep 0.05; done
expect '! alive "$watch"' "watch $watch exited $(since "$killed") s after SIGKILL to app $app"
app=
echo "every bridge call the app started, by action: $(awk '$2 != "-" {print $3}' "$T/calls" | sort | uniq -c | tr -s ' ' | tr '\n' ',')"
echo "list, manager-state and watch calls, in seconds since the first launch:"
awk 'NR == 1 { start = $1 } $2 == "-" || $3 == "list" || $3 == "manager-state" || $3 == "watch" {
    what = $3; if ($2 == "-") what = substr($0, index($0, "["))
    printf "  %6.2f %s\n", $1 - start, what }' "$T/calls"
[ $ok = yes ] && echo PASS || { echo FAIL; exit 1; }
