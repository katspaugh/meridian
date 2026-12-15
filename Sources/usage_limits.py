"""Read provider-reported account windows. Timestamps are Unix seconds."""
from datetime import datetime
import contextlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time


def read(path):
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}


def window(label, percent, reset):
    if type(percent) not in (int, float) or not math.isfinite(percent) or percent < 0:
        return None
    if isinstance(reset, str):
        try:
            reset = datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
        except ValueError:
            reset = None
    if isinstance(reset, (int, float)) and reset <= time.time():
        return None
    return dict(label=label, percent=percent, reset=reset)


def claude_windows(values):
    windows = []
    for kind, label in (("five_hour", "5h"), ("seven_day", "7d")):
        value = values.get(kind)
        if isinstance(value, dict):
            item = window(label, value.get("utilization"), value.get("resets_at"))
            if item:
                windows.append(item)
    return windows


def claude_live():
    request = {"type": "control_request", "request_id": "meridian-usage",
               "request": {"subtype": "get_usage", "skip_behaviors": True}}
    proc = subprocess.run(
        ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json",
         "--verbose", "--no-session-persistence", "--setting-sources", "user",
         "--settings", '{"disableAllHooks":true}', "--strict-mcp-config"],
        input=json.dumps(request) + "\n", cwd="/", stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, timeout=12, check=True)
    for line in proc.stdout.splitlines():
        message = json.loads(line)
        reply = message.get("response")
        if message.get("type") != "control_response" or not isinstance(reply, dict):
            continue
        if reply.get("request_id") != request["request_id"] or reply.get("subtype") != "success":
            continue
        data = reply.get("response") or {}
        windows = claude_windows(data.get("rate_limits") or {})
        if windows:
            return dict(windows=windows, measured=time.time())
        if data.get("rate_limits_available") is False:
            return dict(windows=[], status="Unavailable",
                        hint="Claude Code did not report subscription limits. Check your Claude Code sign-in and plan.")
    return None


def claude_signed_out():
    proc = subprocess.run(["claude", "auth", "status"], cwd="/", stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, timeout=5)
    return json.loads(proc.stdout).get("loggedIn") is False


def claude_cached(root):
    snapshots = []
    config_dir = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home()/".claude")
    config = read(config_dir/".claude.json") or read(Path.home()/".claude.json")
    cached = config.get("cachedUsageUtilization") or {}
    if cached.get("accountUuid") == (config.get("oauthAccount") or {}).get("accountUuid"):
        values = cached.get("utilization") or {}
        snapshots.append((cached.get("fetchedAtMs", 0)/1000, claude_windows(values)))
    for path in (root/"views").glob("*/usage.json"):
        payload = read(path)
        if not isinstance(payload, list):
            continue
        labels = {"five_hour":"5h", "seven_day":"7d"}
        windows = [window(labels[v["kind"]], v.get("percentUsed"), v.get("resetsAt"))
                   for v in payload if isinstance(v, dict) and v.get("kind") in labels]
        with contextlib.suppress(OSError):
            snapshots.append((path.stat().st_mtime,windows))
    for stamp, windows in sorted(snapshots, key=lambda s:s[0], reverse=True):
        windows = [w for w in windows if w]
        if windows and time.time()-stamp < 3600:
            return dict(windows=sorted(windows,key=lambda w:w["label"]), measured=stamp)
    return None


def claude(root):
    # Query on every refresh so a recent cache cannot hide new consumption.
    live = None
    try:
        live = claude_live()
        if live and live["windows"]:
            return live
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    cached = claude_cached(root)
    if cached:
        return cached
    try:
        if claude_signed_out():
            return dict(windows=[], status="Sign in",
                        hint="Sign in with `claude auth login` in your terminal, then refresh usage.")
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return live or dict(windows=[], status="Unavailable",
                        hint="Couldn’t load Claude usage. Check the CLI sign-in and connection, then refresh.")


