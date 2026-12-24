#!/bin/bash
# Shows the code graph working in the real app: the warm-up on opening a workstream, the agent's session guide, the
# Inspector's row and its rebuild button, and the blast radius that a reviewer the app starts receives.
# Usage: scripts/probes/code_graph_app.sh BUILD_APP [IMAGE.png]
#   BUILD_APP   a Meridian.app that build.sh produced. The probe runs a copy with its own bundle ID, preferences, home
#               folder and data, so the installed app and its workstreams are untouched. Its window opens for about a minute.
# The agent and the reviewers are stand-ins that record what they are given. Everything of Meridian's is real.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
build=$(cd "$1" && pwd)
image=${2:-/dev/null}
id=local.meridian.code-graph-probe
T=$(cd "$(mktemp -d /tmp/mcg.XXXX)" && pwd -P)
bridge() { /usr/bin/python3 -W ignore "$T/Meridian.app/Contents/Resources/streams.py" "$@"; }
finish() {
    for key in $(bridge list | /usr/bin/python3 -c 'import json,sys;print(*[t["id"] for r in json.load(sys.stdin) for t in r["terminals"] if t["live"]])'); do
        bridge close-terminal "$key" || true
    done
    rm -rf "$T"
    HOME=$real defaults delete $id 2>/dev/null || true
}
real=$HOME
mkdir "$T/bin" "$T/user" "$T/project" "$T/seen"
cp -R "$build" "$T/Meridian.app"
for name in claude codex; do
    sed "s|@SEEN@|$T/seen|" > "$T/bin/$name" <<'P'
#!/usr/bin/python3
import json, os, sys, time
a = sys.argv
if a[1:] == ["auth", "status"]: print('{"loggedIn": true}'); sys.exit()
if a[1:] == ["login", "status"]: print("Logged in"); sys.exit()
if a[1:] == ["debug", "models"]:
    print(json.dumps(dict(models=[dict(slug="gpt-9", visibility="list", priority=1, supported_reasoning_levels=[dict(effort="high")])])))
    sys.exit()
if "exec" in a or "-p" in a:
    text = sys.stdin.read()
    if "blastRadius" in text or '"diff"' in text or '\\"diff\\"' in text:
        open("@SEEN@/review-" + os.path.basename(a[0]), "w").write(text)
    if "-o" in a: open(a[a.index("-o") + 1], "w").write("PASS\nStand-in.")
    print(json.dumps(dict(type="result", is_error=False, result="PASS\nStand-in.", modelUsage={"stand-in": {}})))
    sys.exit()
if not os.environ.get("MERIDIAN_TERMINAL") or not os.isatty(0): sys.exit(1)
print("Stand-in " + os.path.basename(a[0]), flush=True)
# What an agent's shell tool would do in this terminal.
import subprocess
with open("@SEEN@/terminal", "w") as seen:
    subprocess.run("command -v meridian-graph; meridian-graph callers fee", shell=True, stdout=seen, stderr=seen)
for line in sys.stdin: pass
P
    chmod +x "$T/bin/$name"
