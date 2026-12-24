#!/bin/bash
# Quits and reopens the real app over terminals that run under meridian-host, and compares what each terminal shows.
# Usage: scripts/probes/session_app.sh BUILD_APP RECORDINGS OUT [PREVIOUS_APP] [REOPENS]
#   BUILD_APP     a Meridian.app that build.sh produced
#   RECORDINGS    a folder with claude.raw, codex.raw, agy.raw and opencode.raw: what each real CLI printed, made with
#                 session-host/record.py. They can hold private text: keep them out of the repository.
#   OUT           where the texts and pictures go
#   PREVIOUS_APP  optional: a build of an earlier release, which then opens the same terminals and types into them
#   REOPENS       how often the app is opened again, 5 by default: the first takes pictures, the others time each terminal
# The app runs as a copy with its own bundle ID, home folder, data, sockets and an empty Beads store, so the installed
# app and its workstreams are untouched. Claude, Codex, Antigravity and OpenCode are stand-ins that answer the app's
# checks, print their recording and print it again when their size changes, as a TUI paints again. The shell is zsh,
# which prints 10 MB of scrollback and then 16 and 24-bit colours. A sixth terminal, a second Claude, runs under dtach,
# as every terminal started before meridian-host does. The programs print only after the app has opened, as they
# would in use; then the app is quit and, after 11 s of quiet so each host compresses its scrollback, opened REOPENS
# times. The last opening types into every terminal; at the end the dtach terminal is closed. Four to six minutes.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
build=$(cd "$1" && pwd)
recordings=$(cd "$2" && pwd)
out=$(mkdir -p "$3" && cd "$3" && pwd)
previous=${4:-}
reopens=${5:-5}
id=local.meridian.session-probe
T=$(cd "$(mktemp -d /tmp/msp.XXXX)" && pwd -P)
real=$HOME
# The data folder of the owner's own app, whose socket folder this probe must never touch.
real_root=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]) if sys.argv[1] else sys.argv[2])' \
    "${MERIDIAN_HOME:-}" "$HOME/Library/Application Support/Meridian")
