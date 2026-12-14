"""Proactive messages, action guards, rules and timing, with no model/network calls."""
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_manager_actions import Fixture
import manager
import manager_store as store


class ProactiveTests(Fixture):
    def setUp(self):
        super().setUp()
        self.rows[0]['reviewHistory'] = []  # As bridge.streams() rows carry it; ready_note fails closed without it.
        # By default each polled head carries the reviewed tree; tests that push elsewhere override this.
        # create=True only so these tests also run against Sources from before head_tree (scripts/probes/red-on-parent.sh).
        tree = patch('workstream_review.head_tree', create=True,
                     side_effect=lambda bridge, stream, head: (self.rows[0]['reviewHistory'] or [{}])[0].get('revision'))
        self.head_tree = tree.start()
        self.addCleanup(tree.stop)

    def item(self, **changes):
        return dict(dict(stream='w1', terminal='t1', kind='next', text='Tests pass. Ship it?', newSubject=False,
                         buttons=[dict(label='Later', action='later', terminal='', value='')]), **changes)

    def accept(self, item, trigger='sweep', **kwargs):
        with self.db() as db:
            manager.accept_messages(db, {'messages': [item]}, self.rows, trigger, 'w1', **kwargs)
            return store.messages(db)

    def messages(self):
        with self.db() as db:
            return store.messages(db)

    def test_migration_is_repeatable_and_keeps_messages(self):
        self.accept(self.item())
        with self.db() as db:
            store.initialize(db)
            store.initialize(db)
            self.assertEqual(len(store.messages(db)), 1)

    def test_later_survives_rewording_and_reopens_only_for_new_subject(self):
        first = self.accept(self.item())[0]
        self.assertTrue(manager.message_action(self.bridge, first['id'], first['revision'], 'later', 0))
        self.assertEqual(self.accept(self.item(text='Everything passed. Release?')), [])
        reopened = self.accept(self.item(text='A different PR is ready.', newSubject=True))[0]
        self.assertEqual(reopened['id'], first['id'])
        self.assertGreater(reopened['revision'], first['revision'])
        self.assertFalse(reopened['seen'])
        self.assertFalse(manager.message_action(self.bridge, first['id'], first['revision'], 'later', 0))

    def test_repeated_identical_message_does_not_reset_read_state(self):
        first = self.accept(self.item())[0]
        manager.message_action(self.bridge, first['id'], first['revision'], 'seen')
        again = self.accept(self.item())[0]
        self.assertTrue(again['seen'])
        self.assertEqual(again['revision'], first['revision'])

    def test_bad_messages_keep_previous_valid_message(self):
        first = self.accept(self.item())
        for item in (None, {}, self.item(stream='ghost'), self.item(kind='other'), self.item(text=7),
                     self.item(terminal='ghost'), self.item(buttons='bad')):
            self.assertEqual(self.accept(item), first)

    def test_unknown_buttons_and_unlinked_urls_are_dropped(self):
        msg = self.accept(self.item(buttons=[dict(label='Erase', action='exec', value='rm -rf /'),
                    dict(label='Open', action='open', value='https://example.com'),
                    dict(label='Tell', action='tell', terminal='ghost', value='go')]))[0]
        self.assertEqual(msg['buttons'], [])

    def test_stop_cannot_publish_reminders_rules_or_other_streams(self):
        for item in (self.item(kind='reminder'), self.item(kind='rule'), self.item(stream='other')):
            self.assertEqual(self.accept(item, 'stop'), [])
        self.assertEqual(len(self.accept(self.item(kind='status'), 'stop')), 1)

    def test_long_message_is_cut_and_logged(self):
        with patch.object(manager.workstream_log, 'record') as log:
            msg = self.accept(self.item(text='a' * 101))[0]
        self.assertEqual(len(msg['text']), 100)
        log.assert_called_once()

    def test_paused_produces_no_messages(self):
        with self.db() as db:
            store.set_setting(db, 'paused', '1')
        self.assertEqual(self.accept(self.item()), [])

    def test_unread_excludes_status_and_read_questions(self):
        self.accept(self.item(kind='status'))
        self.accept(self.item())
        with self.db() as db:
            ask = store.open_ask(db, 'w1', 't1', 'Choose?', [], '')
            self.assertEqual(store.state(db)['unread'], 2)
            db.execute('INSERT INTO manager_ask_reads VALUES (?)', (ask,))
            self.assertEqual(store.state(db)['unread'], 1)

    def test_tell_rechecks_runtime_even_if_snapshot_says_idle(self):
        msg = self.accept(self.item(buttons=[dict(label='Ship', action='tell', terminal='t1', value='Ship it.')]))[0]
        self.set_activity('t1', 'Working')
        self.assertFalse(manager.message_action(self.bridge, msg['id'], msg['revision'], 'tell', 0))
        self.run.assert_not_called()
        self.assertEqual(len(self.messages()), 1)
        self.set_activity('t1', 'Review')
        self.assertTrue(manager.message_action(self.bridge, msg['id'], msg['revision'], 'tell', 0))
        self.assertEqual(self.typed(), [b'\x1b[200~Ship it.\x1b[201~', b'\r'])
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.events()[-1][2:4], ('button', 'tell'))

    def test_rules_require_two_real_prompts_and_save_only_on_click(self):
        project = store.project_key(self.rows[0])
        rule = self.item(kind='rule', rule='Rebuild before finishing.', ruleEvidence=['Rebuild at end', 'Rebuild at end'],
                         buttons=[dict(label='Save', action='save', terminal='', value='')])
        with self.db() as db:
            store.record_prompt(db, project, 't1', 'Rebuild at end')
        self.assertEqual(self.accept(rule), [])
        with self.db() as db:
            store.record_prompt(db, project, 't1', 'Rebuild at end')
        msg = self.accept(rule)[0]
        self.assertEqual(store.project_rules(self.root, project), '')
        self.assertTrue(manager.message_action(self.bridge, msg['id'], msg['revision'], 'save', 0))
        self.assertIn('Rebuild before finishing.', store.project_rules(self.root, project))
        self.assertIn('Rebuild before finishing.', manager.project_context(self.bridge, self.rows))

    def test_prompt_history_is_capped_and_worktrees_share_repository(self):
        first = store.project_key(dict(repository='/repo', folder='/worktree/one'))
        second = store.project_key(dict(repository='/repo', folder='/worktree/two'))
        self.assertEqual(first, second)
        with self.db() as db:
            for i in range(40):
                store.record_prompt(db, first, 't1', str(i) + 'x' * 600)
            rows = db.execute('SELECT text FROM manager_prompts').fetchall()
            self.assertEqual(len(rows), 30)
            self.assertTrue(all(len(r[0]) == 500 for r in rows))
        self.assertNotEqual(store.rules_path(self.root, '/one/repo'), store.rules_path(self.root, '/two/repo'))

    def test_manager_prompts_are_not_used_as_owner_rule_evidence(self):
        with self.db() as db:
            store.note_tell(db, 't1', 'Go.')
        manager.review(self.bridge, 't1', 's', dict(hook_event_name='UserPromptSubmit', prompt='Go.'))
        self.assertEqual(self.query('SELECT * FROM manager_prompts'), [])
        manager.review(self.bridge, 't1', 's', dict(hook_event_name='UserPromptSubmit', prompt='My instruction'))
        self.assertEqual(self.query('SELECT text FROM manager_prompts'), [('My instruction',)])

    def test_reminder_is_once_per_prompt_and_works_when_paused(self):
        self.set_activity('t1', 'Working')
        with self.db() as db:
            store.set_setting(db, 'paused', '1')
            store.note_user_prompt(db, 't1', 'Work', now=time.time() - 301)
        self.assertTrue(manager.planned_reminder(self.bridge, 't1', 's'))
        self.assertFalse(manager.planned_reminder(self.bridge, 't1', 's'))
        manager.review(self.bridge, 't1', 's', dict(hook_event_name='UserPromptSubmit', prompt='More work'))
        self.assertFalse(manager.planned_reminder(self.bridge, 't1', 's'))

    def test_reminder_requires_working_session_and_few_tasks(self):
        with self.db() as db:
            store.note_user_prompt(db, 't1', 'Work', now=time.time() - 301)
        self.assertFalse(manager.planned_reminder(self.bridge, 't1', 's'))
        self.set_activity('t1', 'Working')
        self.assertFalse(manager.planned_reminder(self.bridge, 't1', 'old-session'))
        self.rows[0]['tasks'].append(dict(id='w1.2', status='open'))
        self.assertFalse(manager.planned_reminder(self.bridge, 't1', 's'))

    def test_tool_phrases_use_descriptions_and_basename(self):
        self.assertEqual(store.tool_phrase(dict(tool_name='Bash', tool_input={'description': 'Running tests'})), 'Running tests')
        self.assertEqual(store.tool_phrase(dict(tool_name='Edit', tool_input={'file_path': '/tmp/app.py'})), 'Editing app.py')
        self.assertEqual(store.tool_phrase(dict(tool_name='WebSearch', agent_id='child')), 'subagent: Searching the web')

    PR = 'https://github.com/o/r/pull/12'
    READY = dict(state='OPEN', checks=2, finished=2, failed=0, head='abc', mergeable='MERGEABLE')

    def poll(self, **changes):
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr')]
        manager.pull_messages(self.bridge, {self.PR: dict(self.READY, **changes)})
        return self.messages()

    def test_ready_card_text_without_review(self):
        msg, = self.poll()
        self.assertEqual(msg['text'], 'PR #12 is ready to merge. CI green, no conflicts, no Meridian review.')
        self.assertEqual(msg['kind'], 'ready')
        self.assertEqual([b['label'] for b in msg['buttons']], ['Merge', 'Open', 'Later'])
        self.assertEqual(msg['buttons'][0]['value'], 'The PR checks passed. Merge it: ' + self.PR)
        self.assertEqual(manager.MERGE_PROMPT, 'The PR checks passed. Merge it: ')

    def test_ready_card_without_agent_terminal_has_no_merge(self):
        self.rows[0]['terminals'] = [self.terminal('t2', 'shell', 'Ready')]
        msg, = self.poll()
        self.assertEqual([b['label'] for b in msg['buttons']], ['Open', 'Later'])

    def test_open_card_gains_merge_when_an_agent_terminal_appears_on_the_same_head(self):
        self.rows[0]['terminals'] = [self.terminal('t2', 'shell', 'Ready')]
        msg, = self.poll()
        self.assertEqual([b['label'] for b in msg['buttons']], ['Open', 'Later'])
        manager.message_action(self.bridge, msg['id'], msg['revision'], 'seen')
        self.rows[0]['terminals'].append(self.terminal('t1', 'claude', 'Review'))
        now, = self.poll()
        # Same id, head and read state: the app keys on ready/<id>/<head>, so this does not notify again. New
        # buttons bump the revision, so a click on the old ones is rejected.
        self.assertEqual((now['id'], now['revision'], now['head'], now['seen']), (msg['id'], msg['revision'] + 1, 'abc', True))
        self.assertEqual(now['terminal'], 't1')
        self.assertEqual(now['buttons'][0], dict(label='Merge', action='tell', terminal='t1',
                                                 value=manager.MERGE_PROMPT + self.PR))
        self.assertEqual([b['label'] for b in now['buttons']], ['Merge', 'Open', 'Later'])
        self.assertEqual(self.poll(), [now])  # Nothing changed: same revision.
        self.rows[0]['terminals'] = [self.terminal('t2', 'shell', 'Ready')]  # The agent terminal closes again.
        gone, = self.poll()
        self.assertEqual(([b['label'] for b in gone['buttons']], gone['revision']), (['Open', 'Later'], now['revision'] + 1))
        self.assertFalse(manager.message_action(self.bridge, now['id'], now['revision'], 'tell', 0))
        self.assertEqual(self.run.call_args_list, [])

    def test_old_merge_click_is_rejected_after_its_terminal_is_replaced(self):
        self.rows[0]['terminals'] = [self.terminal('tA', 'claude', 'Review')]
        old, = self.poll()
        self.assertEqual(old['buttons'][0]['terminal'], 'tA')
        self.rows[0]['terminals'] = [self.terminal('tB', 'codex', 'Review')]
        new, = self.poll()
        self.assertEqual((new['id'], new['head'], new['revision'], new['buttons'][0]['terminal']),
                         (old['id'], 'abc', old['revision'] + 1, 'tB'))
        self.assertFalse(manager.message_action(self.bridge, old['id'], old['revision'], 'tell', 0))
        self.assertEqual(self.run.call_args_list, [])

    def test_not_ready_when_draft_conflict_or_changes_requested(self):
        for changes in (dict(state='DRAFT'), dict(attention=['Merge conflict']),
                        dict(attention=['Review requested from you', 'Changes requested'])):
            with self.subTest(changes=changes):
                self.assertEqual(self.poll(**changes), [])
                self.assertIsNone(self.setting('pr_ready:w1:' + self.PR))

    def test_not_ready_while_checks_run_fail_or_close(self):
        for changes in (dict(finished=1), dict(failed=1), dict(state='MERGED'), dict(state='CLOSED')):
            with self.subTest(changes=changes):
                self.assertEqual(self.poll(**changes), [])

    def test_unknown_mergeability_waits_without_signalling_the_head(self):
        self.assertEqual(self.poll(mergeable='UNKNOWN'), [])
        self.assertIsNone(self.setting('pr_ready:w1:' + self.PR))
        self.assertEqual(self.poll(mergeable=None), [])
        self.assertIsNone(self.setting('pr_ready:w1:' + self.PR))
        self.assertEqual(len(self.poll()), 1)
        self.assertEqual(self.setting('pr_ready:w1:' + self.PR), 'abc')

    def test_ready_note_fails_closed_without_row_fields(self):
        for missing in ('reviewHistory', 'terminals'):
            with self.subTest(missing=missing):
                row = {k: v for k, v in self.rows[0].items() if k != missing}
                self.assertIsNone(manager.ready_note(row, self.READY, lambda: 'r1', lambda: 'r1'))
        self.assertEqual(manager.ready_note(self.rows[0], self.READY, lambda: 'r1', lambda: 'r1'),
                         'CI green, no conflicts, no Meridian review.')

    def test_not_ready_without_checks(self):
        self.assertEqual(self.poll(checks=0, finished=0), [])

    def test_reviewer_gate(self):
        def history(status, revision='r1'):
            self.rows[0]['reviewHistory'] = [dict(status=status, revision=revision),
                                             dict(status='Passed', revision='r0')]
        with patch('workstream_review.current_revision', return_value='r2') as current:
            for status in ('Changes requested', 'Previous revision', 'Reviewing', 'Queued', 'Incomplete'):
                with self.subTest(status=status):
                    history(status)
                    self.assertEqual(self.poll(), [])
            current.assert_not_called()  # Only a Passed review needs the revision.
            history('Passed')
            self.assertEqual(self.poll(), [])
            current.assert_called_with(self.bridge, 'w1')
            current.return_value = 'r1'
            msg, = self.poll()
        self.assertEqual(msg['text'], 'PR #12 is ready to merge. CI green, no conflicts, Reviewer passed.')

    def test_reviewed_tree_must_be_the_pull_request_heads(self):
        """A push from elsewhere leaves this worktree at the reviewed tree; its head is not the reviewed code."""
        self.rows[0]['reviewHistory'] = [dict(status='Passed', revision='r1')]
        with patch('workstream_review.current_revision', return_value='r1'):
            msg, = self.poll()
            self.head_tree.assert_called_with(self.bridge, 'w1', 'abc')
            self.head_tree.side_effect = lambda bridge, stream, head: 'r1' if head == 'abc' else 'other-tree'
            self.assertEqual(self.poll(head='def'), [])
            self.assertEqual(self.poll(head='def'), [])
            self.head_tree.side_effect = lambda bridge, stream, head: ''  # Not fetched here: unknown, never ready.
            self.assertEqual(self.poll(head='ghi'), [])
        with patch.object(manager, 'tell') as tell:
            self.assertFalse(manager.message_action(self.bridge, msg['id'], msg['revision'], 'tell', 0))
            tell.assert_not_called()

    def test_revision_failure_is_not_ready(self):
        self.rows[0]['reviewHistory'] = [dict(status='Passed', revision='r1')]
        with patch('workstream_review.current_revision', side_effect=OSError('no packet')):
            self.assertEqual(self.poll(), [])

    def test_revision_runs_outside_transaction_and_lock(self):
        import test_manager
        self.rows[0]['reviewHistory'] = [dict(status='Passed', revision='r1')]
        seen = []

        def current(bridge, stream):
            seen.append((self.bridge.locked, all(test_manager.Fixture.closed(db) for db in self.bridge.connections)))
            return 'r1'
        with patch('workstream_review.current_revision', side_effect=current):
            self.assertEqual(len(self.poll()), 1)
            self.assertEqual(len(self.poll()), 1)  # The recheck of a signalled head is also outside both.
        self.assertEqual(seen, [(False, True)] * 2)

    def test_revision_is_rechecked_on_every_poll_of_a_signalled_head(self):
        self.rows[0]['reviewHistory'] = [dict(status='Passed', revision='r1')]
        with patch('workstream_review.current_revision', return_value='r1') as current:
            msg, = self.poll()
            self.assertEqual(self.poll(), [msg])
            self.assertEqual(current.call_count, 2)
            # The tree changed after the review, with the same head and review: the card comes down.
            current.return_value = 'r1-edited'
            self.assertEqual(self.poll(), [])
            self.assertEqual(current.call_count, 3)
            current.return_value = 'r1'
            back, = self.poll()
        self.assertEqual((back['id'], back['revision']), (msg['id'], msg['revision']))

    def test_not_ready_while_agent_working(self):
        self.rows[0]['terminals'][0]['state'] = 'Working'
        self.assertEqual(self.poll(), [])
        self.rows[0]['terminals'][0]['state'] = 'Ready'
        self.rows[0]['terminals'][0]['agents'] = [dict(id='a1', state='Working')]
        self.assertEqual(self.poll(), [])
        self.rows[0]['terminals'][0]['agents'] = [dict(id='a1', state='Needs you')]
        self.assertEqual(len(self.poll()), 1)

    def test_paused_manager_posts_nothing(self):
        with self.db() as db:
            store.set_setting(db, 'paused', '1')
        self.assertEqual(self.poll(), [])
        self.assertIsNone(self.setting('pr_ready:w1:' + self.PR))

    def test_once_per_head(self):
        msg, = self.poll()
        self.assertTrue(manager.message_action(self.bridge, msg['id'], msg['revision'], 'later', 2))
        self.assertEqual(self.poll(failed=1), [])
        self.assertEqual(self.poll(), [])
        again, = self.poll(head='def')
        self.assertEqual(again['id'], msg['id'])
        self.assertGreater(again['revision'], msg['revision'])

    def test_new_head_bumps_revision_of_an_open_card(self):
        # A new push bumps the revision and names a new head, the app's notification key ready/<id>/<head>,
        # even when the owner left the previous card open.
        msg, = self.poll()
        self.assertEqual(self.poll(), [msg])
        again, = self.poll(head='def')
        self.assertEqual(again['id'], msg['id'])
        self.assertGreater(again['revision'], msg['revision'])
        self.assertFalse(again['seen'])

    def gh(self, **changes):
        """A `gh pr view --json` reply for a green, mergeable pull request, as workstream_links reads it."""
        return dict(dict(title='Ship it', state='OPEN', isDraft=False, headRefOid='abc123', mergeable='MERGEABLE',
                         reviewDecision='REVIEW_REQUIRED', additions=1, deletions=1,
                         statusCheckRollup=[dict(__typename='CheckRun', name='ci', status='COMPLETED', conclusion='SUCCESS')]),
                    **changes)

    def test_real_pull_summaries_drive_the_gates(self):
        # Feed the poller's own summaries, not hand-made dicts, so draft, conflict, review and head mapping are real.
        import workstream_links
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr')]

        def poll(**changes):
            manager.pull_messages(self.bridge, {self.PR: workstream_links.summarize(self.gh(**changes))})
            return self.messages()
        running = [dict(__typename='CheckRun', name='ci', status='IN_PROGRESS', conclusion='')]
        self.assertEqual(workstream_links.summarize(self.gh())['mergeable'], 'MERGEABLE')
        self.assertNotIn('mergeable', workstream_links.summarize(self.gh(mergeable=None)))
        for changes in (dict(isDraft=True), dict(mergeable='CONFLICTING'), dict(reviewDecision='CHANGES_REQUESTED'),
                        dict(mergeable='UNKNOWN'), dict(mergeable=None),
                        dict(statusCheckRollup=[]), dict(statusCheckRollup=running),
                        dict(statusCheckRollup=[dict(running[0], status='COMPLETED', conclusion='FAILURE')])):
            with self.subTest(changes=changes):
                self.assertEqual(poll(**changes), [])
                # Not ready leaves the head unsignalled, so it can still post once GitHub settles.
                self.assertIsNone(self.setting('pr_ready:w1:' + self.PR))
        msg, = poll()
        self.assertEqual(msg['text'], 'PR #12 is ready to merge. CI green, no conflicts, no Meridian review.')
        self.assertEqual(self.setting('pr_ready:w1:' + self.PR), 'abc123')
        self.assertEqual(poll(), [msg])
        again, = poll(headRefOid='def456')
        self.assertGreater(again['revision'], msg['revision'])

    def test_card_is_withdrawn_when_a_new_head_is_not_ready(self):
        msg, = self.poll()
        self.assertEqual((msg['head'], msg['pull']), ('abc', self.PR))
        # A push while the card is up: the new head's checks are still running, so the card comes down.
        self.assertEqual(self.poll(head='def', finished=1), [])
        self.assertEqual(self.poll(head='def', finished=1), [])
        again, = self.poll(head='def')
        self.assertEqual((again['id'], again['head']), (msg['id'], 'def'))
        self.assertGreater(again['revision'], msg['revision'])

    def test_card_is_withdrawn_when_a_gate_fails_and_restored_without_a_new_revision(self):
        msg, = self.poll()
        for changes in (dict(failed=1), dict(attention=['Merge conflict']), dict(attention=['Changes requested']),
                        dict(state='DRAFT'), dict(finished=1), dict(mergeable='UNKNOWN'), dict(mergeable=None)):
            with self.subTest(changes=changes):
                self.assertEqual(self.poll(**changes), [])
                back, = self.poll()
                # The same card returns at the same revision, so the app does not notify a second time.
                self.assertEqual((back['id'], back['revision']), (msg['id'], msg['revision']))
        self.rows[0]['terminals'][0]['state'] = 'Working'
        self.assertEqual(self.poll(), [])
        self.rows[0]['terminals'][0]['state'] = 'Review'
        self.assertEqual([m['revision'] for m in self.poll()], [msg['revision']])

    def test_card_is_withdrawn_when_a_new_review_round_starts(self):
        self.rows[0]['reviewHistory'] = [dict(status='Passed', revision='r1')]
        with patch('workstream_review.current_revision', return_value='r1') as current:
            msg, = self.poll()
            for status in ('Reviewing', 'Changes requested'):
                self.rows[0]['reviewHistory'] = [dict(status=status, revision='r2'), dict(status='Passed', revision='r1')]
                self.assertEqual(self.poll(), [])
            # r2 passed, but the tree is no longer r2: the revisions differ, so the card stays withdrawn.
            self.rows[0]['reviewHistory'] = [dict(status='Passed', revision='r2')] + self.rows[0]['reviewHistory']
            current.return_value = 'r3'
            self.assertEqual(self.poll(), [])
            self.assertEqual(self.poll(), [])
            current.return_value = 'r2'
            back, = self.poll()
        self.assertEqual((back['id'], back['revision']), (msg['id'], msg['revision']))
        # git runs only for a Passed newest review: the first poll and the three polls after r2 passed.
        self.assertEqual(current.call_count, 4)

    def test_restored_card_rechecks_a_review_that_arrived_after_the_signal(self):
        msg, = self.poll()
        self.assertTrue(msg['text'].endswith('no Meridian review.'))
        with patch('workstream_review.current_revision', return_value='r0') as current:
            self.rows[0]['reviewHistory'] = [dict(status='Reviewing', revision='r1')]
            self.assertEqual(self.poll(), [])
            # Reviewer passed r1, but the tree is r0: the Reviewer gate still holds the card back.
            self.rows[0]['reviewHistory'] = [dict(status='Passed', revision='r1')]
            self.assertEqual(self.poll(), [])
            current.assert_called_with(self.bridge, 'w1')
            current.return_value = 'r1'
            back, = self.poll()
        # The restored card carries freshly computed text, never its old second line, at the same revision:
        # the app keys notifications on ready/<id>/<head>, and head abc already notified.
        self.assertEqual((back['id'], back['revision'], back['head']), (msg['id'], msg['revision'], 'abc'))
        self.assertEqual(back['text'], 'PR #12 is ready to merge. CI green, no conflicts, Reviewer passed.')
        self.assertEqual([b['label'] for b in back['buttons']], ['Merge', 'Open', 'Later'])

    def test_open_card_gets_fresh_text_when_a_review_passes_on_the_same_head(self):
        msg, = self.poll()
        self.rows[0]['reviewHistory'] = [dict(status='Passed', revision='r1')]
        with patch('workstream_review.current_revision', return_value='r1') as current:
            again, = self.poll()
            self.assertEqual(self.poll(), [again])
            self.assertEqual(current.call_count, 2)  # Every poll rechecks the tree against the review.
            # A new head that carries the reviewed tree (the fixture's head_tree stub says so) still gets a new
            # revision, so the app notifies once for it. A head without the reviewed tree is covered by
            # test_reviewed_tree_must_be_the_pull_request_heads.
            self.assertEqual(self.head_tree.side_effect(self.bridge, 'w1', 'def'), 'r1')
            newer, = self.poll(head='def')
        self.assertEqual(again['text'], 'PR #12 is ready to merge. CI green, no conflicts, Reviewer passed.')
        # Same head, same notification key ready/<id>/<head>: the text changes, the revision does not.
        self.assertEqual((again['id'], again['revision']), (msg['id'], msg['revision']))
        self.assertEqual((newer['id'], newer['head']), (msg['id'], 'def'))
        self.assertGreater(newer['revision'], msg['revision'])

    def test_same_head_text_refresh_keeps_the_head_the_app_notifies_on(self):
        # The app keys its notification on ready/<id>/<head>, read from manager-state; a text refresh keeps both.
        def card():
            return next(m for m in manager.state(self.bridge)['messages'] if m['kind'] == 'ready')
        self.poll()
        before = card()
        self.assertEqual((before['head'], before['pull'], before['text']),
                         ('abc', self.PR, 'PR #12 is ready to merge. CI green, no conflicts, no Meridian review.'))
        self.rows[0]['reviewHistory'] = [dict(status='Passed', revision='r1', awaitingDelivery=False)]
        with patch('workstream_review.current_revision', return_value='r1'):
            self.poll()
            after = card()
            self.assertEqual((after['id'], after['head']), (before['id'], 'abc'))
            self.assertEqual(after['text'], 'PR #12 is ready to merge. CI green, no conflicts, Reviewer passed.')
            self.poll(head='def')
        self.assertEqual((card()['id'], card()['head']), (before['id'], 'def'))  # A push names a new head.

    def test_card_hidden_with_later_is_not_restored(self):
        msg, = self.poll()
        self.assertTrue(manager.message_action(self.bridge, msg['id'], msg['revision'], 'later', 2))
        self.assertEqual(self.poll(failed=1), [])
        self.assertEqual(self.poll(), [])

    def test_withdrawal_only_touches_its_own_pull_request(self):
        other = 'https://github.com/o/r/pull/13'
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr'), dict(url=other, kind='pr')]
        manager.pull_messages(self.bridge, {self.PR: self.READY, other: dict(self.READY, failed=1)})
        self.assertEqual([m['pull'] for m in self.messages()], [self.PR])
        manager.pull_messages(self.bridge, {self.PR: self.READY, other: dict(self.READY, failed=1)})
        self.assertEqual([m['pull'] for m in self.messages()], [self.PR])

    def test_two_ready_pull_requests_in_one_stream_lose_no_signal(self):
        """A stream holds one ready card. A second ready PR waits unsignalled and posts once the first comes down."""
        other = 'https://github.com/o/r/pull/13'
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr'), dict(url=other, kind='pr')]
        both = {self.PR: self.READY, other: dict(self.READY, head='fff')}
        manager.pull_messages(self.bridge, both)
        first, = self.messages()
        self.assertEqual((first['pull'], first['head']), (self.PR, 'abc'))
        self.assertEqual(self.setting('pr_ready:w1:' + self.PR), 'abc')
        self.assertIsNone(self.setting('pr_ready:w1:' + other))  # Not shown, so not signalled.
        manager.pull_messages(self.bridge, both)
        self.assertEqual(self.messages(), [first])
        # The shown PR stops being ready: the waiting one takes the card, with a new head to notify on.
        manager.pull_messages(self.bridge, {self.PR: dict(self.READY, failed=1), other: both[other]})
        second, = self.messages()
        self.assertEqual((second['pull'], second['head']), (other, 'fff'))
        self.assertEqual(self.setting('pr_ready:w1:' + other), 'fff')
        # The other way round: a waiting PR that stops being ready leaves the shown card up.
        manager.pull_messages(self.bridge, {self.PR: dict(self.READY, failed=1), other: both[other]})
        self.assertEqual(self.messages(), [second])

    def test_later_on_the_shown_card_releases_the_waiting_pull_request(self):
        other = 'https://github.com/o/r/pull/13'
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr'), dict(url=other, kind='pr')]
        both = {self.PR: self.READY, other: dict(self.READY, head='fff')}
        manager.pull_messages(self.bridge, both)
        first, = self.messages()
        self.assertTrue(manager.message_action(self.bridge, first['id'], first['revision'], 'later', 2))
        self.assertEqual(self.messages(), [])
        manager.pull_messages(self.bridge, both)
        second, = self.messages()
        self.assertEqual((second['pull'], second['head']), (other, 'fff'))
        self.assertGreater(second['revision'], first['revision'])

    def test_a_displaced_pull_request_gets_its_card_back(self):
        """A is withdrawn for one poll, B takes the stream's card; A, ready again on the same head, returns
        once B's card comes down, whether B goes red or the owner presses Later on it."""
        other = 'https://github.com/o/r/pull/13'
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr'), dict(url=other, kind='pr')]
        b_ready = dict(self.READY, head='fff')
        headless = {k: v for k, v in self.READY.items() if k != 'head'}
        for release, a_ready in (('red', self.READY), ('later', self.READY), ('red', headless), ('later', headless)):
            with self.subTest(release=release, head=a_ready.get('head')):
                with self.db() as db:
                    db.execute('DELETE FROM manager_messages')
                    db.execute("DELETE FROM manager_settings WHERE key LIKE 'pr_%'")
                manager.pull_messages(self.bridge, {self.PR: a_ready, other: b_ready})
                a, = self.messages()
                self.assertEqual(a['pull'], self.PR)
                manager.pull_messages(self.bridge, {other: b_ready})  # A's lookup failed this poll.
                b, = self.messages()
                self.assertEqual((b['pull'], b['head']), (other, 'fff'))
                manager.pull_messages(self.bridge, {self.PR: a_ready, other: b_ready})
                self.assertEqual(self.messages(), [b])  # B holds the card; A waits.
                if release == 'red':
                    manager.pull_messages(self.bridge, {self.PR: a_ready, other: dict(b_ready, failed=1)})
                else:
                    self.assertTrue(manager.message_action(self.bridge, b['id'], b['revision'], 'later', 2))
                    manager.pull_messages(self.bridge, {self.PR: a_ready, other: b_ready})
                back, = self.messages()
                self.assertEqual((back['pull'], back['head']), (self.PR, a_ready.get('head', '')))
                self.assertEqual(back['id'], a['id'])
                # Same PR and head as before: with a head, the app's notification key is one it already presented.
                self.assertEqual((back['pull'], back['head']), (a['pull'], a['head']))

    def test_unlinking_the_shown_pull_request_releases_the_waiting_one(self):
        other = 'https://github.com/o/r/pull/13'
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr'), dict(url=other, kind='pr')]
        both = {self.PR: self.READY, other: dict(self.READY, head='fff')}
        manager.pull_messages(self.bridge, both)
        first, = self.messages()
        self.assertEqual(first['pull'], self.PR)
        self.rows[0]['links'] = [dict(url=other, kind='pr')]
        manager.pull_messages(self.bridge, {other: both[other]})
        second, = self.messages()
        self.assertEqual((second['pull'], second['head']), (other, 'fff'))

    def test_two_pull_requests_on_one_commit_each_get_a_card(self):
        other = 'https://github.com/o/r/pull/13'
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr'), dict(url=other, kind='pr')]
        both = {self.PR: self.READY, other: self.READY}  # Same head 'abc', e.g. two base branches.
        manager.pull_messages(self.bridge, both)
        first, = self.messages()
        self.assertTrue(manager.message_action(self.bridge, first['id'], first['revision'], 'later', 2))
        manager.pull_messages(self.bridge, both)
        second, = self.messages()
        self.assertEqual((second['pull'], second['head']), (other, 'abc'))
        self.assertNotEqual((second['pull'], second['head']), (first['pull'], first['head']))

    def test_a_waiting_pull_request_going_unready_leaves_the_shown_card(self):
        other = 'https://github.com/o/r/pull/13'
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr'), dict(url=other, kind='pr')]
        manager.pull_messages(self.bridge, {self.PR: self.READY, other: dict(self.READY, head='fff')})
        first, = self.messages()
        manager.pull_messages(self.bridge, {self.PR: self.READY, other: dict(self.READY, head='fff', failed=1)})
        self.assertEqual(self.messages(), [first])
        self.assertIsNone(self.setting('pr_ready:w1:' + other))

    def pause(self, value):
        with self.db() as db:
            store.set_setting(db, 'paused', value)

    def test_paused_manager_still_withdraws_but_posts_and_restores_nothing(self):
        msg, = self.poll()
        self.pause('1')
        self.assertEqual([m['id'] for m in self.poll()], [msg['id']])
        self.assertEqual(self.poll(failed=1), [])
        self.assertEqual(self.poll(), [])  # Paused: no restore.
        self.pause('0')
        self.assertEqual([m['revision'] for m in self.poll()], [msg['revision']])
        self.pause('1')
        self.assertEqual(self.poll(head='def'), [])  # A push while paused takes the old head's card down.
        self.assertEqual(self.poll(head='def'), [])
        self.pause('0')
        again, = self.poll(head='def')
        self.assertGreater(again['revision'], msg['revision'])

    def test_withdrawn_card_is_not_the_owners_later_and_has_no_live_merge(self):
        msg, = self.poll()
        self.assertEqual(self.poll(head='def', finished=1), [])
        with self.db() as db:
            self.assertEqual(store.messages(db, hidden=True), [])  # The sweep reads these as "Owner said Later".
        self.assertFalse(manager.message_action(self.bridge, msg['id'], msg['revision'], 'tell', 0))
        self.assertEqual(self.run.call_args_list, [])

    def test_card_is_withdrawn_when_its_pull_request_has_no_details(self):
        import workstream_links
        msg, = self.poll()
        # A failed gh call (non-zero exit, timeout, no network) makes command_output return '', which
        # pull_details drops, so the bridge's pulls action hands pull_messages no entry for this URL.
        with patch.object(workstream_links, 'command_output', return_value='') as gh:
            found = workstream_links.pull_details([self.PR])
        self.assertEqual(found, {})
        self.assertEqual(gh.call_args.args[0][:3], ['gh', 'pr', 'view'])
        manager.pull_messages(self.bridge, found)
        self.assertEqual(self.messages(), [])
        self.assertFalse(manager.message_action(self.bridge, msg['id'], msg['revision'], 'tell', 0))
        self.assertEqual(self.run.call_args_list, [])
        back, = self.poll()
        self.assertEqual((back['id'], back['revision'], back['head']), (msg['id'], msg['revision'], 'abc'))

    def legacy(self, text, value=None, label='Merge'):
        """A 'next' card posted through accept_messages, as the old CI-only path did, with a Merge button."""
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr')]
        with self.db() as db:
            buttons = [dict(label=label, action='tell', terminal='t1', value=value or manager.MERGE_PROMPT + self.PR),
                       dict(label='Open', action='open', terminal='', value=self.PR),
                       dict(label='Later', action='later', terminal='', value='')]
            manager.accept_messages(db, {'messages': [dict(stream='w1', terminal='t1', kind='next', text=text,
                                                           buttons=buttons, newSubject=True)]}, self.rows, 'sweep')
            return store.messages(db)[0]

    def test_migration_deletes_legacy_merge_cards_on_the_first_poll_without_details(self):
        old = self.legacy('PR #12 checks passed. Merge it?')
        self.assertEqual(old['kind'], 'next')
        self.assertIsNone(self.setting('ready_migrated'))
        manager.pull_messages(self.bridge, {})  # No lookup results at all.
        self.assertEqual(self.messages(), [])
        with self.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM manager_messages').fetchone(), (0,))
        self.assertFalse(manager.message_action(self.bridge, old['id'], old['revision'], 'tell', 0))
        self.assertEqual(self.run.call_args_list, [])
        self.assertEqual(self.setting('ready_migrated'), '1')

    def test_migration_keeps_next_cards_without_a_merge_prompt(self):
        # A tell without MERGE_PROMPT, or MERGE_PROMPT on a button not labelled Merge, is not the old card.
        for changes in (dict(value='Ship it after the release notes'), dict(label='Ship')):
            with self.subTest(**changes):
                with self.db() as db:
                    db.execute('DELETE FROM manager_messages')
                    db.execute("DELETE FROM manager_settings WHERE key='ready_migrated'")
                kept = self.legacy('Tests pass. Ship it?', **changes)
                manager.pull_messages(self.bridge, {})
                self.assertEqual(self.messages(), [kept])
                self.assertEqual(self.setting('ready_migrated'), '1')

    def test_migration_runs_once(self):
        manager.pull_messages(self.bridge, {})
        self.assertEqual(self.setting('ready_migrated'), '1')
        late = self.legacy('PR #12 checks passed. Merge it?')  # A Merge-prompt next card after the migration.
        manager.pull_messages(self.bridge, {})
        self.assertEqual(self.messages(), [late])

    def test_ready_pull_request_posts_once_after_the_migration(self):
        self.legacy('PR #12 checks passed. Merge it?')
        with self.db() as db:
            store.set_setting(db, 'pr_green:w1:' + self.PR, '1')  # The old CI-only path had fired for this PR.
        msg, = self.poll()
        self.assertEqual((msg['kind'], msg['head']), ('ready', 'abc'))
        self.assertEqual(self.poll(), [msg])

    def test_without_head_keeps_transition_rule(self):
        green = dict(self.READY)
        del green['head']
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr')]
        manager.pull_messages(self.bridge, {self.PR: dict(green, finished=1)})
        self.assertEqual(self.messages(), [])
        manager.pull_messages(self.bridge, {self.PR: green})
        msg = self.messages()[0]
        self.assertEqual(msg['text'], 'PR #12 is ready to merge. CI green, no conflicts, no Meridian review.')
        manager.message_action(self.bridge, msg['id'], msg['revision'], 'later', 2)
        manager.pull_messages(self.bridge, {self.PR: green})
        self.assertEqual(self.messages(), [])
        manager.pull_messages(self.bridge, {self.PR: dict(green, finished=1)})
        manager.pull_messages(self.bridge, {self.PR: green})
        self.assertEqual(len(self.messages()), 1)

    def test_only_pull_messages_may_post_ready_cards(self):
        # A model reply (sweep, chat or stop) cannot skip the merge gates by naming the kind.
        for trigger in ('stop', 'sweep', 'chat'):
            with self.subTest(trigger=trigger):
                self.assertEqual(self.accept(self.item(kind='ready'), trigger=trigger), [])
        # Only the internal gated argument, which pull_messages alone passes, admits them; it admits nothing else.
        self.assertEqual(self.accept(self.item(kind='next'), gated=True), [])
        self.assertEqual([m['kind'] for m in self.accept(self.item(kind='ready'), gated=True)], ['ready'])

    def test_pull_messages_posts_through_the_gated_path(self):
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr')]
        with patch.object(manager, 'accept_messages') as accept:
            manager.pull_messages(self.bridge, {self.PR: self.READY})
        self.assertEqual(accept.call_args.kwargs, {'gated': True})
        self.assertEqual(accept.call_args.args[3], 'sweep')

    def test_sweep_reply_with_ready_kind_is_dropped(self):
        self.rows[0]['links'] = [dict(url=self.PR, kind='pr')]
        reply = {'messages': [self.item(kind='ready', text='PR #12 is ready to merge. CI green, no conflicts, Reviewer passed.')]}
        with self.db() as db:
            manager.accept_messages(db, reply, self.rows, 'sweep')
        self.assertEqual(self.messages(), [])

    def test_hourly_sweep_does_not_run_while_paused_or_all_done(self):
        with self.db() as db:
            store.set_setting(db, 'sweep_time', str(time.time() - 3601))
        self.assertTrue(manager.state(self.bridge)['sweepDue'])
        self.rows[0]['state'] = 'Done'
        self.assertFalse(manager.state(self.bridge)['sweepDue'])
        self.rows[0]['state'] = 'Working'
        with self.db() as db:
            store.set_setting(db, 'paused', '1')
        self.assertFalse(manager.state(self.bridge)['sweepDue'])

    def test_completed_stream_messages_do_not_leave_an_unread_badge(self):
        self.accept(self.item())
        self.assertEqual(manager.state(self.bridge)['unread'], 1)
        self.rows[0]['state'] = 'Done'
        state = manager.state(self.bridge)
        self.assertEqual(state['messages'], [])
        self.assertEqual(state['unread'], 0)
