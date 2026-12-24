#!/usr/bin/env python3
"""Shows that the app stays responsive with a real amount of data: how long its main thread keeps a click waiting, and
how much CPU it and watch use, while a terminal's state changes about twice a second.

Usage: scripts/probes/watch_app_real_size.py BUILD_APP SCRATCH_HOME [SECONDS]     (about a minute)
SCRATCH_HOME comes from scratch_home.py and scratch_activity.py. Its rows point at real worktrees and pull requests, so
the copied app's bridge runs only `watch`, `list` and `manager-state`, which read those, and refuses every other action.
The app copy has its own bundle ID and HOME, shows no window and asks for no notifications.
"""
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
WRAPPER = """import os, sys
if (sys.argv[1:] or ['-'])[0] not in ('watch', 'list', 'manager-state'):
    sys.exit('refused by the probe')
os.execv(sys.executable, [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'streams_real.py')] + sys.argv[1:])
"""


def cpu(pid):
    text = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    minutes, seconds = text.rsplit(":", 1)
    return int(minutes.split(":")[-1]) * 60 + float(seconds)


def main(build, home, window=30.0):
    home = Path(home).resolve()
    if not (home / "activity.sqlite").is_file() or home == (Path.home() / "Library/Application Support/Meridian").resolve():
        sys.exit("Give a scratch home with a copied activity.sqlite.")
    temp = Path(tempfile.mkdtemp(prefix="mwr.", dir="/tmp")).resolve()
    bundle, app = f"local.meridian.watch-probe-{os.getpid()}", None
    try:
        copy, user = temp / "Meridian.app", temp / "user"
        subprocess.run(["cp", "-R", build, copy], check=True)
        user.mkdir()
        (temp / "bin").mkdir()
        claude = temp / "bin/claude"
        claude.write_text("#!/bin/sh\n[ \"$*\" = 'auth status' ] && echo '{\"loggedIn\": true}' && exit\nexit 1\n")
        claude.chmod(0o755)
        resources = copy / "Contents/Resources"
        (resources / "streams.py").rename(resources / "streams_real.py")
        (resources / "streams.py").write_text(WRAPPER)
        subprocess.run(["/usr/libexec/PlistBuddy", "-c", f"Set CFBundleIdentifier {bundle}", copy / "Contents/Info.plist"], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", copy], check=True, capture_output=True)
        subprocess.run(["clang", "-fobjc-arc", "-dynamiclib", "-framework", "Cocoa", "-framework", "UserNotifications",
                        HERE / "WatchAppProbe.m", "-o", temp / "probe.dylib"], check=True)
        env = dict(HOME=str(user), MERIDIAN_HOME=str(home), SHELL="/bin/sh", TMPDIR=os.environ.get("TMPDIR", "/tmp"),
                   USER=os.environ["USER"], PATH=f"{temp}/bin:/usr/bin:/bin", PROBE_LATENCY="1",
                   DYLD_INSERT_LIBRARIES=str(temp / "probe.dylib"))
        log = temp / "log"
        app = subprocess.Popen([copy / "Contents/MacOS/Meridian", "-didMigrateBrandPreferences", "YES"], env=env,
                               stderr=log.open("w"), stdout=subprocess.DEVNULL)
        watch, deadline = "", time.monotonic() + 40
        while not watch and time.monotonic() < deadline:
            time.sleep(0.2)
            watch = subprocess.run(["pgrep", "-P", str(app.pid), "-f", "streams_real.py watch"], capture_output=True, text=True).stdout.strip()
        if not watch:
            sys.exit("FAIL no watch process\n" + log.read_text()[-2000:])
        time.sleep(8)  # The first snapshot, which has every row.
        first = len(log.read_text().splitlines())
        db = sqlite3.connect(home / "activity.sqlite", timeout=10)
        key, = db.execute("SELECT id FROM activity WHERE state!='Offline' LIMIT 1").fetchone()
        before, start, n = (cpu(app.pid), cpu(watch)), time.monotonic(), 0
        while time.monotonic() - start < window:
            with db:
                db.execute("UPDATE activity SET detail=? WHERE id=?", (f"probe {n}", key))
            n += 1
            time.sleep(0.5)
        used = [100 * (now - then) / (time.monotonic() - start) for now, then in zip((cpu(app.pid), cpu(watch)), before)]
        lines = [float(line.split()[1]) for line in log.read_text().splitlines() if line.startswith("LATENCY")]
        during = [float(line.split()[1]) for line in log.read_text().splitlines()[first:] if line.startswith("LATENCY")]
        print(f"load {os.getloadavg()[0]:.0f}; {n} writes in {window:.0f} s; CPU: app {used[0]:.0f}%, watch {used[1]:.0f}% of a core")
        worst = max(during, default=float("inf"))
        print(f"longest wait for the main thread: {max(lines, default=float('inf')):.2f} s from launch on; during the writes "
              f"{worst:.2f} s, in {len(during)} reports")
        good = worst < 0.5 and len(during) >= window / 3
        print("PASS" if good else "FAIL: the app was not responsive")
        return 0 if good else 1
    finally:
        if app:
            children = subprocess.run(["pgrep", "-P", str(app.pid)], capture_output=True, text=True).stdout.split()
            app.kill()
            app.wait()
            for child in children:
                try:
                    os.kill(int(child), signal.SIGKILL)
                except ProcessLookupError:
                    pass
        shutil.rmtree(temp, ignore_errors=True)
        subprocess.run(["defaults", "delete", bundle], capture_output=True)


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2], *map(float, sys.argv[3:])))