bridge() { python3 -W ignore "$T/Meridian.app/Contents/Resources/streams.py" "$@"; }
finish() {
    for key in ${keys//,/ }; do bridge close-terminal "$key" >/dev/null 2>&1 || true; done
    # A host left running by a failed close ends with its program.
    if [ -n "$sockets" ]; then
        for pid in $(/usr/sbin/lsof -t -a -c meridian-host +D "$sockets" 2>/dev/null); do kill "$pid" 2>/dev/null || true; done
        rm -rf "$sockets"
    fi
    cat "$T/user/Library/Logs/Meridian/"workstream-*.log > "$out/app-workstream.log" 2>/dev/null || true
    rm -rf "$T"
    HOME=$real defaults delete $id 2>/dev/null || true
    HOME=$real defaults delete $id.previous 2>/dev/null || true
}
keys="" sockets=""
trap finish EXIT
mkdir "$T/bin" "$T/user" "$T/project" "$T/seen"
for name in claude codex agy opencode; do [ -s "$recordings/$name.raw" ] || { echo "no $recordings/$name.raw"; exit 1; }; done
cp -R "$build" "$T/Meridian.app"
for name in claude codex agy opencode; do
    sed -e "s|@SEEN@|$T/seen|" -e "s|@GO@|$T/go|" -e "s|@RECORDING@|$recordings/$name.raw|" > "$T/bin/$name" <<'P'
#!/usr/bin/python3
import os, socket, sys, time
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
while not os.path.exists("@GO@"): time.sleep(0.05)
import fcntl, struct, termios, tty
tty.setraw(0)  # As a TUI does: no echo of what the app answers or types.
rows, cols = struct.unpack("HHHH", fcntl.ioctl(1, termios.TIOCGWINSZ, bytes(8)))[:2]
open("@SEEN@/" + key + ".size", "w").write(f"{cols} {rows}\n")
data = open("@RECORDING@", "rb").read()
def paint():
    for i in range(0, len(data), 2048):
        os.write(1, data[i:i + 2048]); time.sleep(0.002)
import select, signal
resized = [False]  # A TUI paints its screen again when its size changes; this one only has its recording.
signal.signal(signal.SIGWINCH, lambda *_: resized.__setitem__(0, True))
paint()
open("@SEEN@/" + key + ".done", "w").close()
while True:  # What the app types, kept out of the screen so the screens stay comparable.
    ready = select.select([0], [], [], 0.1)[0]
    if resized[0]:
        time.sleep(0.05)
        resized[0] = False
        paint()
    if ready:
        text = os.read(0, 4096)
        if not text: break
        open("@SEEN@/" + key + ".typed", "ab").write(text)
P
    chmod +x "$T/bin/$name"
done
cat > "$T/user/.zshrc" <<Z
PS1='probe %# '
while [ ! -e $T/go ]; do sleep 0.05; done
seq -f "%06g of the shell's ten megabytes of scrollback, printed to time a reopen of a long history ......" 1 100000
for i in {1..60}; do print "line \$i of the shell's scrollback"; done
print 16 colours:; for i in {0..15}; do printf '\e[48;5;%dm %2d \e[0m' \$i \$i; done; echo
print 24-bit colours:; for i in {0..79}; do printf '\e[48;2;%d;%d;160m \e[0m' \$((i*3)) \$((255-i*3)); done; echo
touch $T/seen/\$MERIDIAN_TERMINAL.done
Z
echo "commit $(git -C "$here" rev-parse HEAD), uncommitted files: $(git -C "$here" status --short | wc -l | tr -d ' ')"
for file in "$here"/../../Sources/*.py; do cmp "$file" "$build/Contents/Resources/$(basename "$file")" || exit 1; done
echo "bundle Python modules match Sources"
cmp "$build/Contents/MacOS/Meridian" "$T/Meridian.app/Contents/MacOS/Meridian"
cmp "$build/Contents/Helpers/meridian-host" "$T/Meridian.app/Contents/Helpers/meridian-host"
echo "copied executable and meridian-host match the build"
/usr/libexec/PlistBuddy -c "Set CFBundleIdentifier $id" "$T/Meridian.app/Contents/Info.plist"
codesign --force --sign - "$T/Meridian.app" 2>/dev/null
if [ -n "$previous" ]; then
    cp -R "$previous" "$T/Previous.app"
    /usr/libexec/PlistBuddy -c "Set CFBundleIdentifier $id.previous" "$T/Previous.app/Contents/Info.plist"
    codesign --force --sign - "$T/Previous.app" 2>/dev/null
    [ -e "$T/Previous.app/Contents/Helpers/meridian-host" ] && { echo "the previous app already has meridian-host"; exit 1; }
fi
clang -fobjc-arc -dynamiclib -framework Cocoa -framework CoreImage -framework IOSurface -framework UserNotifications "$here/SessionAppProbe.m" -o "$T/probe.dylib"
unset BEADS_DIR MERIDIAN_TERMINAL MERIDIAN_ISSUE MERIDIAN_VIEW_DIR CODEX_HOME CLAUDECODE CLAUDE_CODE_ENTRYPOINT PYTHONPATH
export HOME="$T/user" MERIDIAN_HOME="$T/data" SHELL=/bin/zsh PATH="$T/bin:/usr/bin:/bin" TERM=xterm-256color
# The copy's socket folder, from its own data folder. Cleanup touches it only once it is known to be new and the
# probe's: never the installed app's folder, and never one that existed before.
folder=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import streams; print(streams.TERMINALS)' "$T/Meridian.app/Contents/Resources")
installed=$(python3 -c 'import hashlib, os, sys; print(f"/tmp/meridian-{hashlib.sha256(sys.argv[1].encode()).hexdigest()[:12]}-{os.getuid()}")' "$real_root")
case "$folder" in /tmp/meridian-*) ;; *) echo "unexpected socket folder $folder"; exit 1;; esac
[ "$folder" != "$installed" ] || { echo "the copy would use the installed app's socket folder"; exit 1; }
[ ! -e "$folder" ] && [ ! -L "$folder" ] || { echo "the socket folder $folder exists already"; exit 1; }
git init -qb main "$T/project"
echo one > "$T/project/note.txt"
git -C "$T/project" add .
git -C "$T/project" -c user.name=Probe -c user.email=probe@example.invalid commit -qm Start
title="Session host probe"
stream=$(bridge create "$title" "$T/project" "" claude)
bridge open "$stream"
keys=$stream
for provider in codex agy opencode shell; do
    key=$(bridge add-terminal "$stream" "$provider")
    bridge open "$key"
    keys="$keys,$key"
done
shellkey=$key
# The sixth starts under dtach, as the owner's existing terminals did.
touch "$T/data/use-dtach"
dtachkey=$(bridge add-terminal "$stream" claude)
bridge open "$dtachkey"
rm "$T/data/use-dtach"
keys="$keys,$dtachkey"
# Created by this run, a real folder and the user's own: only now may cleanup touch it.
[ -d "$folder" ] && [ ! -L "$folder" ] && [ "$(stat -f %u "$folder")" = "$(id -u)" ] || { echo "the socket folder is not the probe's"; exit 1; }
sockets=$folder
echo "terminals $keys (Claude, Codex, Antigravity, OpenCode, shell, Claude on dtach) in $sockets"
hosts() {
    for key in ${keys//,/ }; do
        host=$(/usr/sbin/lsof -t -a -c meridian-host -c dtach "$sockets/$key" 2>/dev/null | head -1 || true)
        echo "$key runs under $(ps -o comm= -p "$host" 2>/dev/null || echo nothing) pid ${host:-none}"
    done
}
hosts | tee "$T/hosts-before"
log() { cat "$T/user/Library/Logs/Meridian/"workstream-*.log 2>/dev/null; }
launch() {  # APP ROUND [extra env...]
    local app=$1 round=$2; shift 2
    env CFFIXED_USER_HOME="$T/user" PROBE_STREAM="$stream" PROBE_TITLE="$title" PROBE_KEYS="$keys" PROBE_OUT="$out" PROBE_ROUND="$round" \
        PROBE_SEEN="$T/seen" PROBE_LOG="$(ls "$T/user/Library/Logs/Meridian/"workstream-*.log 2>/dev/null | tail -1)" \
        PROBE_PICTURES="${keys%%,*},$shellkey" PROBE_COMPLETE="24-bit colours:" "$@" DYLD_INSERT_LIBRARIES="$T/probe.dylib" \
        "$app/Contents/MacOS/Meridian" -didMigrateBrandPreferences YES 2>"$T/app.log" | sed "s/^/  [$round] /" | tee -a "$T/run.log" \
        || { tail -20 "$T/app.log"; cp "$T/app.log" "$out/app-$round.log"; exit 1; }
}
echo "open the app; the programs print while it shows them"
launch "$T/Meridian.app" 0 PROBE_GO="$T/go"
for key in ${keys//,/ }; do if [ -e "$T/seen/$key.size" ]; then echo "  $key printed into $(cat "$T/seen/$key.size") columns and rows"; fi; done
for ((round = 1; round <= reopens; round++)); do
    sleep 11
    echo "quit, 11 s of quiet, and open the app again ($round of $reopens)"
    if [ $round = $reopens ]; then launch "$T/Meridian.app" "$round" PROBE_TYPE="typed in the new build"
    else launch "$T/Meridian.app" "$round"; fi
done
failed=0
# What each terminal shows is compared whole, except two: the shell's 10 MB is cut at the top by the view's and the
# host's own scrollback limits, so its last 1000 lines count; dtach repaints only the screen, so its last 47 lines.
part() { case $2 in "$shellkey") tail -n 1000 "$1";; "$dtachkey") tail -n 47 "$1";; *) cat "$1";; esac; }
for key in ${keys//,/ }; do
    for ((round = 1; round <= reopens; round++)); do
        if cmp -s <(part "$out/0-$key.txt" "$key") <(part "$out/$round-$key.txt" "$key"); then same=$((${same:-0} + 1)); else
            failed=1; echo "FAIL $key differs after reopen $round:"; diff <(part "$out/0-$key.txt" "$key") <(part "$out/$round-$key.txt" "$key") | head -8; fi
    done
done
echo "texts equal to the first opening: ${same:-0} of $(( reopens * 6 ))"
echo "the shell's text: $(wc -c < "$out/0-$shellkey.txt") bytes first, $(wc -c < "$out/$reopens-$shellkey.txt") bytes after the last reopen"
grep "COMPLETE" "$T/run.log" || true
python3 - "$T/run.log" "$keys" <<'S' || failed=1
import re, statistics, sys
names = dict(zip(sys.argv[2].split(","), ["Claude", "Codex", "Antigravity", "OpenCode", "shell", "Claude on dtach"]))
times = {}
for line in open(sys.argv[1]):
    m = re.search(r"\[(\d+)\] TIME (\S+) ([\d.]+) ms from the attach \(meridian-host.*; none ([-\d.]+) ms after it", line)
    if m: times.setdefault(m[2], []).append((float(m[4]), float(m[3])))
# Each time lies between the last read that found no text and the read that found it. A busy main thread can leave
# a gap between the two; only a terminal still empty after 100 ms fails.
late = uncertain = 0
for key, values in times.items():
    found = [b for a, b in values]
    late += sum(a >= 100 for a, b in values)
    uncertain += sum(a < 100 <= b for a, b in values)
    print(f"attach to first text, {names[key]} ({key}): {len(values)} times, median {statistics.median(found):.1f} ms, "
          f"worst {max(found):.1f} ms")
total = sum(len(v) for v in times.values())
print(f"under 100 ms: {total - late - uncertain} of {total}; empty after 100 ms: {late}; "
      f"empty before and shown after 100 ms with no read between: {uncertain}")
sys.exit(1 if late else 0)
S
grep "TIME $dtachkey" "$T/run.log" || true
# What the last opening typed reached each program: the stand-ins keep it in a file, zsh shows it on its screen.
for key in ${keys//,/ }; do
    if [ "$key" = "$shellkey" ]; then
        python3 - "$sockets/$key" "typed in the new build $key" <<'C' && echo "PASS $key received what the new build typed" || { failed=1; echo "FAIL $key did not receive what the new build typed"; }
import socket, struct, sys, time
s = socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.settimeout(0.2)
s.sendall(bytes([1]) + bytes(9) + bytes([3, 0]) + struct.pack("HHHH", 47, 118, 0, 0))
seen, end = b"", time.time() + 10
while time.time() < end and sys.argv[2].encode() not in seen:
    try: seen += s.recv(1 << 20)
    except socket.timeout: pass
sys.exit(0 if sys.argv[2].encode() in seen else 1)
C
    else
        grep -q "typed in the new build $key" "$T/seen/$key.typed" 2>/dev/null \
            && echo "PASS $key received what the new build typed" || { failed=1; echo "FAIL $key did not receive what the new build typed"; }
    fi
done
for key in ${keys%%,*} $shellkey; do
    if [ -e "$out/0-$key.png" ] && [ -e "$out/1-$key.png" ]; then echo "pictures of $key before and after: $out/0-$key.png $out/1-$key.png"; fi
done
echo "meridian-host attaches in the log: $(log | grep -c "meridian-host socket attached" || true)"
echo "dtach attaches in the log: $(log | grep -c "dtach socket attached" || true)"
hosts > "$T/hosts-after"
cmp -s "$T/hosts-before" "$T/hosts-after" && echo "the same hosts before and after: yes" || { failed=1; echo "FAIL the hosts changed"; cat "$T/hosts-after"; }
if [ -n "$previous" ]; then
    echo "the previous release's bridge lists:"
    python3 -W ignore "$T/Previous.app/Contents/Resources/streams.py" list | python3 -c '
import json, sys
for row in json.load(sys.stdin):
    print("  ", row["title"], [(t["provider"], "live" if t["live"] else "offline") for t in row["terminals"]])'
    echo "open the terminals in the previous release and type into each"
    launch "$T/Previous.app" previous PROBE_TYPE="typed in the previous release" PROBE_TIMING=no
    launch "$T/Meridian.app" after-previous
    for key in ${keys//,/ }; do
        grep -q "typed in the previous release $key" "$T/seen/$key.typed" "$out/after-previous-$key.txt" 2>/dev/null \
            && echo "PASS $key received what the previous release typed" || { failed=1; echo "FAIL $key did not receive it"; }
    done
    echo "the previous release's close button on the shell:"
    PATH="$T/bin:/usr/bin:/bin" python3 -W ignore "$T/Previous.app/Contents/Resources/streams.py" close-terminal "$shellkey" 2>&1 | sed 's/^/  /' || true
    host=$(/usr/sbin/lsof -t -a -c meridian-host "$sockets/$shellkey" 2>/dev/null | head -1 || true)
    echo "  the shell's host afterwards: ${host:-gone}"
fi
echo "the new build closes the dtach terminal, as its close button does:"
bridge close-terminal "$dtachkey" 2>&1 | sed 's/^/  /' || true
for _ in $(seq 50); do [ -e "$sockets/$dtachkey" ] || break; sleep 0.1; done
host=$(/usr/sbin/lsof -t -a -c dtach "$sockets/$dtachkey" 2>/dev/null | head -1 || true)
if [ -z "$host" ] && [ ! -e "$sockets/$dtachkey" ]; then echo "PASS no dtach and no socket left for $dtachkey"
else failed=1; echo "FAIL $dtachkey still has dtach ${host:-none} or its socket"; fi
[ $failed = 0 ] && echo PASS || echo FAIL
exit $failed
