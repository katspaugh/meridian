"""Records what a program writes to a terminal of COLS x ROWS (120x40 by default) while keys are typed.
record.py OUT SECONDS KEYS COMMAND..."""
import codecs, fcntl, os, pty, select, signal, struct, sys, termios, time
out, seconds, keys, command = sys.argv[1], float(sys.argv[2]), codecs.decode(sys.argv[3], 'unicode_escape').encode('latin1').split(b'|'), sys.argv[4:]
env = {k: v for k, v in os.environ.items() if not k.startswith(('MERIDIAN', 'CLAUDE', 'BEADS'))}
env.update(TERM='xterm-256color', COLORTERM='truecolor')
pid, fd = pty.fork()
if pid == 0:
    os.chdir(os.path.dirname(os.path.abspath(out)) + '/work'); os.execvpe(command[0], command, env)
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', int(os.getenv('ROWS', 40)), int(os.getenv('COLS', 120)), 0, 0))
start, sent = time.time(), 0
with open(out, 'wb') as f:
    while time.time() - start < seconds:
        if select.select([fd], [], [], 0.05)[0]:
            try: data = os.read(fd, 65536)
            except OSError: break
            if not data: break
            f.write(data); f.flush()
            for q, a in ((b'\x1b[c', b'\x1b[?62;22c'), (b'\x1b[6n', b'\x1b[1;1R'), (b'\x1b[?u', b'\x1b[?0u')):
                if q in data: os.write(fd, a)
        if sent < len(keys) and time.time() - start > (sent + 1) * seconds / (len(keys) + 1):
            os.write(fd, keys[sent]); sent += 1
os.kill(pid, signal.SIGKILL)
print(os.path.basename(out), os.path.getsize(out), 'bytes')
