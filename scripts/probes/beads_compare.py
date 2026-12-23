"""Usage: beads_compare.py BACKUPDIR SCRATCH. Compares every table's content hash in before/ and after/.

Needs the dolt command. It works on further clones in SCRATCH, so the backup itself is never opened.
"""
import subprocess,sys,os,json,concurrent.futures as c
out,scr=sys.argv[1:3]; os.makedirs(scr)
def q(d,s):
    r=subprocess.run(['dolt','sql','-r','json','-q',s],cwd=d,capture_output=True,text=True)
    if r.returncode: sys.exit(s+': '+r.stderr[-400:])
    return json.loads(r.stdout or '{}').get('rows',[])
def load(n):
    d=f'{scr}/{n}'; subprocess.run(['cp','-cR',f'{out}/{n}/embeddeddolt/mx',d],check=True)
    ts=[next(v for k,v in r.items() if k.startswith('Tables_in')) for r in q(d,"show full tables where Table_type='BASE TABLE'")]
    sel=' union all '.join(f"select '{t}' t, count(*) n, dolt_hashof_table('{t}') h from `{t}`" for t in ts)
    return d,{r['t']:(r['n'],r['h']) for r in q(d,sel)}
with c.ThreadPoolExecutor(2) as e: (bd,b),(ad,a)=e.map(load,('before','after'))
print(f"{'table':34}{'before':>8}{'after':>8}  content")
for t in sorted(set(a)|set(b)):
    x,y=b.get(t),a.get(t)
    if x==y and x[0]==0: continue
    print(f"{t:34}{x and x[0]!s:>8}{y and y[0]!s:>8}  {'same' if x==y else 'DIFFERENT'}")
print(len(b),'tables before,',len(a),'after')
for n,d in(('before',bd),('after',ad)): print(n,q(d,'select count(*) commits from dolt_log'),q(d,'select count(*) dirty from dolt_status'))
