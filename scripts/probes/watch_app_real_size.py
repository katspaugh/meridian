#!/usr/bin/env python3
"""Shows that the app stays responsive with a real amount of data: how long its main thread keeps a click waiting, and
how much CPU it, watch and the core's shadow use, while a terminal's state changes about twice a second and each change
leaves a line in the event log. Then that the app starts a killed shadow again, a minute after the start before, and
ends it when it quits.

Usage: scripts/probes/watch_app_real_size.py BUILD_APP SCRATCH_HOME [--without-shadow | --broken-shadow] [SECONDS]
(about 1.5 minutes). --without-shadow takes `meridian` out of the copied app, and --broken-shadow puts a program in its
place that ends with an error and an output that is no text. The app must then behave as if there were no shadow.
SCRATCH_HOME comes from scratch_home.py and scratch_activity.py. Its rows point at real worktrees and pull requests, so
the copied app's bridge runs only `watch`, `list`, `manager-state`, `settings state` and `bot-profiles`, which read those,
and refuses every other action. PROBE_SETTINGS=FILE.png also draws the settings window.
The app copy has its own bundle ID and HOME, shows no window and asks for no notifications.
"""
from datetime import datetime, timezone
import json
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
if (sys.argv[1:] or ['-'])[0] not in ('watch', 'list', 'manager-state', 'bot-profiles') and sys.argv[1:] != ['settings', 'state']:
    sys.exit('refused by the probe')
