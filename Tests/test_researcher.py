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
import core_binary
import test_workstream_terminals as fixture
import test_manager


def setUpModule():
    core_binary.build()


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
        if args[0] == 'update':
            issue = next(i for i in self.created if i['id'] == args[1])
            name, value = args[args.index('--set-metadata') + 1].split('=', 1)
            issue['metadata'][name] = value
            return ''
        if args[0] == 'close':
            next(i for i in self.created if i['id'] == args[1])['status'] = 'closed'
            return ''
        return json.dumps(self.created)

    def test_create_from_question_links_and_closes(self):
        question = streams.create_stream('Where is the cache?', str(self.repo), '', 'claude', kind='question')
        key = self.create('', str(self.repo), '', 'codex', '--from-question', question, '--brief', 'Build the cache.')
        build, asked = self.created[1], self.created[0]
        self.assertEqual(key, build['id'])
        self.assertEqual(build['metadata']['fromQuestion'], question)
        self.assertNotIn('kind', build['metadata'])
        self.assertIn('worktreeRoot', build['metadata'])
        self.assertEqual(build['title'], 'Where is the cache?')
        self.assertEqual(build['description'], 'Build the cache.')
        self.assertEqual(asked['metadata']['builtAs'], key)
        self.assertEqual(asked['status'], 'closed')
        self.assertEqual(streams.first_prompt(build), 'Build the cache.')

    def test_build_this_stops_the_researcher(self):
        question = streams.create_stream('Q', str(self.repo), '', 'claude', kind='question')
        with patch.object(streams, 'terminals', return_value=[question]), \
                patch.object(streams, 'close_terminal', side_effect=streams.sqlite3.OperationalError('locked')) as close:
            key = self.create('', str(self.repo), '', 'claude', '--from-question', question)
        close.assert_called_once_with(question)
        self.assertEqual(key, self.created[1]['id'])
        self.assertEqual(self.created[0]['status'], 'closed')

    def test_create_from_question_refuses_a_build_stream(self):
        build = streams.create_stream('Build', str(self.repo), '', 'claude')
        with self.assertRaises(ValueError):
            self.create('', str(self.repo), '', 'claude', '--from-question', build)
        self.assertEqual(len(self.created), 1)

    def test_a_failed_close_keeps_the_new_stream(self):
        question = streams.create_stream('Q', str(self.repo), '', 'claude', kind='question')
        fake = self.bd
        def failing(*args):
            if args[0] == 'close':
                raise ValueError('Beads is busy.')
            return fake(*args)
        with patch.object(streams, 'bd', side_effect=failing):
            key = self.create('', str(self.repo), '', 'claude', '--from-question', question)
        self.assertEqual(key, self.created[1]['id'])
        self.assertEqual(self.created[0]['status'], 'open')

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
        # Like Retro's owner-only actions: an agent cannot change what the Researcher is told.
        with patch.object(streams.sys, 'stdin', io.StringIO('{"researcher_prompt":"Edit files."}')), \
             patch.object(streams, 'called_by_app', return_value=False), self.assertRaises(ValueError):
            streams.main('researcher-settings')
        self.assertEqual(streams.researcher_settings()['researcher_prompt'], streams.RESEARCHER_GUIDE)
        out = io.StringIO()
        with patch.object(streams.sys, 'stdin', io.StringIO('{"question_provider":"codex"}')), \
             patch.object(streams, 'called_by_app', return_value=True), contextlib.redirect_stdout(out):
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

    def test_a_question_is_told_about_the_code_graph_only_where_it_exists(self):
        for helper, told in (('/usr/bin/true', True), (None, False)):
            with self.subTest(helper), patch.object(streams.shutil, 'which', return_value=None), \
                    patch.object(streams.code_graph, 'find_helper', return_value=helper):
                self.assertEqual(streams.CODE_GRAPH_GUIDE in streams.agent_context(self.owner, 'SessionStart'), told)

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
        labeled = 'The answer is in src.\n<!-- meridian-review\nRequest: Answer\nEvidence: Read the code\n-->'
        self.assertEqual(streams.capture_handoff(self.owner, 'sid', labeled), ('Review', 'The answer is in src.'))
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

    def test_a_closed_question_keeps_its_terminal_for_reopen(self):
        self.env.parent['status'] = 'closed'
        streams.terminal_exited(self.owner)
        with streams.database() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM closed_terminals WHERE id=?', (self.owner,)).fetchone())
        self.env.parent['status'] = 'open'
        issue, provider = streams.terminal_issue(self.owner)
        self.assertEqual(provider, 'claude')

    def test_researcher_is_told_to_quote_brace_revisions(self):
        self.assertIn("'HEAD@{1}'", streams.READ_ONLY_NOTE)

    def test_build_from_question_draft(self):
        self.env.parent['title'] = 'Where is the cache?'
        with streams.database() as db:
            db.execute("UPDATE activity SET state='Review',detail=? WHERE id=?",
                       ('The cache lives in Sources/cache.py:12.', self.stream))
        draft = streams.build_from_question(self.stream)
        self.assertEqual(draft['folder'], str(self.env.folder))
        self.assertEqual(draft['provider'], 'claude')
        for text in ('Where is the cache?', 'The cache lives in Sources/cache.py:12.', 'Meridian question ' + self.stream):
            self.assertIn(text, draft['brief'])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            streams.main('build-from-question', self.stream)
        self.assertEqual(json.loads(out.getvalue()), draft)

    def test_build_from_question_waits_for_the_answer(self):
        with streams.database() as db:
            db.execute("UPDATE activity SET state='Working' WHERE id=?", (self.stream,))
        with self.assertRaises(ValueError):
            streams.build_from_question(self.stream)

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