def codex():
    # Ask the CLI through its supported stdio interface, including when no
    # workstream is open. The CLI handles account authentication itself.
    with subprocess.Popen(["codex","app-server","--stdio"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True) as proc:
        def timeout(*_):
            raise TimeoutError()
        old = signal.signal(signal.SIGALRM, timeout)
        signal.alarm(10)
        try:
            def request(number, method, params):
                proc.stdin.write(json.dumps(dict(id=number,method=method,params=params))+"\n")
                proc.stdin.flush()
                for line in proc.stdout:
                    reply = json.loads(line)
                    if reply.get("id") == number:
                        if "error" in reply:
                            raise ValueError("No account limits available")
                        return reply["result"]
                raise EOFError()
            request(1,"initialize",{"clientInfo":{"name":"meridian_usage","version":"1"}})
            proc.stdin.write('{"method":"initialized"}\n')
            result = request(2,"account/rateLimits/read",{})
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
            proc.kill()
    limits = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits") or {}
    windows = []
    for key in ("primary","secondary"):
        value = limits.get(key) or {}
        minutes = value.get("windowDurationMins")
        label = {300:"5h",10080:"7d"}.get(minutes, f"{minutes}m" if minutes else key.capitalize())
        item = window(label, value.get("usedPercent"), value.get("resetsAt"))
        if item:
            windows.append(item)
    return dict(windows=windows, measured=time.time(), hint="This Codex account did not report usage limits.")


UNAVAILABLE = "Couldn’t load Antigravity usage. Check `agy login` and the connection, then refresh."
# How long after it starts the footer's refresh waits for `agy usage` (about 2.5 s); past that, it shows the last
# reading, and the run left going leaves its answer for the next refresh. Claude and Codex are never held longer.
AGY_WAIT = 4.0
# A run still going after this long is taken as hung and stopped.
AGY_LIMIT = 60.0


def antigravity_windows(text):
    """The footer's reading from `agy usage --json` output. The first group holds agy's own Gemini models and is
    always shown; another group is shown once it has been used. Raises ValueError for any other output."""
    try:
        groups = json.loads(text)["command"]["data"]["groups"]
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError("agy usage did not report its groups") from error
    windows = []
    for number, group in enumerate(groups if isinstance(groups, list) else []):
        found = []
        buckets = group.get("buckets") if isinstance(group, dict) else None
        for bucket in buckets if isinstance(buckets, list) else []:
            left = bucket.get("remaining_fraction") if isinstance(bucket, dict) else None
            if type(left) not in (int, float):
                continue
            name = bucket.get("window") if isinstance(bucket.get("window"), str) else ""
            span = {"5h": "5h", "weekly": "7d"}.get(name, name or "Limit")
            title = group.get("name") if isinstance(group.get("name"), str) else ""
            label = span if number == 0 else f"{title or 'Other models'} {span}"
            reset = bucket.get("reset_time") if isinstance(bucket.get("reset_time"), str) else None
            item = window(label, round(max(0.0, 1 - left) * 100, 1), reset or None)
            if item:
                found.append(item)
        if number == 0 or any(item["percent"] > 0 for item in found):
            # The shorter window first, as for Claude and Codex.
            windows += sorted(found, key=lambda item: item["label"].endswith("7d"))
    return dict(windows=windows, measured=time.time(), hint="This Antigravity account did not report usage limits.")


# Runs `agy usage --json` into a file and kills it past the limit (subprocess.run kills its child, then reaps it).
WATCHER = """
import subprocess, sys
with open(sys.argv[2], "w") as output:
    try:
        subprocess.run(["agy", "usage", "--json"], stdout=output, stderr=subprocess.DEVNULL,
                       stdin=subprocess.DEVNULL, timeout=float(sys.argv[1]))
    except subprocess.TimeoutExpired:
        pass
"""
# How long after its limit a run's marker is still trusted, for the watcher to end it and exit.
AGY_GRACE = 5.0


class AgyUsage:
    """One `agy usage --json` run for the footer, started before the Claude and Codex readings and read after
    them. Its output goes to a file in Meridian's folder, so a run that outlives one refresh serves the next."""

    def __init__(self, root):
        root = Path(root)
        self.output, self.marker, self.cache = root / "agy-usage.out", root / "agy-usage.pid", root / "agy-usage.json"
        self.process, self.started = None, time.time()

    def running(self):
        """The process ID of a run an earlier refresh left going, if it is still alive."""
        try:
            pid, started = self.marker.read_text().split()
            pid, started = int(pid), float(started)
        except (OSError, ValueError):
            return None
        try:
            # A run this same process started and nobody waited for lingers as a zombie: it has finished.
            if os.waitpid(pid, os.WNOHANG)[0]:
                return None
        except ChildProcessError:
            pass
        try:
            os.kill(pid, 0)
        except OSError:
            return None  # Finished: start() collects its answer, however old.
        if time.time() - started > AGY_LIMIT + AGY_GRACE:
            # Its watcher has ended agy and exited by now, so whatever holds that process ID is another program:
            # it is never signaled, and the run's output is collected as a finished one's.
            return None
        return pid

    def start(self):
        if self.running() is not None:
            return  # An earlier refresh's run is still going; its answer serves a later refresh.
        if self.marker.exists():
            self.collect()  # One finished after its refresh had moved on.
        # The watcher is agy's parent, so it alone ends an overrun: a child's process ID cannot be reused before
        # its parent collects it, and nothing else ever signals a process ID read back from the marker.
        self.process = subprocess.Popen([sys.executable, "-c", WATCHER, str(AGY_LIMIT), str(self.output)],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, start_new_session=True)
        self.marker.write_text(f"{self.process.pid} {self.started}")

    def collect(self):
        """The finished run's reading, kept as the last one; Unavailable when agy answered anything else."""
        try:
            reading = antigravity_windows(self.output.read_text())
        except (OSError, ValueError):
            reading = dict(windows=[], status="Unavailable", hint=UNAVAILABLE)
        else:
            self.cache.write_text(json.dumps(reading))
        finally:
            self.marker.unlink(missing_ok=True)
            self.output.unlink(missing_ok=True)
        return reading

    def result(self):
        if self.process is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(timeout=max(0.0, self.started + AGY_WAIT - time.time()))
            if self.process.poll() is not None:
                return self.collect()
        cached = read(self.cache)
        if isinstance(cached, dict) and isinstance(cached.get("windows"), list):
            return cached
        return dict(windows=[], status="Loading", hint="Antigravity usage is still loading. It shows on the next refresh.")


def report(root):
    # agy runs alongside the Claude and Codex readings; see AGY_WAIT.
    job = AgyUsage(root) if shutil.which("agy") else None
    try:
        if job:
            job.start()
    except OSError:
        job = None
    try:
        data = codex()
    except (OSError, ValueError, EOFError):
        data = dict(windows=[], hint="Codex usage unavailable. Check the CLI sign-in and connection, then refresh.")
    found = {"claude":claude(root),"codex":data}
    if job:
        try:
            found["agy"] = job.result()
        except Exception:
            # Any failure in Antigravity's reading leaves the other meters as they are.
            found["agy"] = dict(windows=[], status="Unavailable", hint=UNAVAILABLE)
    return found
