"""Replays recorded program output through a real meridian-host for a long time while views come and go, as the app
does when it is quit and opened again. At the end a new view must show what the program printed.

Usage: python3 replay.py HOST COMPARE RECORDING [MEGABYTES] [VIEWS]
  HOST       a meridian-host binary
  COMPARE    core's `compare` example (cargo build --release --example compare)
  RECORDING  output of a real agent, made with record.py. It can hold private text: never commit one.
  MEGABYTES  how much output to replay, 30 by default (about an hour of a busy agent)
  VIEWS      how many times a view attaches and leaves meanwhile, 20 by default

The program prints throughout, paced to last as long as the views do. For each view it prints the time from the attach
to the first byte of the screen and how much arrived before the stream paused for 50 ms, at most in a second (the screen and whatever the
program printed meanwhile), and the host's memory. The last view comes after the program finished: its screen alone.
Takes about a minute.
"""
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

COLS, ROWS = 120, 40


def attach(path):
    s = socket.socket(socket.AF_UNIX)
    s.connect(path)
    s.sendall(bytes([1]) + bytes(9) + bytes([3, 0]) + struct.pack("HHHH", ROWS, COLS, 0, 0))
    return s


def read_screen(s, quiet=0.15, limit=10):
    """Read the redraw: everything until the stream is quiet. Returns (bytes, first byte, last byte) in seconds."""
    start, got, first, last = time.monotonic(), bytearray(), None, None
    while time.monotonic() - start < limit:
        wait = quiet if first is not None else limit
        if not select.select([s], [], [], wait)[0]:
            break
        chunk = s.recv(1 << 20)
        if not chunk:
            break
        now = time.monotonic() - start
        first = now if first is None else first
        last = now
        got += chunk
    return bytes(got), first, last


def rss_mb(pid):
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return int(out or 0) / 1024


def main(host, compare, recording, megabytes=30, views=20):
    megabytes, views = float(megabytes), int(views)
    work = tempfile.mkdtemp(prefix="mhost-replay-", dir="/tmp")
    path, out = os.path.join(work, "s"), os.path.join(work, "program-output")
    data = open(recording, "rb").read()
    loops = max(1, int(megabytes * 1e6 / max(len(data), 1)))
    pause = views * 1.6 / max(1, loops * len(data) // 4096)  # Seconds between pieces, to print while the views come and go.
    # The program writes the recording LOOPS times, a little at a time, and keeps a copy of what it wrote.
    program = f"""
import os, sys, time
while not os.path.exists({work + '/go'!r}): time.sleep(0.02)
data, copy = open({recording!r}, 'rb').read(), open({out!r}, 'wb')
for n in range({loops}):
    for i in range(0, len(data), 4096):
        piece = data[i:i + 4096]
        os.write(1, piece); copy.write(piece)
        time.sleep({pause})
mark = b'\\r\\n\\x1b[0mreplay finished\\r\\n'
os.write(1, mark); copy.write(mark); copy.close()
open({work + '/done'!r}, 'w').close()
time.sleep(3600)
"""
    script = os.path.join(work, "program.py")
    open(script, "w").write(program)
    subprocess.run([host, "-n", path, "-r", "winch", sys.executable, script], check=True,
                   env=dict(os.environ, TERM="xterm-256color"))
    pid = int(subprocess.run(["/usr/sbin/lsof", "-t", "-a", "-U", "-c", "meridian-host", path],
                             capture_output=True, text=True).stdout.split()[0])
    first = attach(path)
    read_screen(first, quiet=0.3)
    open(os.path.join(work, "go"), "w").close()
    first.close()  # The app quits.
    started, rows, most = time.monotonic(), [], 0.0
    try:
        for n in range(views):
            time.sleep(1.5)
            most = max(most, rss_mb(pid))
            v = attach(path)  # The app opens again.
            got, t_first, t_last = read_screen(v, quiet=0.05, limit=1.0)
            v.close()
            most = max(most, rss_mb(pid))
            rows.append((t_first, t_last, len(got)))
            print(f"view {n + 1:2}: first byte after {t_first * 1000:6.1f} ms, {len(got) / 1e6:.2f} MB until a pause "
                  f"{t_last * 1000:6.1f} ms after the attach; host {rss_mb(pid):.1f} MB, program printed "
                  f"{os.path.getsize(out) / 1e6:.1f} MB so far", flush=True)
        while not os.path.exists(os.path.join(work, "done")):
            most = max(most, rss_mb(pid))
            time.sleep(0.2)
        replayed = os.path.getsize(out)
        took = time.monotonic() - started
        idle = rss_mb(pid)
        v = attach(path)
        got, t_first, t_last = read_screen(v, quiet=0.3)
        v.close()
        open(os.path.join(work, "view"), "wb").write(got)
        print(f"replayed {replayed / 1e6:.1f} MB in {took:.0f} s with {views} views coming and going; "
              f"host memory at most {most:.1f} MB, {idle:.1f} MB at the end")
        print(f"final view, after the program finished: first byte after {t_first * 1000:.1f} ms, "
              f"the screen complete after {t_last * 1000:.1f} ms, {len(got) / 1e6:.2f} MB")
        firsts = sorted(r[0] for r in rows)
        print(f"first byte over {views} views: median {firsts[len(firsts) // 2] * 1000:.1f} ms, worst {firsts[-1] * 1000:.1f} ms")
        result = subprocess.run([compare, str(COLS), str(ROWS), out, os.path.join(work, "view")], capture_output=True, text=True)
        print(result.stdout.strip())
        ok = result.returncode == 0 and firsts[-1] < 0.1
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        os.kill(pid, signal.SIGTERM)
        time.sleep(0.5)
        subprocess.run(["rm", "-rf", work])


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