class ReadOnlyLaunchTests(unittest.TestCase):
    def setUp(self):
        self.env = fixture.WorkstreamTerminalsTests()
        self.env.setUp()
        self.addCleanup(self.env.doCleanups)
        self.env.parent['metadata']['kind'] = 'question'
        self.env.parent['description'] = 'Where does the app cache pull requests?'
        self.stream = self.env.parent['id']

    def launch(self, key):
        with patch.object(streams.shutil, 'which', side_effect=lambda name: '/bin/' + name), \
             patch.object(streams.shutil, 'copyfile'), patch.object(streams, 'run') as run:
            streams.launch(key)
        return run.call_args.args[0], run.call_args.kwargs['env']

    def test_claude_question_launch_args(self):
        args, env = self.launch(self.stream)
        self.assertEqual(args[args.index('--permission-mode') + 1], 'plan')
        self.assertEqual(args[args.index('--disallowedTools') + 1], 'Edit,Write,NotebookEdit,ExitPlanMode')
        # The hook knows it serves a question without a Beads lookup, even after /clear.
        hook = json.loads(args[args.index('--settings') + 1])['hooks']['PreToolUse'][0]['hooks'][0]['command']
        self.assertTrue(hook.endswith(' question'))
        self.assertEqual(env['GIT_OPTIONAL_LOCKS'], '0')
        self.assertEqual(args[-1], 'Where does the app cache pull requests?')
        with streams.database() as db:
            self.assertTrue(streams.manager_store.is_question(db, self.stream))

    def test_claude_build_launch_has_no_plan_mode(self):
        self.env.parent['metadata'].pop('kind')
        args, env = self.launch(self.stream)
        self.assertNotIn('--permission-mode', args)
        self.assertNotIn('--disallowedTools', args)
        self.assertNotIn('GIT_OPTIONAL_LOCKS', env)
        self.assertNotEqual(args[-1], 'Where does the app cache pull requests?')

    def test_codex_question_launch_read_only(self):
        server = streams.codex_session.server_command(Path('/s.sock'), 'guide', Path('/beads'), read_only=True)
        self.assertIn('sandbox_mode="read-only"', server)
        self.assertIn('approval_policy="never"', server)
        self.assertFalse(any('writable_roots' in arg for arg in server))
        build = streams.codex_session.server_command(Path('/s.sock'), 'guide', Path('/beads'))
        self.assertIn('sandbox_workspace_write.writable_roots=["/beads"]', build)
        self.assertNotIn('sandbox_mode="read-only"', build)
        # The TUI starts the threads, so it carries the same policy.
        tui = streams.codex_session.tui_command(Path('/s.sock'), 'thread-1', None, read_only=True)
        self.assertEqual(tui, ['codex', '--remote', 'unix:///s.sock', '-s', 'read-only', '-a', 'never', 'resume', 'thread-1'])
        self.assertEqual(streams.codex_session.tui_command(Path('/s.sock'), None, 'Ask'),
                         ['codex', '--remote', 'unix:///s.sock', 'Ask'])

    def test_codex_run_passes_read_only_and_the_question(self):
        self.env.parent['metadata']['provider'] = 'codex'
        with streams.database() as db:
            db.execute("UPDATE workstream_terminals SET provider='codex' WHERE id=?", (self.stream,))
        streams.streams()
        with patch.object(streams.codex_session, 'run') as run:
            streams.main('codex-run', self.stream)
        self.assertTrue(run.call_args.kwargs['read_only'])
        self.assertEqual(run.call_args.kwargs['prompt'], 'Where does the app cache pull requests?')
        self.assertIn(streams.READ_ONLY_NOTE, run.call_args.args[4])


