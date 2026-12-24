"""Exercise real PTYs under each session host without launching agents or using the user's workstreams."""
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest

HOSTS = ('meridian-host', 'dtach')


def runs_on(*hosts):
    """Real PTY tests run only when asked for, and only with the hosts they need on PATH."""
    asked = os.environ.get('MERIDIAN_PTY_TESTS') == '1'
    return unittest.skipUnless(asked and all(shutil.which(host) for host in hosts),
                               'Set MERIDIAN_PTY_TESTS=1 and put ' + ' and '.join(hosts) +
                               ' on PATH to run real PTY lifecycle tests')


class HostLifecycle:
    """The lifecycle every session host must keep. A mixin, so it is never collected without a host."""
    host = None

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mx-exit-', dir='/tmp')
        self.root = Path(self.temp.name)
        self.sockets = self.root / 'sockets'
        self.sockets.mkdir(mode=0o700)
        self.connections = []
        self.env = dict(os.environ, MERIDIAN_HOME=str(self.root), HOME=str(self.root), SHELL='/bin/sh')
        if self.host == 'dtach':
            (self.root / 'use-dtach').touch()
        self.helper = self.root / 'session.py'
        source = str(Path(__file__).resolve().parents[1] / 'Sources')
        self.helper.write_text(
            'import sys\n'
            f'sys.path.insert(0, {source!r})\n'
            'import streams\n'
            f'streams.TERMINALS = streams.Path({str(self.sockets)!r})\n'
            'action, key = sys.argv[1:3]\n'
            'path = streams.TERMINALS / key\n'
            "issue = dict(id=key, title='Test', status='open', metadata=dict(folder=str(streams.ROOT), provider='codex'))\n"
            "streams.bd = lambda *args: streams.json.dumps([issue])\n"
            "if action == 'start':\n"
            '    # The host the bridge picks for a new terminal.\n'
            "    streams.run([streams.session_host(), '-n', str(path), '-r', 'winch', sys.executable, __file__, 'run', key],\n"
            '                cwd=streams.ROOT, stdin=streams.subprocess.DEVNULL)\n'
            "elif action == 'close':\n"
            '    streams.close_terminal(key)\n'
            "elif action == 'live':\n"
            '    print(sorted(streams.terminals()))\n'
            "elif action == 'hello':\n"
            '    print(streams.answers_hello(path))\n'
            "elif action == 'type':\n"
            "    command = [streams.agent_navigation.client_host(), '-p', str(path)]\n"
            '    streams.subprocess.run(command, input=sys.stdin.buffer.read(), check=True, timeout=10)\n'
            'else:\n'
            '    with streams.database() as db:\n'
            '        streams.register_original(db, issue)\n'
            "        db.execute(\"INSERT OR REPLACE INTO activity VALUES (?,NULL,'Working','Test',NULL)\", (key,))\n"
            "    streams.run_terminal(key, ['/bin/cat'])\n"
        )

    def tearDown(self):
        for connection in self.connections:
            connection.close()
        for path in self.sockets.iterdir():
            result = subprocess.run(['/usr/sbin/lsof', '-t', '-a', '-U', *(f for h in HOSTS for f in ('-c', h)), str(path)],
                                    capture_output=True, text=True)
            for value in result.stdout.split():
                if value.isdigit():
                    try:
                        os.kill(int(value), signal.SIGTERM)
                    except ProcessLookupError:
                        pass
        # A program that loses its host still reports its exit into this folder for a moment.
        deadline = time.monotonic() + 10
        while True:
            try:
                self.temp.cleanup()
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(.1)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.025)
        self.fail('Timed out waiting for terminal transition')

    def provider(self, key):
        try:
            with sqlite3.connect(self.root / 'activity.sqlite') as db:
                row = db.execute('SELECT provider FROM workstream_terminals WHERE id=?', (key,)).fetchone()
                return row[0] if row else None
        except sqlite3.OperationalError:
            return None

    def closed(self, key):
        with sqlite3.connect(self.root / 'activity.sqlite') as db:
            return db.execute('SELECT 1 FROM closed_terminals WHERE id=?', (key,)).fetchone() is not None

    def helper_run(self, *args, data=None):
        return subprocess.run([sys.executable, str(self.helper), *args], cwd=self.root, env=self.env, input=data,
                              stdin=None if data is not None else subprocess.DEVNULL, capture_output=True,
                              check=True, timeout=30).stdout

    def start(self, key):
        path = self.sockets / key
        self.helper_run('start', key)
        self.wait_for(lambda: self.provider(key) == 'codex' and path.exists())
        return self.attach(key)

    def attach(self, key):
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(2)
        connection.connect(str(self.sockets / key))
        connection.sendall(bytes([1]) + bytes(9))
        # A view sends its size after attaching, as the app does; meridian-host waits for it.
        connection.sendall(bytes([3, 0]) + struct.pack('HHHH', 24, 80, 0, 0))
        self.connections.append(connection)
        return connection

    def send(self, connection, data):
        for offset in range(0, len(data), 8):
            part = data[offset:offset + 8]
            connection.sendall(bytes([0, len(part)]) + part.ljust(8, b'\0'))

    def read_until(self, connection, text):
        output = b''
        while text not in output:
            data = connection.recv(4096)
            if not data:
                self.fail(f'The host closed the view before {text!r} arrived: {output[-200:]!r}')
            output += data
        return output

    def listener(self, key):
        """The name of the program that listens on a terminal's socket."""
        result = subprocess.run(['/usr/sbin/lsof', '-t', '-a', '-U', *(f for h in HOSTS for f in ('-c', h)),
                                 str(self.sockets / key)], capture_output=True, text=True)
        pids = [value for value in result.stdout.split() if value.isdigit()]
        self.assertEqual(len(pids), 1, result.stdout)
        shown = subprocess.run(['/bin/ps', '-o', 'comm=', '-p', pids[0]], capture_output=True, text=True)
        return Path(shown.stdout.strip()).name

    def test_a_new_terminal_runs_under_its_host(self):
        self.start('test-host')
        self.assertEqual(self.listener('test-host'), self.host)
        self.assertEqual(self.helper_run('hello', 'test-host').strip(), str(self.host == 'meridian-host').encode())

    def test_agent_eof_keeps_socket_and_shell_eof_closes_it(self):
        key = 'test-eof'
        connection = self.start(key)
        self.send(connection, b'\x04')
        self.wait_for(lambda: self.provider(key) == 'shell')
        self.assertTrue((self.sockets / key).exists())
        self.assertFalse(self.closed(key))
        self.send(connection, b'echo shell-is-alive\n')
        self.read_until(connection, b'shell-is-alive\r\n')
        self.send(connection, b'\x04')
        self.wait_for(lambda: self.closed(key) and not (self.sockets / key).exists())

    def test_typing_reaches_the_terminal(self):
        connection = self.start('test-type')
        self.helper_run('type', 'test-type', data=b'typed-into-it\n')
        self.read_until(connection, b'typed-into-it\r\n')

    def test_close_terminates_only_the_selected_terminal(self):
        self.start('selected')
        other = self.start('other')
        self.helper_run('close', 'selected')
        self.wait_for(lambda: self.closed('selected') and not (self.sockets / 'selected').exists())
        self.assertTrue((self.sockets / 'other').exists())
        self.assertFalse(self.closed('other'))
        self.send(other, b'\x04')
        self.wait_for(lambda: self.provider('other') == 'shell')
        self.send(other, b'\x04')
        self.wait_for(lambda: self.closed('other'))

    def test_detaching_app_client_preserves_running_session(self):
        key = 'test-detach'
        connection = self.start(key)
        connection.close()
        replacement = self.attach(key)
        self.assertFalse(self.closed(key))
        self.assertEqual(self.provider(key), 'codex')
        self.send(replacement, b'\x04')
        self.wait_for(lambda: self.provider(key) == 'shell')
        self.send(replacement, b'\x04')
        self.wait_for(lambda: self.closed(key))

    def test_a_killed_host_leaves_a_dead_socket_that_is_removed(self):
        self.start('killed')
        result = subprocess.run(['/usr/sbin/lsof', '-t', '-a', '-U', *(f for h in HOSTS for f in ('-c', h)),
                                 str(self.sockets / 'killed')], capture_output=True, text=True)
        host = int(result.stdout.split()[0])
        program = [int(p) for p in subprocess.run(['/usr/bin/pgrep', '-P', str(host)], capture_output=True,
                                                  text=True).stdout.split()]
        os.kill(host, signal.SIGKILL)
        self.wait_for(lambda: not self.listening('killed'))
        # The old program's supervisor marks its terminal closed as it ends. A new start of the same terminal clears
        # that mark first, as refresh_terminal does; a session started without it ends at once.
        self.wait_for(lambda: not any(self.alive(pid) for pid in program))
        with sqlite3.connect(self.root / 'activity.sqlite') as db:
            db.execute('DELETE FROM closed_terminals WHERE id=?', ('killed',))
        self.assertTrue((self.sockets / 'killed').is_socket(), 'SIGKILL leaves the socket behind')
        self.assertEqual(self.helper_run('live', 'killed'), b'[]\n')
        self.assertFalse((self.sockets / 'killed').exists())
        # A new host starts at the same path.
        connection = self.start('killed')
        self.helper_run('type', 'killed', data=b'again\n')
        self.read_until(connection, b'again\r\n')

    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def listening(self, key):
        with socket.socket(socket.AF_UNIX) as probe:
            return probe.connect_ex(str(self.sockets / key)) == 0


@runs_on('dtach')
class DtachLifecycleTests(HostLifecycle, unittest.TestCase):
    host = 'dtach'


@runs_on('meridian-host')
class MeridianHostLifecycleTests(HostLifecycle, unittest.TestCase):
    host = 'meridian-host'

    @runs_on('meridian-host', 'dtach')
    def test_use_dtach_switches_only_new_terminals(self):
        before = self.start('before')
        (self.root / 'use-dtach').touch()
        after = self.start('after')
        self.assertEqual((self.listener('before'), self.listener('after')), ('meridian-host', 'dtach'))
        # A terminal already running keeps its host and is still typed into and closed.
        for key, connection in (('before', before), ('after', after)):
            self.helper_run('type', key, data=b'still-here\n')
            self.read_until(connection, b'still-here\r\n')
            self.helper_run('close', key)
            self.wait_for(lambda: self.closed(key) and not (self.sockets / key).exists())


if __name__ == '__main__':
    unittest.main()