done
root=$(cd "$here/../.." && pwd)
changed=$(git -C "$root" status --short)
[ -z "$changed" ] || { echo "FAIL commit first: the build must come from a commit"; echo "$changed"; exit 1; }
echo "commit $(git -C "$root" rev-parse HEAD), nothing uncommitted"
# build.sh signs what it copies. Without the signature only the size of the last segment, in the header, may differ.
unsigned() { cp "$1" "$T/unsigned"; codesign --remove-signature "$T/unsigned"; dwarfdump --uuid "$T/unsigned" | cut -d' ' -f2; tail -c +16385 "$T/unsigned" | shasum -a 256 | cut -d' ' -f1; rm "$T/unsigned"; }
for pair in "MacOS/Meridian $(swift build --package-path "$root" -c release --show-bin-path)/Meridian" \
            "Helpers/meridian-ts $root/build/helpers/$(uname -m)/meridian-ts" "Helpers/meridian-host $root/build/helpers/$(uname -m)/meridian-host"; do
    file=${pair%% *} output=${pair#* }
    [ "$(unsigned "$build/Contents/$file")" = "$(unsigned "$output")" ] || { echo "FAIL $file is not the build output"; exit 1; }
    [ "$output" -nt "$root/scripts/meridian_ts.c" ] || [ "$file" != Helpers/meridian-ts ] || { echo "FAIL $file is older than its source"; exit 1; }
    echo "$file is the build output:" $(unsigned "$output")
done
cmp "$root/scripts/meridian-graph" "$build/Contents/Helpers/meridian-graph"
for file in "$here"/../../Sources/*.py; do cmp "$file" "$build/Contents/Resources/$(basename "$file")" || exit 1; done
echo "bundle Python modules match Sources"
diff -r "$build/Contents" "$T/Meridian.app/Contents"
echo "the copy matches the build"
/usr/libexec/PlistBuddy -c "Set CFBundleIdentifier $id" "$T/Meridian.app/Contents/Info.plist"
codesign --force --sign - "$T/Meridian.app" 2>/dev/null
clang -fobjc-arc -dynamiclib -framework Cocoa -framework UserNotifications "$here/CodeGraphAppProbe.m" -o "$T/probe.dylib"
unset BEADS_DIR MERIDIAN_TERMINAL MERIDIAN_ISSUE MERIDIAN_VIEW_DIR CODEX_HOME CLAUDECODE CLAUDE_CODE_ENTRYPOINT PYTHONPATH MERIDIAN_TS_BIN
export HOME="$T/user" MERIDIAN_HOME="$T/data" SHELL=/bin/sh PATH="$T/bin:/usr/bin:/bin"
git init -qb main "$T/project"
printf 'def fee(n):\n    return n * 3\n' > "$T/project/core.py"
printf 'from core import fee\n\n\ndef invoice(n):\n    return fee(n)\n' > "$T/project/app.py"
git -C "$T/project" add .
git -C "$T/project" -c user.name=Probe -c user.email=probe@example.invalid commit -qm Start
trap finish EXIT
stream=$(bridge create "Graph probe" "$T/project" "" claude)
bridge open "$stream"
row() { bridge list | /usr/bin/python3 -c 'import json,sys;r=json.load(sys.stdin)[0];print(r["folder"] if sys.argv[1]=="folder" else json.dumps(r.get("codeGraph")))' "$1"; }
for _ in $(seq 60); do case $(row graph) in *'"ready"'*) break ;; esac; sleep 0.5; done
echo "after opening the workstream: codeGraph $(row graph)"
case $(row graph) in *'"files": 2'*) echo "PASS the warm-up indexed the project" ;; *) echo "FAIL warm-up"; exit 1 ;; esac
for _ in $(seq 40); do grep -q "invoice" "$T/seen/terminal" 2>/dev/null && break; sleep 0.5; done
sed 's/^/    /' "$T/seen/terminal"
grep -qx "$T/Meridian.app/Contents/Helpers/meridian-graph" "$T/seen/terminal" && grep -q "invoice.*app.py:5" "$T/seen/terminal" \
    || { echo "FAIL meridian-graph in the agent's terminal"; exit 1; }
echo "PASS meridian-graph is on the PATH of the agent's terminal and answers there"
folder=$(row folder)
sid=$(sqlite3 "$T/data/activity.sqlite" "SELECT session FROM activity WHERE id='$stream'")
hook() { MERIDIAN_ISSUE=$stream MERIDIAN_TERMINAL=$stream bridge hook "$stream" "$sid"; }
echo "{\"session_id\":\"$sid\",\"hook_event_name\":\"SessionStart\",\"source\":\"startup\",\"cwd\":\"$folder\"}" | hook > "$T/start"
grep -q "meridian-graph map \[PATH\]" "$T/start" || { echo "FAIL no guide at session start"; cat "$T/start"; exit 1; }
echo "PASS the session start hook tells the agent about meridian-graph"
printf 'def fee(n, rate):\n    return n * rate\n' > "$folder/core.py"
printf 'def extra():\n    return 1\n' > "$folder/extra.py"
/usr/bin/python3 - "$sid" <<'P' | hook > /dev/null
import json, sys
print(json.dumps(dict(session_id=sys.argv[1], hook_event_name="Stop", last_assistant_message=
    "Done.\n\n<!-- meridian-review\nRequest: fee takes a rate\nEvidence: Not run.\n-->")))
P
impact=$(ls "$T"/data/review-packets/*/impact.txt)
echo "impact.txt of the handoff made by the stop hook:"
sed 's/^/    /' "$impact"; echo
bridge bot-pause reviewer 0
PROBE_TITLE="Graph probe" PROBE_IMAGE=$image PROBE_SEEN="$T/seen" PROBE_FOLDER="$folder" DYLD_INSERT_LIBRARIES="$T/probe.dylib" \
    "$T/Meridian.app/Contents/MacOS/Meridian" -didMigrateBrandPreferences YES 2>"$T/app.log" || { tail -20 "$T/app.log"; exit 1; }
/usr/bin/python3 - "$T/seen" <<'P'
import json, sys
from pathlib import Path
for name in ("claude", "codex"):
    text = (Path(sys.argv[1]) / f"review-{name}").read_text()
    sent = json.loads(json.loads(text)["message"]["content"][0]["text"] if name == "claude" else text)
    ok = "invoice [calls:imported] app.py:5: return fee(n)" in sent.get("blastRadius", "") and "app.py" not in sent["diff"]
    print("PASS" if ok else "FAIL", f"the {name} reviewer started by the app was told of the caller outside the diff")
    if not ok: sys.exit(1)
P
echo "ALL PASSED"
