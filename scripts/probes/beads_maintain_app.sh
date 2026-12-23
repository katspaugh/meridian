#!/bin/bash
# Shows beads-maintain in the real app: the run after launch, on a large store and beside the refresh loop; the reason
# for a stop on screen; and the run 30 minutes later, which clears it. Takes about 35 minutes.
# Usage: scripts/probes/beads_maintain_app.sh BUILD_APP SOURCE IMAGE.png
#   BUILD_APP   a Meridian.app that build.sh produced. The probe runs a copy with its own bundle ID, preferences, home
#               folder and data, so the installed app and its workstreams are untouched. Its window hides after a minute.
#   SOURCE      as for scratch_home.py, with a history of more than 250 MB.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
build=$(cd "$1" && pwd)
source=$2
image=$3
id=local.meridian.maintenance-probe
real=$HOME
T=$(cd "$(mktemp -d /tmp/mbm.XXXX)" && pwd -P)
app=
finish() {
    [ -z "$app" ] || kill "$app" 2>/dev/null || true
    sleep 2
    rm -rf "$T"
    HOME=$real defaults delete $id 2>/dev/null || true
}
trap finish EXIT
mkdir "$T/bin" "$T/user"
cat > "$T/bin/claude" <<'P'
#!/bin/sh
[ "$*" = "auth status" ] && echo '{"loggedIn": true}' && exit
exit 1
P
chmod +x "$T/bin/claude"
echo "commit $(git -C "$here" rev-parse HEAD), uncommitted files: $(git -C "$here" status --short | wc -l | tr -d ' ')"
for file in "$here"/../../Sources/*.py; do cmp "$file" "$build/Contents/Resources/$(basename "$file")"; done
echo "bundle Python modules match Sources, beads_maintenance.py included: $(ls "$build/Contents/Resources/beads_maintenance.py" | xargs basename)"
cp -R "$build" "$T/Meridian.app"
diff -r "$build/Contents/Resources" "$T/Meridian.app/Contents/Resources"
/usr/libexec/PlistBuddy -c "Set CFBundleIdentifier $id" "$T/Meridian.app/Contents/Info.plist"
codesign --force --sign - "$T/Meridian.app" 2>/dev/null
# The copy's signature names its own bundle ID. With one signature on copies of both files, any other difference shows.
cp "$build/Contents/MacOS/Meridian" "$T/built"
cp "$T/Meridian.app/Contents/MacOS/Meridian" "$T/launched"
codesign --remove-signature "$T/built" "$T/launched"
codesign --sign - --identifier compare "$T/built" "$T/launched" 2>/dev/null
cmp "$T/built" "$T/launched"
echo "the launched executable equals the build's apart from its signature"
clang -fobjc-arc -dynamiclib -framework Cocoa -framework UserNotifications "$here/BeadsMaintainAppProbe.m" -o "$T/probe.dylib"
unset BEADS_DIR MERIDIAN_TERMINAL MERIDIAN_ISSUE MERIDIAN_VIEW_DIR CODEX_HOME CLAUDECODE CLAUDE_CODE_ENTRYPOINT PYTHONPATH
python3 "$here/scratch_home.py" "$source" "$T/data" > /dev/null
export HOME="$T/user" MERIDIAN_HOME="$T/data" SHELL=/bin/sh PATH="$T/bin:/usr/bin:/bin"
marker=$T/data/beads-maintenance-failed.txt
store() { du -sm "$T/data/.beads/embeddeddolt" | cut -f1; }
launch() {
    PROBE_IMAGE=$1 DYLD_INSERT_LIBRARIES="$T/probe.dylib" \
        "$T/Meridian.app/Contents/MacOS/Meridian" -didMigrateBrandPreferences YES 2>"$T/app.log" &
    app=$!
    started=$SECONDS
    sleep 1
    echo "app pid $app runs $(ps -o comm= -p "$app" | sed "s|$T|COPY|")"
}
calls() { pgrep -f "$T/Meridian.app/Contents/Resources/streams.py $1\$" || true; }
# Waits up to $1 seconds for the app's next beads-maintain call and for its end, and counts the refreshes beside it.
watch() {
    local limit=$((SECONDS + $1)) pid begun lists=
    while pid=$(calls beads-maintain); [ -z "$pid" ]; do
        [ $SECONDS -lt $limit ] || { echo "FAIL no beads-maintain call within $1 s"; exit 1; }
        sleep 0.2
    done
    begun=$SECONDS
    echo "beads-maintain pid $pid starts $((begun - started)) s after launch, its parent is the app: $([ "$(ps -o ppid= -p "$pid" | tr -d ' ')" = "$app" ] && echo yes || echo no)"
    while kill -0 "$pid" 2>/dev/null; do
        lists="$lists $(calls list)"
        sleep 0.2
    done
    echo "it ends after $((SECONDS - begun)) s; list calls that ran meanwhile: $(echo $lists | tr ' ' '\n' | sort -u | grep -c . || true)"
}

echo "== after launch, on a store of $(store) MB"
launch ""
watch 120
sleep 5
echo "store: $(store) MB; backups: $(ls "$T/data/backups"); marker: $([ -e "$marker" ] && cat "$marker" || echo none)"
[ "$(store)" -lt 100 ]
kill "$app"; wait "$app" 2>/dev/null || true; app=
grep '^PROBE' "$T/app.log" || true

echo "== with a failure marker"
echo "Probe: Meridian stopped shrinking the Beads store (1 missing: mx-probe). Delete $marker to let Meridian go on." > "$marker"
launch "$image"
watch 120
sleep 30
# With the marker gone, any run removes an abandoned clone first. That shows even a run too short to see in the process list.
rm "$marker"
abandoned=$T/data/backups/beads-auto-20200101T000000Z.partial
mkdir "$abandoned"
echo "marker deleted $((SECONDS - started)) s after launch"
refreshes=0
while [ -d "$abandoned" ]; do
    [ $((SECONDS - started)) -lt 2000 ] || { echo "FAIL no second run in 2000 s; refreshes seen: $refreshes"; cat "$T/app.log"; exit 1; }
    [ -z "$(calls list)" ] || refreshes=$((refreshes + 1))
    sleep 1
done
echo "the next run comes $((SECONDS - started)) s after launch; a list call was running at $refreshes of the checks before it"
sleep 15
grep '^PROBE' "$T/app.log"
[ "$(grep -c 'PROBE notice' "$T/app.log")" = 2 ]
echo PASS