os.execv(sys.executable, [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'streams_real.py')] + sys.argv[1:])
"""


def cpu(pid):
    text = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    minutes, seconds = text.rsplit(":", 1)
    return int(minutes.split(":")[-1]) * 60 + float(seconds)


def child_of(app, command):
    done = subprocess.run(["pgrep", "-P", str(app.pid), "-f", command], capture_output=True, text=True)
    return done.stdout.strip()


def log_line(home, number):
    """What the bridge writes for a tool call, with made-up texts."""
    now = time.time()
    rows = lambda n: dict(activity=["s", "Working", "Busy.", None], reason=None, tool=["s", f"Reading {n}.md"] if n else None)
    line = dict(version=2, time=now, seconds=0.0, provider="claude", terminal="probe", session="s",
                event=dict(hook_event_name="PreToolUse", tool_name="Read", tool_input=dict(file_path=f"{number}.md")),
                before=rows(number - 1), after=rows(number))
    (home / "events").mkdir(mode=0o700, exist_ok=True)
    with (home / "events" / f"{datetime.now(timezone.utc).date()}.jsonl").open("a") as file:
        file.write(json.dumps(line) + "\n")


def wait(condition, seconds):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.1)
    return bool(condition())


def follow_shadow(app, copy, env, first, started, count):
    """The shadow read every line, comes back a minute after its start, and ends with the app."""
    def status():
        return subprocess.run([copy / "Contents/Helpers/meridian", "shadow-status"], env=env, capture_output=True, text=True).stdout
    good = wait(lambda: f"Events: {count}, of which {count} compared" in status(), 5)
    print(status().rstrip())
    good = good and "Differences: 0\n" in status() and "Unrecorded changes: 0\n" in status()
    os.kill(int(first), signal.SIGKILL)
    again = wait(lambda: child_of(app, "meridian serve --shadow") not in ("", first), 75)
    print(f"killed; started again {time.monotonic() - started:.0f} s after the first start" if again else "killed; not started again")
    good = good and again and time.monotonic() - started >= 59
    second = child_of(app, "meridian serve --shadow")
    app.send_signal(signal.SIGUSR1)  # The probe library quits the normal way.
    start = time.monotonic()
    ended = wait(lambda: app.poll() is not None and subprocess.run(["ps", "-p", second], capture_output=True).returncode, 10)
    print(f"the app quit and the shadow ended {time.monotonic() - start:.1f} s later" if ended else "the shadow still runs")
    return good and ended


def main(build, home, window=30.0, with_shadow=True, broken=False):
    home = Path(home).resolve()
    if not (home / "activity.sqlite").is_file() or home == (Path.home() / "Library/Application Support/Meridian").resolve():
        sys.exit("Give a scratch home with a copied activity.sqlite.")
    shutil.rmtree(home / "events", ignore_errors=True)  # From an earlier run.
    for name in ("shadow.sqlite", "shadow.sqlite-wal", "shadow.sqlite-shm", "shadow.log"):
        (home / name).unlink(missing_ok=True)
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
        if not with_shadow:
            (copy / "Contents/Helpers/meridian").unlink()
        if broken:
            helper = copy / "Contents/Helpers/meridian"
            helper.write_text(f"#!/bin/sh\necho \"$*\" >> {temp}/starts\nprintf '\\377'\nexit 1\n")
            helper.chmod(0o755)
            subprocess.run(["codesign", "--force", "--sign", "-", helper], check=True, capture_output=True)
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
        picture = os.environ.get("PROBE_SETTINGS")
        if picture:
            env["PROBE_SETTINGS"] = picture
        log = temp / "log"
        app = subprocess.Popen([copy / "Contents/MacOS/Meridian", "-didMigrateBrandPreferences", "YES"], env=env,
                               stderr=log.open("w"), stdout=subprocess.DEVNULL)
        if not wait(lambda: child_of(app, "streams_real.py watch"), 40):
            sys.exit("FAIL no watch process\n" + log.read_text()[-2000:])
        watch, started = child_of(app, "streams_real.py watch"), time.monotonic()
        wait(lambda: child_of(app, "meridian serve --shadow"), 5 if with_shadow else 1)
        shadow = child_of(app, "meridian serve --shadow")
        print(f"the shadow is process {shadow}" if shadow else "no shadow runs")
        if bool(shadow) != with_shadow:
            sys.exit("FAIL")
        time.sleep(8)  # The first snapshot, which has every row.
        first = len(log.read_text().splitlines())
        db = sqlite3.connect(home / "activity.sqlite", timeout=10)
        key, = db.execute("SELECT id FROM activity WHERE state!='Offline' LIMIT 1").fetchone()
        pids = [app.pid, watch] + [shadow] * with_shadow
        before, start, n = [cpu(pid) for pid in pids], time.monotonic(), 0
        while time.monotonic() - start < window:
            with db:
                db.execute("UPDATE activity SET detail=? WHERE id=?", (f"probe {n}", key))
            n += 1
            log_line(home, n)
            time.sleep(0.5)
        used = [100 * (now - then) / (time.monotonic() - start) for now, then in zip([cpu(pid) for pid in pids], before)]
        lines = [float(line.split()[1]) for line in log.read_text().splitlines() if line.startswith("LATENCY")]
        during = [float(line.split()[1]) for line in log.read_text().splitlines()[first:] if line.startswith("LATENCY")]
        print(f"load {os.getloadavg()[0]:.0f}; {n} writes in {window:.0f} s; CPU: app {used[0]:.0f}%, watch {used[1]:.0f}%"
              + (f", shadow {used[2]:.1f}%" if with_shadow else "") + " of a core")
        worst = max(during, default=float("inf"))
        print(f"longest wait for the main thread: {max(lines, default=float('inf')):.2f} s from launch on; during the writes "
              f"{worst:.2f} s, in {len(during)} reports")
        good = worst < 0.5 and len(during) >= window / 3
        print("the app was responsive" if good else "the app was not responsive")
        if picture:
            app.send_signal(signal.SIGUSR2)
            print("the settings are drawn" if wait(lambda: Path(picture).exists(), 15) else "no picture of the settings")
        if broken:
            starts = (temp / "starts").read_text().splitlines()
            print("the app called the broken helper with:", starts)
            good = good and starts.count("serve --shadow") == 1
        if with_shadow:
            good = follow_shadow(app, copy, env, shadow, started, n) and good
        print("PASS" if good else "FAIL")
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
    args = [arg for arg in sys.argv[1:] if arg not in ("--without-shadow", "--broken-shadow")]
    broken = "--broken-shadow" in sys.argv
    if len(args) not in (2, 3):
        sys.exit(__doc__)
    sys.exit(main(*args[:2], *map(float, args[2:]), broken=broken,
                  with_shadow=not broken and "--without-shadow" not in sys.argv))
