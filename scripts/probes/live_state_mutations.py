#!/usr/bin/env python3
"""Break one rule at a time in a copy of the tree and check that the named test notices.

Usage: live_state_mutations.py, from the root of the checkout. Covers the Beads cache and the lock-free refresh.
"""
import concurrent.futures, pathlib, shutil, subprocess, sys, tempfile
B,S='Sources/beads.py','Sources/streams.py'
L='Tests.test_workstream_terminals.RefreshLockTests.'; C='Tests.test_beads.CacheTests.'
M=[(B,'if before and signature(folder) == before:','if before:',C+'test_write_during_read_is_not_cached'),
(B,'0 <= time.time() - saved["read"] < MAX_AGE','True',C+'test_cache_older_than_60_seconds_is_reread'),
(B,'read=started','read=time.time()',C+'test_age_counts_from_before_a_slow_read'),
(B,'0 <= time.time()','time.time()',C+'test_cache_from_the_future_is_reread'),
(B,'!= "embedded"','== "x"',C+'test_unknown_layout_is_never_cached'),
(B,'entry.stat().st_size)','entry.stat().st_mtime_ns)','Tests.test_beads.RealStoreTests.test_reads_keep_the_signature'),
(B,'before and not fresh','before',C+'test_fresh_bypasses_the_cache'),
('Sources/substreams.py','beads.issues(bridge, fresh=True)','beads.issues(bridge)','Tests.test_beads.CallerTests.test_cap_check_never_rests_on_the_cache'),
('Sources/linear_workstreams.py','beads.issues(bridge, fresh=True)','beads.issues(bridge)','Tests.test_beads.CallerTests.test_linear_match_never_rests_on_the_cache'),
(S,'for path in dead if held else ():','for path in dead:',L+'test_dead_socket_is_removed_only_under_the_lock'),
(S,'                if answers(path):\n','                if False:\n',L+'test_replaced_socket_is_not_removed'),
(S,'if getattr(lock_state, "held", False):','if False:',L+'test_launch_replaces_a_dead_socket'),
(S,'        if not held:\n            return\n','',L+'test_vanished_worker_goes_offline'),
(S,'            if key not in live:\n','            if True:\n',L+'test_terminal_started_during_refresh_stays_working')]
def one(m):
    file,a,b,test=m
    with tempfile.TemporaryDirectory() as d:
        for n in ('Sources','Tests'): shutil.copytree(n,d+'/'+n)
        p=pathlib.Path(d,file); s=p.read_text()
        if s.count(a)!=1: return f'BAD MUTANT {a!r} x{s.count(a)}'
        p.write_text(s.replace(a,b))
        r=subprocess.run([sys.executable,'-m','unittest',test],cwd=d,capture_output=True,text=True)
        return ('caught  ' if r.returncode else 'MISSED  ')+test.split('.')[-1]+'  <- '+a.strip()[:60]
with concurrent.futures.ThreadPoolExecutor(4) as pool: print(*pool.map(one,M),sep='\n')
