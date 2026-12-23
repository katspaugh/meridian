"""Usage: beads_flatten.py ROOT BACKUPDIR. Backs up ROOT/.beads, flattens its Dolt history, clones the result.

The exact sequence run by hand on the live store on 2026-12-23. Compare the two clones with beads_compare.py.
The clones still name the live .beads/backup as their Dolt backup: never open them with bd as they are.
"""
import signal,fcntl,os,subprocess,sys,time
root,out=sys.argv[1:3]; beads=root+'/.beads'; B='/Applications/Meridian.app/Contents/Helpers/bd'
t0=time.time()
def say(*a): print(f'{time.time()-t0:6.1f}s',*a,flush=True)
def lock(path,limit):
    f=open(path,'a'); end=time.time()+limit
    while True:
        try: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB); return f
        except BlockingIOError:
            if time.time()>end: sys.exit(f'could not lock {path}; nothing was changed' )
            time.sleep(.02)
def queue(path,limit):
    # A blocking wait takes its turn; polling never wins against the processes already queued.
    f=open(path,'a'); signal.signal(signal.SIGALRM,lambda *a: sys.exit(f'{path} stayed busy; nothing was changed'))
    signal.alarm(limit); fcntl.flock(f,fcntl.LOCK_EX); signal.alarm(0); return f
def clone(name):
    os.makedirs(f'{out}/{name}',exist_ok=True)
    g=lock(beads+'/embeddeddolt.gate.lock',40)
    subprocess.run(['cp','-cR',beads+'/embeddeddolt',f'{out}/{name}/embeddeddolt'],check=True); g.close(); say('cloned',name)
def rest():
    # Everything but the database, before any lock: the telemetry and Dolt's own backup folder.
    os.makedirs(out+'/before')
    for n in os.listdir(beads):
        if n!='embeddeddolt': subprocess.run(['cp','-cR',f'{beads}/{n}',f'{out}/before/{n}'],check=n!='eventsData',stderr=subprocess.DEVNULL if n=='eventsData' else None)
    say('copied other files')
if os.path.exists(out): sys.exit('backup folder exists')
os.makedirs(out,mode=0o700)
rest(); b=queue(root+'/bridge.lock',95); say('app bridge paused')
clone('before')
p=subprocess.run([B,'flatten','--force'],cwd=root,env=dict(os.environ,HOME=root,BEADS_DIR=beads),capture_output=True,text=True)
say('flatten exit',p.returncode,p.stdout[-300:],p.stderr[-300:])
clone('after'); b.close(); say('app bridge resumed')
sys.exit(p.returncode)
