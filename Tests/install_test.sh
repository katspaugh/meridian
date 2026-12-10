#!/bin/sh
# End-to-end checks for install.sh against a local fake release server.
# Usage: sh Tests/install_test.sh
# Every install goes to a temporary MERIDIAN_PREFIX. osascript and open are shims, so the
# installed Meridian.app and any other running Meridian are never touched.
set -u
repo=$(cd "$(dirname "$0")/.." && pwd)
installer=$repo/install.sh
work=$(mktemp -d)
server_pid=
fake_pid=
cleanup() {
    [ -n "$fake_pid" ] && kill "$fake_pid" 2>/dev/null
    [ -n "$server_pid" ] && kill "$server_pid" 2>/dev/null
    rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP

failures=0
pass() { echo "ok   $1"; }
failed() { echo "FAIL $1: $2"; failures=$((failures + 1)); }

# A real executable named Meridian, so a running copy looks like the app to pgrep and ps.
# (A copied system binary such as /bin/sleep is killed on launch.)
printf '#include <unistd.h>\nint main(void) { for (;;) pause(); }\n' > "$work/fake.c"
cc -o "$work/fake-meridian" "$work/fake.c" || { echo "FAIL could not compile the fake app"; exit 1; }

# --- Fake release: Meridian-VERSION-ARCH.zip and SHA256SUMS under download/vVERSION ---
fake_release() { # VERSION [corrupt]
    dir=$work/srv/download/v$1
    mkdir -p "$dir"
    for arch in arm64 x86_64; do
        app=$work/stage/$1-$arch/Meridian.app
        mkdir -p "$app/Contents/MacOS"
        cp "$work/fake-meridian" "$app/Contents/MacOS/Meridian"
        echo "$1 $arch" > "$app/Contents/marker"
        cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.meridian.install-test</string>
<key>CFBundleExecutable</key><string>Meridian</string>
<key>CFBundleShortVersionString</key><string>$1</string>
</dict></plist>
PLIST
        [ "$1" = 0.1.0 ] && echo stale > "$app/Contents/only-in-0.1.0"
        ditto -c -k --keepParent "$app" "$dir/Meridian-$1-$arch.zip"
    done
    (cd "$dir" && shasum -a 256 Meridian-*.zip > SHA256SUMS)
    if [ "${2:-}" = corrupt ]; then
        echo corrupted >> "$dir/Meridian-$1-arm64.zip"
    fi
}
fake_release 0.1.0
fake_release 0.2.0
fake_release 0.3.0 corrupt
echo 0.1.0 > "$work/latest"

# --- Server: /latest redirects to /tag/vLATEST, as GitHub does ---
cat > "$work/server.py" <<'PY'
import functools, http.server, sys
work = sys.argv[1]

class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def route(self):
        if self.path == "/latest":
            latest = open(work + "/latest").read().strip()
            self.send_response(302)
            self.send_header("Location", "/tag/v" + latest)
            self.end_headers()
            return True
        if self.path.startswith("/tag/"):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        return False

    def do_HEAD(self):
        if not self.route():
            super().do_HEAD()

    def do_GET(self):
        if not self.route():
            super().do_GET()

server = http.server.HTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=work + "/srv"))
open(work + "/port", "w").write(str(server.server_port))
server.serve_forever()
PY
/usr/bin/python3 -I "$work/server.py" "$work" &
server_pid=$!
i=0
while [ ! -s "$work/port" ] && [ $i -lt 100 ]; do sleep 0.1; i=$((i + 1)); done
[ -s "$work/port" ] || { echo "FAIL server did not start"; exit 1; }
base=http://127.0.0.1:$(cat "$work/port")