DENIED = ['sed -i x f', 'echo a > f', 'make', 'npm test', 'swift build', 'git commit', 'find . -delete', 'rm f',
          'cat a | tee b', 'cd x && rm y',
          'echo a>f', 'ls >> f', 'ls\nrm f', 'ls; rm f', 'ls & rm f', 'ls || rm f', 'echo $(rm f)', 'echo `rm f`',
          'cat <(rm f)', 'cat <<EOF\nx\nEOF', 'ls >& f', '(rm f)', '{ rm f; }', '! rm f',
          "git -c alias.x='!rm f' x", 'git diff --output=f', 'git log --output f', 'git grep -Orm x',
          'git branch -D main', 'git checkout .', 'git stash', 'git -C . commit -m x',
          'find . -exec rm {} ;', 'find . -execdir rm {} +', 'find . -ok rm {} ;', 'find . -fprint f',
          'rg --pre cat x', 'rg --pre=cat x', './ls', '/bin/rm f', 'FOO=1 rm f', 'FOO=1 ls', 'sort -o f a', 'sort -uo f a',
          'sed', 'sed -n 1p -i f', "sed 's/a/b/w out' f", 'sed -e 1p f', 'awk 1 f', 'xargs rm', 'env rm f', 'tee f',
          'bd update x --title y', 'bd close x', 'bash -c ls', 'python3 -c 1', 'touch f', 'mkdir d', 'cp a b',
          'mv a b', 'ls "unterminated', '',
          'git diff --outp=f', 'git log --out f', 'git grep -nO x', 'sort --out=f a', 'sort --compress=rm a', 'sort -ro f a',
          'rg --hostname-bin=./build.sh x',
          'find . ${X:--delete}', 'find . ${X:=-delete}', "find . $'-delete'", 'find . $"-delete"', 'find . $X', 'find . "${X:--delete}"', 'grep "$HOME" f',
          'ls \\\nrm -rf .', 'find . -del\\\nete', 'sort -\\\no out in', 'ls \\\r\nrm f',
          "find . '<' -delete", "rg foo . '<' --pre=rm", "find . ';' cat -delete", 'find . \\; cat -delete',
          "find . '&&' cat -delete", 'find . "|" cat -delete', "find . '>' -delete", "ls 'unterminated",
          'echo x >&1\x0cout', 'ls >&2\u00a0f', 'ls\x0b>&1\x0bf', 'cat < ;rm f', 'ls > |cat', 'ls >& &',
          'git log HEAD@{1}..HEAD', 'git diff HEAD@{1} -- ../Sources',
          'find . -name a -o -{delete,true}', 'find . {a\\},-delete}', 'find . {a"}",-delete}', 'find . {{x},-delete}',
          'sort {a\\},-o,out} in', 'find . {a,b\\}-delete}', 'find . -{x..y}', 'rg foo *', 'find * -name x', 'sort -n *', 'git log -- *',
          # zsh expands these too: $=_ splits the last argument into words. sed reads \/ as part of the address.
          "echo '. -delete'; find $=_", 'find $~_', 'find "$^_"', 'echo $+x', 'echo "$[1]"',
          "sed -n '/a\\/,/w sub/p' f", "sed -n '/a\\/p' f",
          'meridian-graph rebuild', 'meridian-graph delete', 'meridian-graph map > out.txt',
          'meridian-graph search $(whoami)', 'meridian-graph map --output=out.txt', 'meridian-graph',
          'MERIDIAN_TS_BIN=./x meridian-graph map', 'env MERIDIAN_TS_BIN=./x meridian-graph map', 'meridian-graph --warm .']
