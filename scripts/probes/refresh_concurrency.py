#!/usr/bin/env python3
"""Two list loops, a manager-state loop, a bd writer and another user of bridge.lock at once for 40 s: every write must
show in the next list, and the lock must be free at once. A killed terminal's socket and row give the refreshes cleanup.

Usage: refresh_concurrency.py HOME    HOME is made by scratch_home.py; never pass the live data folder, this writes to it.
"""
import json,os,pathlib,socket,sqlite3,subprocess,sys,threading,time
if len(sys.argv)!=2: sys.exit(__doc__)
home=str(pathlib.Path(sys.argv[1]).resolve()); src=str(pathlib.Path(__file__).resolve().parents[2]/'Sources')
if home==str(pathlib.Path.home()/'Library/Application Support/Meridian'): sys.exit('Pass a scratch home made by scratch_home.py.')
B='/Applications/Meridian.app/Contents/Helpers/bd'
env=dict(os.environ,MERIDIAN_HOME=home,PATH='/Applications/Meridian.app/Contents/Helpers:'+os.environ['PATH'])
bd=lambda *a: subprocess.run([B,*a],env=dict(env,HOME=home,BEADS_DIR=home+'/.beads'),cwd=home,capture_output=True,text=True)
run=lambda a: subprocess.run(['/usr/bin/python3',src+'/streams.py',a],env=env,capture_output=True,text=True)
# A process of its own, as every bridge command is: it takes the lock, keeps it 10 ms and comes back 10 ms later.
TAKER="""import fcntl,json,sys,time
waits=[]; end=time.time()+40
while time.time()<end:
    with open(sys.argv[1],'a') as f:
        t=time.monotonic(); fcntl.flock(f,fcntl.LOCK_EX); waits.append(time.monotonic()-t); time.sleep(.01)
    time.sleep(.01)
waits.sort(); print(json.dumps([len(waits),waits[len(waits)//2],waits[-1]]))"""
sys.path.insert(0,src); import meridian_paths
sockets=meridian_paths.terminal_paths(pathlib.Path(home),pathlib.Path(home))[1]
end=time.time()+40; errors=[]; n={}; cleaned=[0,0]
def vanish():
    """Give the refreshes work under the lock: a dead socket and a Working row without a terminal, again and again."""
    dead=sockets/'term-probe'
    while time.time()<end:
        if not dead.exists():
            with socket.socket(socket.AF_UNIX) as s: s.bind(str(dead))
            cleaned[0]+=1
        db=sqlite3.connect(home+'/activity.sqlite',timeout=30)
        with db: cleaned[1]+=db.execute("INSERT INTO activity VALUES ('term-probe',NULL,'Working','',NULL) ON CONFLICT(id) DO UPDATE SET state='Working' WHERE state!='Working'").rowcount
        db.close(); time.sleep(.2)
    dead.unlink(missing_ok=True)
def loop(a):
    while time.time()<end:
        r=run(a); n[a]=n.get(a,0)+1
        if r.returncode: errors.append((a,r.stderr[-300:]))
run('list')  # Creates the database and the socket folder.
taker=subprocess.Popen([sys.executable,'-c',TAKER,home+'/bridge.lock'],stdout=subprocess.PIPE,text=True)
ts=[threading.Thread(target=vanish)]+[threading.Thread(target=loop,args=(a,)) for a in ('list','list','manager-state')]
[t.start() for t in ts]
key=json.loads(run('list').stdout)[0]['id']; missed=0; writes=0
while time.time()<end:
    title=f'w{writes}'; r=bd('update',key,'--title',title)
    if r.returncode: errors.append(('bd',r.stderr[-300:])); continue
    writes+=1
    seen=next(x['title'] for x in json.loads(run('list').stdout) if x['id']==key)
    missed+= seen!=title
[t.join() for t in ts]
print('load average',*(round(l,1) for l in os.getloadavg()))
count,median,longest=json.loads(taker.communicate()[0])
print(f'bridge.lock taken {count} times by another process: median wait {median*1000:.1f} ms, longest {longest*1000:.0f} ms')
print('dead sockets made',cleaned[0],'vanished rows made',cleaned[1],'(each after the refreshes removed the one before)')
print('runs',n,'writes',writes,'writes missing from the next list',missed,'errors',errors[:5],len(errors))
