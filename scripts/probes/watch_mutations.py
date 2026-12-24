#!/usr/bin/env python3
"""Break one rule of watch and the quiet refresh at a time in a copy of the tree, and check that the named test notices.

Usage: watch_mutations.py, from the root of the checkout. Takes about a minute; live_state_mutations.py covers the
Beads cache and the lock-free refresh.
"""
import concurrent.futures, pathlib, shutil, subprocess, sys, tempfile
W, S, G, R = 'Sources/watch.py', 'Sources/streams.py', 'Sources/manager.py', 'Sources/retro.py'
A, V = 'Sources/subagents.py', 'Sources/workstream_review.py'
Q, T, P = 'Tests.test_watch.QuietRefreshTests.', 'Tests.test_watch.WatchTests.', 'Tests.test_watch.WatchProcessTests.'
L = 'Tests.test_workstream_terminals.'
C = 'Tests.test_watch.BuildCacheTests.'
M = [(W, '                self.seen, self.rebuilt = current, now\n                self.build()\n',
      '                self.build()\n                self.seen, self.rebuilt = self.signals(), self.monotonic()\n',
      T + 'test_change_during_a_read_leads_to_one_more_read'),
     (W, 'if current != self.seen or', 'if', P + 'test_hook_write_appears_within_one_second'),
     (W, 'if current != self.seen or', 'if', P + 'test_beads_write_appears'),
     (W, '            sockets = sorted(os.listdir(self.bridge.TERMINALS))', '            sockets = None', P + 'test_terminal_socket_appears'),
     (W, '            version = self.signal_db.execute("PRAGMA data_version").fetchone()[0]', '            version = None',
      P + 'test_hook_write_appears_within_one_second'),
     (W, 'return beads.signature(self.bridge.ROOT / ".beads"), version, sockets', 'return None, version, sockets',
      P + 'test_beads_write_appears'),
     (S, '                renew_blockers(books, started, BLOCKERS_RENEW_SECONDS if own is None else 0)\n            books.commit()',
      '                renew_blockers(books, started, BLOCKERS_RENEW_SECONDS if own is None else 0)',
      T + 'test_no_transaction_stays_open_between_checks'),
     (W, '            version = self.signal_db.execute("PRAGMA data_version").fetchone()[0]',
      '            version = self.signal_db.execute("PRAGMA data_version").fetchone()[0]\n'
      '            self.held = self.signal_db.execute("SELECT 1 FROM activity UNION ALL SELECT 1 FROM activity")\n'
      '            self.held.fetchone()', T + 'test_no_transaction_stays_open_between_checks'),
     (W, 'rows = self.bridge.streams(own=self.signal_db)', 'rows = self.bridge.streams()',
      Q + 'test_blockers_stay_fresh_without_changes'),
     (W, 'rows = self.bridge.streams(own=self.signal_db)', 'rows = self.bridge.streams()',
      T + 'test_blocker_history_kept_without_waking_watch'),
     (S, 'step=retro.LAST_SEEN_STEP)', 'step=0)', Q + 'test_second_refresh_writes_nothing'),
     (S, 'for key in ("blockers_snapshot", "blockers_seen")', 'for key in ("blockers_snapshot",)',
      L + 'RefreshLockTests.test_older_refresh_does_not_replace_a_newer_one_without_a_signature'),
     (S, '    if started < max([mark for mark in marks if mark <= now], default=0):\n        return False',
      '    if False:\n        return False',
      L + 'RefreshLockTests.test_older_refresh_does_not_replace_a_newer_one_without_a_signature'),
     (S, '    if started < max([mark for mark in marks if mark <= now], default=0):',
      '    if started < max(marks, default=0):', L + 'RefreshLockTests.test_blockers_recover_from_a_clock_set_back'),
     (W, '        return REBUILD if busy else IDLE_REBUILD', '        return REBUILD',
      T + 'test_timed_build_every_30_s_unless_a_terminal_works'),
     (W, '        return REBUILD if busy else IDLE_REBUILD', '        return IDLE_REBUILD',
      T + 'test_timed_build_every_30_s_unless_a_terminal_works'),
     (W, 'terminal.get("state") in BUSY', 'terminal.get("state") == "Working"',
      T + 'test_timed_build_every_30_s_unless_a_terminal_works'),
     (W, '            return REBUILD\n        busy', '            return IDLE_REBUILD\n        busy',
      T + 'test_error_line_then_recovery'),
     (S, '    manager_store.set_setting(db, "blockers_snapshot", repr(started))\n    return True',
      '    return True', L + 'RefreshLockTests.test_older_refresh_does_not_replace_a_newer_one_without_a_signature'),
     (W, '        self.sent = None\n        message', '        message', T + 'test_error_line_then_recovery'),
     (W, 'if content != self.sent:', 'if True:', T + 'test_snapshot_only_when_changed'),
     (W, 'ensure_ascii=True', 'ensure_ascii=False', P + 'test_lines_are_whole_json'),
     (W, 'return self.parent != 1 and os.getppid() != self.parent', 'return False', P + 'test_watch_exits_when_its_parent_is_killed'),
     (W, '            pass\n        self.exit(0)', '            pass', P + 'test_watch_exits_when_stdin_closes'),
     (W, 'now - self.progress < STALLED', 'True', T + 'test_alive_line_when_idle'),
     (S, 'def unchanged():\n        return set(', 'def unchanged():\n        return False and set(', Q + 'test_second_refresh_writes_nothing'),
     (S, 'if version is not None and beads.signature(ROOT / ".beads") != version:', 'if False:',
      L + 'RefreshLockTests.test_older_refresh_does_not_replace_newer_blockers'),
     (S, 'if started - seen >= step or', 'if True or', Q + 'test_second_refresh_writes_nothing'),
     (S, ' or seen > time.time():', ':', L + 'WorkstreamTerminalsTests.test_prompt_skips_blockers_the_app_has_not_refreshed_lately'),
     (S, 'return 0 <= now - float(', 'return -1e12 <= now - float(',
      L + 'WorkstreamTerminalsTests.test_prompt_skips_blockers_the_app_has_not_refreshed_lately'),
     (S, "if saved.get('project:' + issue['id']) != project:", 'if True:', Q + 'test_second_refresh_writes_nothing'),
     (S, " and saved.get('question:' + issue['id']) != '1'", '', Q + 'test_second_refresh_writes_nothing'),
     (R, 'WHERE blocker_history.action IS NOT excluded.action', 'WHERE 1 OR blocker_history.action IS NOT excluded.action',
      Q + 'test_second_refresh_writes_nothing'),
     (G, '    folded = substreams.managed(rows)', '    folded = rows[:] = substreams.managed(rows)',
      T + 'test_rows_reach_the_app_as_streams_built_them'),
     (G, '    if rows is None:\n        rows = bridge.streams()', '    rows = bridge.streams()',
      T + 'test_manager_state_uses_the_rows_and_still_confirms_a_sweep_under_the_lock'),
     (S, '            scanned = db if own is None else own', '            scanned = db', T + 'test_transcript_scan_does_not_wake_watch'),
     (A, 'if cached and cached[0] == mtime:', 'if cached:', C + 'test_subagents_folder_and_meta_changes_show'),
     (A, "    cached = _metas.get(file)\n        if cached and cached[0] == key:", "    cached = _metas.get(file)\n        if cached:",
      C + 'test_subagents_folder_and_meta_changes_show'),
     (A, "    if transcript and stored.get(sid) != transcript:", "    if False:",
      C + 'test_subagents_folder_and_meta_changes_show'),
     (V, "    cached = _handoffs.get(file)\n        if cached and cached[0] == key:",
      "    cached = _handoffs.get(file)\n        if cached:", C + 'test_review_handoff_change_shows'),
     (V, '        if stream in merged:\n            merged[stream] = float(value or 0)', '        pass',
      C + 'test_review_handoff_change_shows'),
     (V, '            if stream in merged:\n                merged[stream] = max(', '            if False:\n                merged[stream] = max(',
      'Tests.test_workstream_review')]


def one(m):
    file, a, b, test = m
    with tempfile.TemporaryDirectory() as d:
        for n in ('Sources', 'Tests'):
            shutil.copytree(n, d + '/' + n)
        p = pathlib.Path(d, file)
        s = p.read_text()
        if s.count(a) != 1:
            return f'BAD MUTANT {a!r} x{s.count(a)}'
        p.write_text(s.replace(a, b))
        r = subprocess.run([sys.executable, '-m', 'unittest', test], cwd=d, capture_output=True, text=True, timeout=600)
        return ('caught  ' if r.returncode else 'MISSED  ') + test.split('.')[-1] + '  <- ' + a.strip()[:60].replace('\n', ' ')


with concurrent.futures.ThreadPoolExecutor(4) as pool:
    results = list(pool.map(one, M))
print(*results, sep='\n')
print(f"{sum(r.startswith('caught') for r in results)} of {len(results)} caught")
