#!/bin/bash
# Uses "Hand off to…" and then + in the real app for each agent and shows which terminal gets the prompt, the selection and the keys.
# Usage: scripts/probes/handoff_app.sh BUILD_APP [IMAGE.png]
#   BUILD_APP   a Meridian.app that build.sh produced. The probe runs a copy with its own bundle ID, preferences, home
#               folder and data, so the installed app and its workstreams are untouched. Its window opens for about two minutes.
# The agents are stand-ins that record their first prompt and what is typed. handoff_live.py covers the real CLIs.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
build=$(cd "$1" && pwd)
image=${2:-/dev/null}
id=local.meridian.handoff-probe
T=$(cd "$(mktemp -d /tmp/mhp.XXXX)" && pwd -P)
bridge() { python3 -W ignore "$T/Meridian.app/Contents/Resources/streams.py" "$@"; }
finish() {
    for key in $(bridge list | python3 -c 'import json,sys;print(*[t["id"] for r in json.load(sys.stdin) for t in r["terminals"] if t["live"]])'); do
        bridge close-terminal "$key" || true
    done
    rm -rf "$T"
    HOME=$real defaults delete $id 2>/dev/null || true
}
real=$HOME
mkdir "$T/bin" "$T/user" "$T/project" "$T/seen"
cp -R "$build" "$T/Meridian.app"
for name in claude codex agy opencode; do
    sed "s|@SEEN@|$T/seen|" > "$T/bin/$name" <<'P'
#!/usr/bin/python3
import json, os, socket, sys, time
a = sys.argv
if "--version" in a: print("opencode v2.5.1"); sys.exit()
if a[1:] == ["auth", "status"]: print('{"loggedIn": true}'); sys.exit()
if a[1:] == ["login", "status"]: print("Logged in"); sys.exit()
if "app-server" in a and "--listen" in a:
    s = socket.socket(socket.AF_UNIX); s.bind(a[-1][len("unix://"):]); s.listen()
    while os.path.exists(a[0]): time.sleep(1)  # Ends with the probe's folder.
    os.unlink(a[-1][len("unix://"):]); sys.exit()
key = os.environ.get("MERIDIAN_TERMINAL")
if not key or not os.isatty(0): sys.exit(1)
json.dump(a, open("@SEEN@/" + key + ".args", "w"))
print("Stand-in " + os.path.basename(a[0]) + " in " + key, flush=True)
for text in sys.stdin:
    print("Received: " + text.strip(), flush=True)
    open("@SEEN@/" + key + ".typed", "a").write(text)
P
    chmod +x "$T/bin/$name"
done
echo "commit $(git -C "$here" rev-parse HEAD), uncommitted files: $(git -C "$here" status --short | wc -l | tr -d ' ')"
for file in "$here"/../../Sources/*.py; do cmp "$file" "$build/Contents/Resources/$(basename "$file")" || exit 1; done
echo "bundle Python modules match Sources"
cmp "$build/Contents/MacOS/Meridian" "$T/Meridian.app/Contents/MacOS/Meridian"
echo "copied executable matches the build"
diff -r "$build/Contents/Resources" "$T/Meridian.app/Contents/Resources"
echo "copied Resources match the build"
/usr/libexec/PlistBuddy -c "Set CFBundleIdentifier $id" "$T/Meridian.app/Contents/Info.plist"
codesign --force --sign - "$T/Meridian.app" 2>/dev/null
# The copy's signature names its own bundle ID, so its executable differs from the build's there. With one signature on
# copies of both files, any other difference would show.
cp "$build/Contents/MacOS/Meridian" "$T/built"
cp "$T/Meridian.app/Contents/MacOS/Meridian" "$T/launched"
codesign --remove-signature "$T/built" "$T/launched"
codesign --sign - --identifier compare "$T/built" "$T/launched" 2>/dev/null
cmp "$T/built" "$T/launched"
echo "the re-signed executable, which is launched, equals the build's apart from its signature"
clang -fobjc-arc -dynamiclib -framework Cocoa -framework UserNotifications "$here/HandoffAppProbe.m" -o "$T/probe.dylib"
unset BEADS_DIR MERIDIAN_TERMINAL MERIDIAN_ISSUE MERIDIAN_VIEW_DIR CODEX_HOME CLAUDECODE CLAUDE_CODE_ENTRYPOINT PYTHONPATH
export HOME="$T/user" MERIDIAN_HOME="$T/data" SHELL=/bin/sh PATH="$T/bin:/usr/bin:/bin"
git init -qb main "$T/project"
echo one > "$T/project/note.txt"
git -C "$T/project" add .
git -C "$T/project" -c user.name=Probe -c user.email=probe@example.invalid commit -qm Start
trap finish EXIT
PROBE_TITLE="Recover uploads"
stream=$(bridge create "$PROBE_TITLE" "$T/project" "" claude)
bridge open "$stream"
echo two > "$(bridge list | python3 -c 'import json,sys;print(json.load(sys.stdin)[0]["folder"])')/note.txt"
PROBE_STREAM=$stream PROBE_TITLE=$PROBE_TITLE PROBE_IMAGE=$image DYLD_INSERT_LIBRARIES="$T/probe.dylib" \
    "$T/Meridian.app/Contents/MacOS/Meridian" -didMigrateBrandPreferences YES 2>"$T/app.log" || { tail -20 "$T/app.log"; exit 1; }
bridge list | python3 -c '
import json, os, sys
tabs = json.load(sys.stdin)[0]["terminals"][1:]
agents = ["codex", "opencode", "agy", "claude"]
failed = [t["provider"] for t in tabs] != ["shell"] + agents + agents
print("FAIL" if failed else "PASS", "new tabs:", *[t["provider"] for t in tabs])
for n, t in enumerate(tabs[1:]):
    base = os.path.join(sys.argv[1], t["id"])
    prompt = [a for a in json.load(open(base + ".args")) if a.startswith("Continue this work")]
    typed = open(base + ".typed").read().strip() if os.path.exists(base + ".typed") else ""
    ok = t["live"] and (len(prompt) == 1 and " M note.txt" in prompt[0] if n < 4 else not prompt) and typed == "typed for " + t["provider"]
    failed |= not ok
    print("PASS" if ok else "FAIL", "Hand off" if n < 4 else "+", t["id"], t["provider"], "live" if t["live"] else "offline", "prompts:", len(prompt), "typed:", repr(typed))
sys.exit(failed)' "$T/seen"
