#!/usr/bin/env python3
"""Two list loops, a manager-state loop and a bd writer at once for 40 s: every write must show in the next list.

Usage: refresh_concurrency.py HOME    HOME is made by scratch_home.py; never pass the live data folder, this writes to it.
"""
import json,os,pathlib,subprocess,sys,threading,time
if len(sys.argv)!=2: sys.exit(__doc__)
home=str(pathlib.Path(sys.argv[1]).resolve()); src=str(pathlib.Path(__file__).resolve().parents[2]/'Sources')
if home==str(pathlib.Path.home()/'Library/Application Support/Meridian'): sys.exit('Pass a scratch home made by scratch_home.py.')
B='/Applications/Meridian.app/Contents/Helpers/bd'
env=dict(os.environ,MERIDIAN_HOME=home,PATH='/Applications/Meridian.app/Contents/Helpers:'+os.environ['PATH'])
bd=lambda *a: subprocess.run([B,*a],env=dict(env,HOME=home,BEADS_DIR=home+'/.beads'),cwd=home,capture_output=True,text=True)
run=lambda a: subprocess.run(['/usr/bin/python3',src+'/streams.py',a],env=env,capture_output=True,text=True)
end=time.time()+40; errors=[]; n={}
def loop(a):
    while time.time()<end:
        r=run(a); n[a]=n.get(a,0)+1
        if r.returncode: errors.append((a,r.stderr[-300:]))
ts=[threading.Thread(target=loop,args=(a,)) for a in ('list','list','manager-state')]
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
print('runs',n,'writes',writes,'writes missing from the next list',missed,'errors',errors[:5],len(errors))
