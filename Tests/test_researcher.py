"""Read-only Researcher question workstreams."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_workstream_terminals as fixture

streams = fixture.streams
MARKER = '<!-- meridian-review {"request":"Answer the question","evidence":"Read the code"} -->'


class QuestionCreationTests(unittest.TestCase):
    """A real Git repository and a fake Beads tracker."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / 'source repo'
        (self.repo / 'app').mkdir(parents=True)
        self.home = self.root / 'app home'
        self.home.mkdir()
        self.created = []
        self.git('init', '-b', 'main')
        (self.repo / 'app' / 'file.txt').write_text('committed\n')
        self.git('add', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false',
                 'commit', '-m', 'Initial')
        for p in [patch.object(streams, 'ROOT', self.home), patch.object(streams, 'bd', side_effect=self.bd)]:
            p.start()
            self.addCleanup(p.stop)

    def git(self, *args, cwd=None):
        return subprocess.run(['git', '-C', str(cwd or self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def bd(self, *args):
        if args[0] == 'create':
            key = 'mx-created-' + str(len(self.created))
            self.created.append(dict(id=key, title=args[args.index('--title') + 1], status='open',
                                     metadata=json.loads(args[args.index('--metadata') + 1]),
                                     description=args[args.index('--description') + 1] if '--description' in args else ''))
            return key
        if args[0] == 'show':
            return json.dumps([next(i for i in self.created if i['id'] == args[1])])
        return json.dumps(self.created)

    def test_question_stream_has_no_worktree_and_records_repository(self):
        streams.create_stream('', str(self.repo / 'app'), '', 'claude', kind='question')
        meta = self.created[0]['metadata']
        self.assertEqual(meta['kind'], 'question')
        self.assertEqual(meta['folder'], str(self.repo / 'app'))
        self.assertEqual(meta['repository'], str(self.repo))
        for field in ('worktreeRoot', 'worktreeBranch', 'worktreeBase'):
            self.assertNotIn(field, meta)
        self.assertFalse((self.home / 'worktrees').exists())
        self.assertEqual(len(self.git('worktree', 'list').splitlines()), 1)
        self.assertEqual(self.git('branch', '--format=%(refname:short)'), 'main')
        with streams.database() as db:
            self.assertTrue(streams.manager_store.is_question(db, self.created[0]['id']))

    def test_question_in_a_plain_folder_has_no_repository(self):
        plain = self.root / 'notes'
        plain.mkdir()
        streams.create_stream('', str(plain), '', 'codex', kind='question')
        meta = self.created[0]['metadata']
        self.assertEqual(meta['kind'], 'question')
        self.assertNotIn('repository', meta)

    def test_question_project_key_matches_repository_streams(self):
        streams.create_stream('', str(self.repo / 'app'), '', 'claude', kind='question')
        streams.create_stream('', str(self.repo), '', 'claude')
        question, build = (i['metadata'] for i in self.created)
        self.assertIn('worktreeRoot', build)
        self.assertEqual(streams.manager_store.project_key(question), streams.manager_store.project_key(build))

    def create(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            streams.main('create', *args)
        return out.getvalue().strip()

    def test_create_action_question_flag(self):
        key = self.create('', str(self.repo), '', 'codex', '--question', '--brief', 'Where is the cache?')
        issue = self.created[0]
        self.assertEqual(key, issue['id'])
        self.assertEqual(issue['metadata']['kind'], 'question')
        self.assertEqual(issue['metadata']['provider'], 'codex')
        self.assertEqual(issue['description'], 'Where is the cache?')
        self.assertNotIn('worktreeRoot', issue['metadata'])

    def test_question_without_agent_uses_the_default_question_agent(self):
        streams.researcher_settings(dict(question_provider='codex'))
        self.create('Cache', str(self.repo), '', '', '--question')
        self.assertEqual(self.created[0]['metadata']['provider'], 'codex')
        self.create('Build', str(self.repo), '')
        self.assertEqual(self.created[1]['metadata']['provider'], 'claude')

    def test_researcher_settings_action(self):
        out = io.StringIO()
        with patch.object(streams.sys, 'stdin', io.StringIO('{"question_provider":"codex"}')), \
             contextlib.redirect_stdout(out):
            streams.main('researcher-settings')
        self.assertEqual(json.loads(out.getvalue())['question_provider'], 'codex')
        out = io.StringIO()
        with patch.object(streams.sys, 'stdin', io.StringIO('')), contextlib.redirect_stdout(out):
            streams.main('researcher-settings')
        self.assertEqual(json.loads(out.getvalue()),
                         dict(question_provider='codex', researcher_prompt=streams.RESEARCHER_GUIDE))

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            streams.create_stream('', str(self.repo), '', 'claude', kind='other')
        self.assertEqual(self.created, [])


class QuestionStreamTests(unittest.TestCase):
    """The bridge fixture with a question stream as its parent."""

    def setUp(self):
        self.env = fixture.WorkstreamTerminalsTests()
        self.env.setUp()
        self.addCleanup(self.env.doCleanups)
        self.env.parent['metadata']['kind'] = 'question'
        self.stream = self.env.parent['id']
        self.owner = self.env.register(self.stream, 'claude', 'Review', 'Answer', 'sid')
        # The list refresh records which streams are questions, as launch and creation do.
        streams.streams()

    def test_agent_context_question_uses_researcher_guide(self):
        project = streams.manager_store.project_key(self.env.parent['metadata'])
        streams.manager_store.save_rule(self.env.root, project, 'Cite the file for every claim.')
        with streams.database() as db:
            streams.manager_store.set_setting(db, 'researcher_prompt', 'Answer like a librarian.')
        for event in ('SessionStart', 'UserPromptSubmit'):
            context = streams.agent_context(self.owner, event)
            self.assertIn('Answer like a librarian.', context)
            self.assertIn('Cite the file for every claim.', context)
            self.assertNotIn(streams.workstream_review.HANDOFF_GUIDE.strip(), context)
            self.assertNotIn('Use Beads proactively', context)
            self.assertNotIn('bd create', context)

    def test_agent_context_uses_default_guide(self):
        self.assertIn(streams.RESEARCHER_GUIDE, streams.agent_context(self.owner, 'UserPromptSubmit'))

    def test_question_handoff_never_dispatches_review(self):
        state, detail = streams.capture_handoff(self.owner, 'sid', 'The answer is in src.\n' + MARKER)
        self.assertEqual((state, detail), ('Review', 'The answer is in src.'))
        with self.assertRaises(ValueError):
            streams.workstream_review.handoff(streams, self.owner, dict(request='r', evidence='e', files=['x']))
        with streams.database() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM workstream_reviews').fetchone()[0], 0)

    def test_add_terminal_refused_for_question(self):
        for provider in streams.PROVIDERS:
            with self.subTest(provider=provider), patch.object(streams, 'launch') as launch:
                with self.assertRaises(ValueError):
                    streams.add_terminal(self.stream, provider)
                launch.assert_not_called()
        with streams.database() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM workstream_terminals WHERE stream=?',
                                        (self.stream,)).fetchone()[0], 1)

    def test_exited_agent_never_becomes_a_shell(self):
        with patch.object(streams.subprocess, 'run') as run, patch.object(streams.signal, 'signal'):
            streams.run_terminal(self.owner, ['claude'])
        self.assertEqual(run.call_count, 1)
        with streams.database() as db:
            self.assertEqual(db.execute('SELECT provider FROM workstream_terminals WHERE id=?', (self.owner,)).fetchone()[0],
                             'claude')
            # Left offline, not closed, so Start terminal resumes the Researcher.
            self.assertIsNone(db.execute('SELECT 1 FROM closed_terminals WHERE id=?', (self.owner,)).fetchone())
        with patch.object(streams, 'launch') as launch:
            streams.terminal_exited(self.owner)
        launch.assert_not_called()

    def test_closing_a_question_terminal_keeps_it_restartable(self):
        streams.close_terminal(self.owner)
        with streams.database() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM closed_terminals WHERE id=?', (self.owner,)).fetchone())

    def test_list_reports_question_kind(self):
        self.assertEqual(streams.streams()[0]['kind'], 'question')

    def test_researcher_settings_defaults_and_save(self):
        self.assertEqual(streams.researcher_settings(),
                         dict(question_provider='claude', researcher_prompt=streams.RESEARCHER_GUIDE))
        saved = streams.researcher_settings(dict(question_provider='codex', researcher_prompt='Be brief.'))
        self.assertEqual(saved, dict(question_provider='codex', researcher_prompt='Be brief.'))
        self.assertEqual(streams.researcher_settings()['question_provider'], 'codex')
        # An empty prompt restores the default.
        self.assertEqual(streams.researcher_settings(dict(researcher_prompt=' '))['researcher_prompt'],
                         streams.RESEARCHER_GUIDE)
        with self.assertRaises(ValueError):
            streams.researcher_settings(dict(question_provider='shell'))


class BuildStreamTests(unittest.TestCase):
    """The question rules apply only to question streams."""

    def setUp(self):
        self.env = fixture.WorkstreamTerminalsTests()
        self.env.setUp()
        self.addCleanup(self.env.doCleanups)
        self.stream = self.env.parent['id']
        self.owner = self.env.register(self.stream, 'claude', 'Review', 'Answer', 'sid')
        streams.streams()

    def test_build_stream_keeps_its_guide_and_terminals(self):
        context = streams.agent_context(self.owner, 'UserPromptSubmit')
        self.assertIn('Use Beads proactively', context)
        self.assertIn(streams.workstream_review.HANDOFF_GUIDE.strip(), context)
        self.assertEqual(streams.streams()[0]['kind'], 'build')
        with patch.object(streams, 'launch'):
            self.assertTrue(streams.add_terminal(self.stream, 'shell').startswith('term-'))


if __name__ == '__main__':
    unittest.main()