# --- Shims first on PATH ---
shims=$work/shims
mkdir -p "$shims"
cat > "$shims/uname" <<SH
#!/bin/sh
if [ "\${1:-}" = -m ]; then echo "\${FAKE_ARCH:-arm64}"; else exec /usr/bin/uname "\$@"; fi
SH
# Quitting only ends the fake app this test started, never a real Meridian.
cat > "$shims/sw_vers" <<SH
#!/bin/sh
if [ "\${1:-}" = -productVersion ]; then echo "\${FAKE_MACOS:-26.1}"; else exec /usr/bin/sw_vers "\$@"; fi
SH
cat > "$shims/osascript" <<SH
#!/bin/sh
echo "\$*" >> "$work/osascript.log"
[ -s "$work/fake.pid" ] && kill "\$(cat "$work/fake.pid")"
exit 0
SH
cat > "$shims/open" <<SH
#!/bin/sh
echo "\$*" >> "$work/open.log"
exit 1
SH
chmod +x "$shims"/*
PATH=$shims:$PATH
export PATH
for tool in uname sw_vers osascript open; do
    [ "$(command -v "$tool")" = "$shims/$tool" ] || { echo "FAIL $tool shim is not first on PATH"; exit 1; }
done

prefix=$work/prefix
mkdir -p "$prefix" "$work/home"
app=$prefix/Meridian.app
case $(cd "$prefix" && pwd -P) in /Applications*) echo "FAIL refusing to use /Applications"; exit 1 ;; esac

# run_install [VAR=value ...]: runs install.sh with the test environment, output in $work/out.
run_install() {
    env HOME="$work/home" MERIDIAN_PREFIX="$prefix" MERIDIAN_DOWNLOAD_BASE="$base" MERIDIAN_NO_OPEN=1 \
        MERIDIAN_TTY="$work/answer" "$@" sh "$installer" > "$work/out" 2>&1 < /dev/null
}
marker() { cat "$app/Contents/marker" 2>/dev/null; }

# fresh: the latest version, no quarantine, one closing line.
echo n > "$work/answer"
if run_install; then
    if [ "$(marker)" != "0.1.0 arm64" ]; then
        failed fresh "installed '$(marker)', expected '0.1.0 arm64'"
    elif xattr -p com.apple.quarantine "$app" > /dev/null 2>&1; then
        failed fresh "the app is quarantined"
    elif [ "$(tail -n 1 "$work/out")" != "Meridian 0.1.0 is installed in $app." ]; then
        failed fresh "unexpected closing line: $(tail -n 1 "$work/out")"
    else
        pass fresh
    fi
else
    failed fresh "install.sh failed: $(cat "$work/out")"
fi

# upgrade: a named version replaces the whole app.
if run_install MERIDIAN_VERSION=0.2.0 && [ "$(marker)" = "0.2.0 arm64" ] && [ ! -e "$app/Contents/only-in-0.1.0" ]; then
    pass upgrade
else
    failed upgrade "marker '$(marker)': $(cat "$work/out")"
fi

# bad-checksum: a corrupted zip aborts and leaves the previous app in place.
if run_install MERIDIAN_VERSION=0.3.0; then
    failed bad-checksum "install.sh succeeded"
elif [ "$(marker)" != "0.2.0 arm64" ]; then
    failed bad-checksum "previous app changed to '$(marker)'"
else
    pass bad-checksum
fi

# missing-release: a version that does not exist aborts and leaves the app in place.
if run_install MERIDIAN_VERSION=9.9.9; then
    failed missing-release "install.sh succeeded"
elif [ "$(marker)" != "0.2.0 arm64" ]; then
    failed missing-release "previous app changed to '$(marker)'"
else
    pass missing-release
fi

# old-macos: macOS before 26 aborts before downloading and leaves the app in place.
if run_install FAKE_MACOS=15.6 MERIDIAN_VERSION=0.1.0; then
    failed old-macos "install.sh succeeded"
elif [ "$(marker)" != "0.2.0 arm64" ]; then
    failed old-macos "previous app changed to '$(marker)'"
elif ! grep -q "macOS 26 or later" "$work/out"; then
    failed old-macos "unexpected message: $(cat "$work/out")"
else
    pass old-macos
fi

# arch: an Intel Mac gets the x86_64 zip.
if run_install FAKE_ARCH=x86_64 MERIDIAN_VERSION=0.2.0 && [ "$(marker)" = "0.2.0 x86_64" ]; then
    pass arch
else
    failed arch "marker '$(marker)': $(cat "$work/out")"
fi

# running: the installed copy is running. Declining leaves it alone; accepting quits it.
# Detached from this shell, so the process is reaped as soon as it is quit.
("$app/Contents/MacOS/Meridian" > /dev/null 2>&1 & echo $! > "$work/fake.pid")
fake_pid=$(cat "$work/fake.pid")
echo n > "$work/answer"
if run_install MERIDIAN_VERSION=0.1.0; then
    failed running-declined "install.sh succeeded"
elif [ "$(marker)" != "0.2.0 x86_64" ] || ! kill -0 "$fake_pid" 2>/dev/null || [ -e "$work/osascript.log" ]; then
    failed running-declined "the running app was changed or quit: $(cat "$work/out")"
else
    pass running-declined
fi
echo y > "$work/answer"
if run_install MERIDIAN_VERSION=0.1.0 && [ "$(marker)" = "0.1.0 arm64" ] && ! kill -0 "$fake_pid" 2>/dev/null \
        && grep -q "quit" "$work/osascript.log"; then
    pass running-accepted
else
    failed running-accepted "marker '$(marker)': $(cat "$work/out")"
fi
fake_pid=

if [ -e "$work/open.log" ]; then
    failed no-open "install.sh called open despite MERIDIAN_NO_OPEN"
fi

if [ "$failures" -ne 0 ]; then
    echo "$failures install test(s) failed"
    exit 1
fi
echo "All install tests passed"