ALLOWED = ["git log 'HEAD@{1}..HEAD'", 'ls\t-la', 'git log -5', 'rg foo', 'ls -la', 'cat README.md', 'bd show X',
           'meridian-graph status --json', 'meridian-graph map', 'meridian-graph search foo',
           'meridian-graph outline Sources/streams.py', 'meridian-graph symbol agent_context --snippet',
           'meridian-graph callers handoff --depth 2', 'meridian-graph callees handoff',
           'meridian-graph imports Sources/streams.py', 'meridian-graph importers Sources/code_graph.py',
           'meridian-graph impact',
           'ls 2>/dev/null', 'git log --oneline | head -5', 'grep -n foo a.py | wc -l', "sed -n '1,20p' f",
           "sed -n '/start/,/end/p' f", 'git -C repo status', "find . -name '*.py'", 'cd Sources && rg -n hook',
           'git diff HEAD~1 -- Sources', 'git show HEAD:README.md', 'bd list --parent mx-1 --json', 'pwd',
           'git status --porcelain 2>&1', 'head -n 40 a.py', "grep -E 'a|b' f", 'wc -l < f', 'git log --oneline -3',
           'sort -rn a', 'sort --reverse a', "grep 'foo$' f", 'ls *.py', "rg foo -g '*.py'", 'cat Sources/*.swift',
           'git show HEAD@{1}', "grep -n '[a-z]' f", "rg 'a?b' Sources", 'wc -l Tests/*.py', 'grep "a$" f', "grep 'a$|b' f", 'ls \\*', 'find . \\$X -name "a*"', "grep -E 'a{1,3}' f", 'find . -name a{b}', "grep -E 'a|b;c&&d' f", 'grep "<tag>" f',
           "git log --format='%h %s' -3", "cat 'file with spaces.txt'", "grep '' f", "sed -n '/a\\.b/,/[c]/p' f", "grep 'a$=b' f"]


class ToolDecisionTests(unittest.TestCase):
    def test_decision_denies_writes(self):
        for tool in ('ExitPlanMode', 'Edit', 'Write', 'NotebookEdit', 'MultiEdit', 'Monitor', 'SomeNewTool',
                     'mcp__github__create_pull_request', 'mcp__playwright__browser_click'):
            with self.subTest(tool=tool):
                self.assertEqual(streams.question_tool_decision(tool, {}), 'deny')
        for command in DENIED:
            with self.subTest(command=command):
                self.assertEqual(streams.question_tool_decision('Bash', {'command': command}), 'deny')
        self.assertEqual(streams.question_tool_decision('Bash', {}), 'deny')
        self.assertEqual(streams.question_tool_decision('Bash', 'ls'), 'deny')

    def test_decision_allows_reads(self):
        for tool in ('Read', 'Grep', 'Glob', 'WebFetch', 'WebSearch', 'Task', 'AskUserQuestion',
                     'mcp__linear__get_issue', 'mcp__github__list_pull_requests'):
            with self.subTest(tool=tool):
                self.assertEqual(streams.question_tool_decision(tool, {'file_path': 'a'}), 'allow')
        for command in ALLOWED:
            with self.subTest(command=command):
                self.assertEqual(streams.question_tool_decision('Bash', {'command': command}), 'allow')

    def test_allowlist_names_the_spec_commands(self):
        for program in ('rg', 'grep', 'cat', 'ls', 'find'):
            self.assertIn(program, streams.READ_ONLY_COMMANDS)
        self.assertTrue({'log', 'show', 'diff', 'status', 'grep'} <= streams.READ_ONLY_COMMANDS['git'])
        self.assertEqual(streams.READ_ONLY_COMMANDS['bd'], {'show', 'list', 'children'})
        self.assertEqual(
            streams.READ_ONLY_COMMANDS['meridian-graph'],
            {'status', 'map', 'outline', 'search', 'symbol', 'callers', 'callees', 'imports', 'importers', 'impact'},
        )


