"""Settings never return credentials or put them on process command lines."""
from unittest.mock import Mock, patch
from test_manager_actions import Fixture
import contextlib
import io
import json
import app_settings
import manager
import manager_store as store
import streams


class SettingsTests(Fixture):
    def test_preferences_persist_and_override_legacy_config(self):
        app_settings.perform(self.bridge, 'preferences', dict(paused=False, watchComments=True))
        self.assertTrue(manager.watch_comments(self.bridge))
        app_settings.perform(self.bridge, 'preferences', dict(paused=True, watchComments=False))
        self.assertFalse(manager.watch_comments(self.bridge))
        with self.db() as db:
            self.assertTrue(store.paused(db))

    def test_invalid_preferences_do_not_change_state(self):
        with self.assertRaises(ValueError):
            app_settings.perform(self.bridge, 'preferences', dict(paused='false', watchComments=True))
        with self.db() as db:
            self.assertIsNone(store.setting(db, 'watch_comments'))

    def test_state_reports_presence_only(self):
        with patch.object(app_settings, 'keychain', return_value=Mock(returncode=0)), patch.dict(app_settings.os.environ, {}, clear=True):
            result = app_settings.state(self.bridge)
        self.assertEqual(set(result), {'paused', 'watchComments', 'watchReviews', 'linearStored', 'linearEnvironment',
                                       'botAgent', 'agents', 'core', 'activityOwner'})
        self.assertTrue(result['linearStored'])
        self.assertFalse(result['linearEnvironment'])

    def test_the_owner_of_the_activity_tables_is_asked_for_in_a_file(self):
        with patch.object(app_settings, 'keychain', return_value=Mock(returncode=1)):
            self.assertEqual(app_settings.state(self.bridge)['activityOwner'], 'python')  # No core has taken them.
            with self.db() as db:
                db.execute('CREATE TABLE activity_owner (owner TEXT)')
                db.execute("INSERT INTO activity_owner VALUES ('core')")
            self.assertEqual(app_settings.state(self.bridge)['activityOwner'], 'core')
        file = self.root / 'activity-owner'
        for owner in ('python', 'core'):
            app_settings.perform(self.bridge, 'activity-owner', dict(owner=owner))
            self.assertEqual(file.read_text(), owner + '\n')
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        for wrong in ('Python', '', None, ['core']):
            with self.assertRaises(ValueError):
                app_settings.perform(self.bridge, 'activity-owner', dict(owner=wrong))
        self.assertEqual(file.read_text(), 'core\n')
        self.assertEqual([path.name for path in self.root.glob('*activity-owner*')], ['activity-owner'])

    def test_the_bridge_passes_on_what_the_app_chose(self):
        for action, payload in (('activity-owner', dict(owner='python')), ('bot-agent', dict(agent='codex')),
                                ('preferences', dict(paused=True)), ('save-linear', dict(key='k'))):
            with patch.object(app_settings, 'perform', return_value={}) as perform, \
                    patch.object(streams.sys, 'stdin', io.StringIO(json.dumps(payload))), \
                    contextlib.redirect_stdout(io.StringIO()):
                streams.main('settings', action)
            self.assertEqual(perform.call_args.args[1:], (action, payload))

    def test_the_core_is_one_line_and_never_an_error(self):
        # This checkout has no Contents/Helpers/meridian.
        self.assertEqual(app_settings.core(), 'Not running')
        with patch.object(app_settings.subprocess, 'run', return_value=Mock(returncode=0, stdout='Running\n')):
            self.assertEqual(app_settings.core(), 'Running')
        for broken in (dict(return_value=Mock(returncode=1, stdout='')),
                       dict(side_effect=app_settings.subprocess.TimeoutExpired('meridian', 5)),
                       dict(side_effect=PermissionError()),
                       dict(side_effect=UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte'))):
            with patch.object(app_settings.subprocess, 'run', **broken):
                self.assertEqual(app_settings.core(), 'Not running')

    def agents(self, *tools):
        return patch.object(app_settings.brain.shutil, 'which',
                            side_effect=lambda tool: f'/usr/local/bin/{tool}' if tool in tools else None)

    def config(self):
        return json.loads((self.root / 'manager' / 'config.json').read_text(encoding='utf-8'))

    def test_state_reports_installed_agents_and_the_effective_bot_agent(self):
        with patch.object(app_settings, 'keychain', return_value=Mock(returncode=1)), self.agents('codex'):
            result = app_settings.state(self.bridge)
        self.assertEqual(result['agents'], ['codex'])
        self.assertEqual(result['botAgent'], 'codex')
        with patch.object(app_settings, 'keychain', return_value=Mock(returncode=1)), self.agents():
            result = app_settings.state(self.bridge)
        self.assertEqual((result['agents'], result['botAgent']), ([], None))

    def test_bot_agent_is_saved_without_losing_other_config(self):
        (self.root / 'manager').mkdir(exist_ok=True)
        (self.root / 'manager' / 'config.json').write_text('{"model":"x"}', encoding='utf-8')
        with self.agents('claude', 'codex'):
            result = app_settings.perform(self.bridge, 'bot-agent', {'agent': 'codex'})
            self.assertEqual(result, {'ok': True, 'message': 'Bots will use Codex.'})
            self.assertEqual(self.config()['bot_agent'], 'codex')
            result = app_settings.perform(self.bridge, 'bot-agent', {'agent': 'claude'})
        self.assertEqual(result, {'ok': True, 'message': 'Bots will use Claude Code.'})
        self.assertEqual(self.config(), {'model': 'x', 'bot_agent': 'claude'})
        self.assertEqual([p.name for p in (self.root / 'manager').iterdir() if p.name.startswith('config')],
                         ['config.json'])

    def test_bot_agent_rejects_unknown_or_missing_agents(self):
        with self.agents('claude'):
            for agent in ('gemini', None, ['claude']):
                with self.assertRaises(ValueError):
                    app_settings.perform(self.bridge, 'bot-agent', {'agent': agent})
            with self.assertRaisesRegex(ValueError, '^Install Codex first.$'):
                app_settings.perform(self.bridge, 'bot-agent', {'agent': 'codex'})
        self.assertFalse((self.root / 'manager' / 'config.json').exists())
        (self.root / 'manager').mkdir()
        (self.root / 'manager' / 'config.json').write_text('{"model": ', encoding='utf-8')
        with self.agents('claude'), self.assertRaisesRegex(ValueError, 'config.json'):
            app_settings.perform(self.bridge, 'bot-agent', {'agent': 'claude'})
        self.assertEqual((self.root / 'manager' / 'config.json').read_text(encoding='utf-8'), '{"model": ')

    def test_save_validates_then_uses_stdin_not_arguments(self):
        key = 'lin_api_TEST_VALUE_ONLY'
        with patch.object(app_settings.comments, 'linear_query') as query, patch.object(app_settings, 'keychain',
                return_value=Mock(returncode=0, stdout=key)):
            self.run.return_value = Mock(returncode=0)
            result = app_settings.perform(self.bridge, 'save-linear', dict(key=key))
        self.assertTrue(result['ok'])
        self.assertEqual(query.call_args.kwargs['token'], key)
        self.assertNotIn(key, str(self.run.call_args.args))
        self.assertIn(key, self.run.call_args.kwargs['input'])
        self.assertNotIn(key, str(result))

    def test_failed_verification_keeps_existing_key(self):
        with patch.object(app_settings.comments, 'linear_query', side_effect=ValueError('secret')):
            with self.assertRaisesRegex(ValueError, 'could not verify') as raised:
                app_settings.perform(self.bridge, 'save-linear', dict(key='lin_api_TEST_VALUE_ONLY'))
        self.run.assert_not_called()
        self.assertNotIn('secret', str(raised.exception))

    def test_key_rejects_security_interactive_command_injection(self):
        for key in ('', 'lin_api_abc\ndelete-keychain', 'lin_api_abc"', 'lin_api_abc def'):
            with self.assertRaises(ValueError):
                app_settings.perform(self.bridge, 'save-linear', dict(key=key))
        self.run.assert_not_called()

    def test_remove_only_targets_saved_linear_item(self):
        with patch.object(app_settings, 'keychain', return_value=Mock(returncode=0)) as keychain:
            result = app_settings.perform(self.bridge, 'remove-linear')
        self.assertTrue(result['ok'])
        keychain.assert_called_once_with('delete-generic-password', '-s', 'local.meridian.linear', '-a', 'comments')

    def test_connection_errors_are_sanitized(self):
        with patch.object(app_settings.comments, 'gh', side_effect=ValueError('secret response')):
            with self.assertRaisesRegex(ValueError, 'GitHub request failed') as raised:
                app_settings.perform(self.bridge, 'test-github')
        self.assertNotIn('secret', str(raised.exception))

    def test_verified_account_clears_legacy_login_warning_only(self):
        legacy = 'GitHub comment monitoring unavailable. Check gh auth status and repo/notifications access.'
        for warning, expected in ((legacy, ''), ('Some comment requests failed.', 'Some comment requests failed.')):
            with self.db() as db:
                store.set_setting(db, 'comments_error_github', warning)
            with patch.object(app_settings.comments, 'gh', return_value={}):
                app_settings.perform(self.bridge, 'test-github')
            with self.db() as db:
                self.assertEqual(store.setting(db, 'comments_error_github'), expected)
