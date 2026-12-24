"""The prototype host with a real program: attach, type, swap the binary, kill clients. live.py HOST"""
import os, select, socket, struct, subprocess, sys, time, signal, tempfile
H = sys.argv[1]; d = tempfile.mkdtemp(dir='/tmp', prefix='mhs'); p = d + '/s'
def attach():
    s = socket.socket(socket.AF_UNIX); s.connect(p); s.sendall(bytes([1]) + bytes(9) + bytes([4, 3]) + struct.pack('HHHH', 30, 100, 0, 0)); return s
def push(s, b):
    for i in range(0, len(b), 8): s.sendall(bytes([0, len(b[i:i+8])]) + b[i:i+8].ljust(8, b'\0'))
def read(s, until, t=5):
    out, end = b'', time.time() + t
    while time.time() < end and until not in out:
        if select.select([s], [], [], .05)[0]:
            x = s.recv(65536)
            if not x: break
            out += x
    return out
host = subprocess.Popen([H, 'host', p, '100', '30', '/bin/sh'], env=dict(os.environ, PS1='$ '), stderr=open(d + '/err', 'w'))
while not os.path.exists(p): time.sleep(.01)
a = attach(); push(a, b'echo pid=$$; for i in $(seq 500); do echo row $i; done; echo END$((1+1))\r'); first = read(a, b'END2'); import re; pid = re.findall(rb'pid=(\d+)', first)[0]
a.close(); t = time.time(); b = attach(); got = read(b, b'END2'); print('late client gets row 1 and END:', b'row 1\r' in got and b'END2' in got, f'{(time.time()-t)*1000:.1f} ms', len(got), 'bytes')
# Counts while the binary is replaced: nothing may be lost or repeated.
push(b, b'clear; i=0; while [ $i -lt 40000 ]; do i=$((i+1)); echo n$i; done; echo FIN$((2+2))\r'); time.sleep(.05)
swaps = 0
out = b''
end = time.time() + 40
while b'FIN4' not in out and time.time() < end:
    if select.select([b], [], [], .02)[0]: out += b.recv(65536)
    if swaps < int(sys.argv[2]) and len(out) > (swaps + 1) * 10000: os.kill(host.pid, signal.SIGUSR1); swaps += 1
import re; nums = [int(x) for x in re.findall(rb'n(\d+)\r+\n', out)]
miss = sorted(set(range(1, 40001)) - set(nums)); print('missing', miss[:5], [out[max(0,out.find(b'n%d\r' % (m-1))):][:40] for m in miss[:3]])
print('lines complete and in order over', swaps, 'swaps requested:', nums == list(range(1, 40001)), len(nums))
push(b, b'echo again=$$\r'); r = read(b, b'again=' + pid); same = b'again=' + pid in r; print(pid, r[-80:]); print('same shell after the swaps:', same, 'same connection: yes, host pid unchanged:', host.poll() is None)
c = attach(); print('new client after swaps sees n40000:', b'n40000' in read(c, b'FIN4'))
push(c, b'exit\r'); print('host ends with the program:', host.wait(5), 'socket removed:', not os.path.exists(p))
print(open(d + '/err').read().strip().splitlines()[:3], '…', len(open(d + '/err').read().splitlines()), 'resumes')