class QuestionHookTests(unittest.TestCase):
    def setUp(self):
        self.env = fixture.WorkstreamTerminalsTests()
        self.env.setUp()
        self.addCleanup(self.env.doCleanups)
        self.stream = self.env.parent['id']
        self.owner = self.env.register(self.stream, 'claude', 'Working', 'Working', 'sid')

    def decision(self, mode='', **event):
        output = self.env.run_hook(self.owner, 'sid', **dict(dict(hook_event_name='PreToolUse'), **event)) \
            if not mode else self.run_marked(mode, **event)
        lines = [json.loads(line) for line in output.splitlines() if line.strip()]
        return [line['hookSpecificOutput'].get('permissionDecision') for line in lines if 'hookSpecificOutput' in line]

    def run_marked(self, mode, **event):
        out = io.StringIO()
        payload = dict(dict(session_id='sid', hook_event_name='PreToolUse'), **event)
        with patch.object(streams.sys, 'stdin', io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(out):
            streams.hook(self.owner, 'sid', mode)
        return out.getvalue()

    def write(self, **extra):
        return dict(tool_name='Write', tool_input={'file_path': 'x', 'content': 'y'}, **extra)

    def test_hook_denies_in_question_stream_only(self):
        self.assertEqual(self.decision(**self.write()), [])
        self.env.review.reset_mock()
        self.env.parent['metadata']['kind'] = 'question'
        streams.streams()
        self.assertEqual(self.decision(**self.write()), ['deny'])
        self.assertEqual(self.decision(tool_name='Bash', tool_input={'command': 'sed -i x f'}), ['deny'])
        self.assertEqual(self.decision(tool_name='Read', tool_input={'file_path': 'x'}), [])
        # After /clear the session changes; a subagent's call is denied too.
        self.assertEqual(self.decision(**self.write(session_id='new-session')), ['deny'])
        self.assertEqual(self.decision(**self.write(agent_id='a1')), ['deny'])
        self.env.review.assert_not_called()

    def test_hook_marker_denies_without_the_database_flag(self):
        self.assertEqual(self.decision('question', **self.write()), ['deny'])

    def test_hook_leaves_permission_prompts_to_the_owner(self):
        self.env.parent['metadata']['kind'] = 'question'
        streams.streams()
        self.env.run_hook(self.owner, 'sid', hook_event_name='PermissionRequest', tool_name='Bash',
                          tool_input={'command': 'ls'}, permission_mode='auto')
        self.env.review.assert_not_called()

    def test_deny_is_printed_before_any_database_work(self):
        with patch.object(streams, 'database', side_effect=streams.sqlite3.OperationalError('locked')):
            self.assertEqual(self.decision('question', **self.write()), ['deny'])

    def test_a_failing_question_check_still_holds_build_streams_for_the_owner(self):
        with patch.object(streams, 'question_stream', side_effect=streams.sqlite3.OperationalError('locked')):
            self.assertEqual(self.decision(**self.write()), ['ask'])

    def test_a_failing_decision_denies(self):
        with patch.object(streams, 'question_tool_decision', side_effect=RuntimeError):
            self.assertEqual(self.decision('question', tool_name='Read', tool_input={}), ['deny'])


class ManagerQuestionTests(test_manager.Fixture):
    def mark(self):
        with self.db() as db:
            test_manager.store.mark_question(db, 't1')

    def test_manager_never_approves_in_question_stream(self):
        with self.db() as db:
            test_manager.store.approve(db, 't1', 'Bash', {'command': 'make'})
        bash = dict(tool_name='Bash', tool_input={'command': 'make'})
        # A build stream lets the approved retry through, so the check below is meaningful.
        self.assertIsNotNone(test_manager.manager.review(self.bridge, 't1', 's', self.event('PreToolUse', **bash)).output)
        self.mark()
        self.consult.return_value = {'verdict': 'approve', 'summary': 'Fine.', 'message': ''}
        events = [self.event('PreToolUse', **bash), self.event('PermissionDenied', **bash),
                  self.event('PermissionRequest', permission_mode='auto', **bash),
                  self.event('PreToolUse', tool_name='ExitPlanMode', tool_input={'plan': 'Edit everything.'})]
        for event in events:
            with self.subTest(event=event['hook_event_name'], tool=event['tool_name']):
                outcome = test_manager.manager.review(self.bridge, 't1', 's', event)
                self.assertIsNone(outcome.output)
        self.consult.assert_not_called()

    def test_manager_still_reviews_stops_in_question_stream(self):
        self.mark()
        test_manager.manager.review(self.bridge, 't1', 's', self.event('Stop', last_assistant_message='Answer.'))
        self.consult.assert_called_once()


class QuestionReminderTests(unittest.TestCase):
    def test_no_beads_reminder_in_question_stream(self):
        import test_manager_actions
        env = test_manager_actions.Fixture()
        env.setUp()
        self.addCleanup(env.doCleanups)
        env.set_activity('t1', 'Working')
        with env.db() as db:
            test_manager.store.note_user_prompt(db, 't1', 'Explain the cache', now=streams.time.time() - 301)
            test_manager.store.mark_question(db, 't1')
        self.assertFalse(test_manager.manager.planned_reminder(env.bridge, 't1', 's'))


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
