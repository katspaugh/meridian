"""Settings bridge. Credentials travel over stdin and stay in macOS Keychain."""
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import activity_writes
import manager
import manager_brain as brain
import manager_comments as comments
import manager_store as store
import soul_bots

SERVICE = 'local.meridian.linear'
ACCOUNT = 'comments'


def keychain(*args):
    return subprocess.run(['/usr/bin/security', *args], capture_output=True, text=True, timeout=15)


def core():
    """Whether the core runs and owns what the agents are doing, in one line. Never an error."""
    program = Path(__file__).resolve().parent.parent / 'Helpers' / 'meridian'
    try:
        done = subprocess.run([str(program), 'status'], capture_output=True, text=True, timeout=5)
    except (OSError, ValueError, subprocess.TimeoutExpired):  # ValueError: its output is no text.
        return 'Not running'
    return done.stdout.strip() if done.returncode == 0 else 'Not running'


def state(bridge):
    try:
        stored = keychain('find-generic-password', '-s', SERVICE, '-a', ACCOUNT).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        stored = False
    with manager.transaction(bridge) as db:
        paused = store.paused(db)
    return dict(paused=paused, watchComments=manager.watch_comments(bridge), linearStored=stored,
                watchReviews=soul_bots.watching(bridge, "reviews"),
                linearEnvironment=bool(os.environ.get('LINEAR_API_KEY')),
                botAgent=brain.bot_agent(bridge.ROOT),
                agents=[agent for agent in brain.AGENTS if brain.shutil.which(agent)],
                core=core(),
                activityOwner=activity_owner(bridge))


def activity_owner(bridge):
    """Who writes what the agents are doing: 'core', or 'python' where the core has not taken it over or gave it back."""
    with contextlib.closing(bridge.database()) as db:
        return 'core' if activity_writes.core_owns(db) else 'python'


def ask_for_owner(bridge, owner):
    """Leave the owner that is asked for in the file that the core reads when it starts. Only the core makes the switch,
    because what waits in its spool comes first."""
    if owner not in ('core', 'python'):
        raise ValueError('The owner is core or python.')
    path = Path(bridge.ROOT) / 'activity-owner'
    with tempfile.NamedTemporaryFile('w', dir=path.parent, prefix='.activity-owner-', delete=False) as out:
        out.write(owner + '\n')  # Its mode is 0600.
    try:
        os.replace(out.name, path)
    finally:
        Path(out.name).unlink(missing_ok=True)
    return dict(ok=True, message='Asked the core to ' + ('take agent activity over.' if owner == 'core' else 'give agent activity back.'))


def save_bot_agent(bridge, agent):
    if not isinstance(agent, str) or agent not in brain.AGENTS:
        raise ValueError('Choose Claude Code or Codex.')
    name = brain.AGENT_NAMES[agent]
    if not brain.shutil.which(agent):
        raise ValueError(f'Install {name} first.')
    folder = Path(bridge.ROOT) / 'manager'
    with bridge.bridge_lock():
        try:
            settings = json.loads((folder / 'config.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            settings = {}
        except (OSError, ValueError):
            settings = None
        if not isinstance(settings, dict):
            raise ValueError('Meridian could not read manager/config.json. Fix or remove it, then try again.')
        settings['bot_agent'] = agent
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=folder, prefix='.config-', delete=False) as out:
            temp = Path(out.name)
        try:
            temp.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            os.replace(temp, folder / 'config.json')
        finally:
            temp.unlink(missing_ok=True)
    return dict(ok=True, message=f'Bots will use {name}.')


def perform(bridge, action, payload=None):
    payload = payload or {}
    if action == 'state':
        return state(bridge)
    if action == 'preferences':
        if 'watchReviews' in payload and type(payload['watchReviews']) is not bool:
            raise ValueError('Settings must be true or false.')
        if type(payload.get('paused')) is not bool or type(payload.get('watchComments')) is not bool:
            raise ValueError('Settings must be true or false.')
        with manager.transaction(bridge) as db:
            store.set_legacy_pause(db, '1' if payload['paused'] else '0')
            if 'watchReviews' in payload:
                store.set_setting(db, 'watch_reviews', '1' if payload['watchReviews'] else '0')
            store.set_setting(db, 'watch_comments', '1' if payload['watchComments'] else '0')
        return dict(ok=True, message='Settings saved.')
    if action == 'bot-agent':
        return save_bot_agent(bridge, payload.get('agent'))
    if action == 'activity-owner':
        return ask_for_owner(bridge, payload.get('owner'))
    if action == 'save-linear':
        key = payload.get('key', '')
        # Reject command separators, whitespace and quotes before the security interactive parser.
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{10,256}', key):
            raise ValueError('Enter a valid Linear personal API key.')
        try:
            comments.linear_query('{ viewer { id } comments(first: 1) { nodes { id } } }', {}, token=key)
        except Exception:
            raise ValueError('Linear could not verify this key. Check its read access and try again.') from None
        command = f'add-generic-password -U -s {SERVICE} -a {ACCOUNT} -T /usr/bin/security -w {key}\n'
        try:
            result = subprocess.run(['/usr/bin/security', '-i'], input=command, capture_output=True, text=True, timeout=30)
            check = keychain('find-generic-password', '-s', SERVICE, '-a', ACCOUNT, '-w')
            if result.returncode or check.returncode or check.stdout.strip() != key:
                raise ValueError('Keychain did not save the credential.')
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError('Could not access macOS Keychain. Unlock it and try again.') from None
        with manager.transaction(bridge) as db:
            store.set_setting(db, 'comments_error_linear', '')
        return dict(ok=True, message='Linear key verified and saved in Keychain.')
    if action == 'remove-linear':
        try:
            result = keychain('delete-generic-password', '-s', SERVICE, '-a', ACCOUNT)
            if result.returncode not in (0, 44):
                raise ValueError('Could not remove the Linear key from Keychain.')
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError('Could not access macOS Keychain.') from None
        return dict(ok=True, message='Saved Linear key removed.')
    if action in ('test-linear', 'test-github'):
        try:
            if action == 'test-linear':
                comments.linear_query('{ viewer { id } comments(first: 1) { nodes { id } } }', {})
            else:
                comments.gh('user')
                comments.gh('notifications?per_page=1')
        except Exception as exc:
            raise ValueError('Linear connection failed. Check the key and read access.' if action == 'test-linear'
                             else comments.github_error(exc)) from None
        if action == 'test-github':
            with manager.transaction(bridge) as db:
                if store.setting(db, 'comments_error_github') == (
                        'GitHub comment monitoring unavailable. Check gh auth status and repo/notifications access.'):
                    store.set_setting(db, 'comments_error_github', '')
        return dict(ok=True, message='Linear connection verified.' if action == 'test-linear' else 'GitHub connection verified.')
    raise ValueError('Unknown settings action.')
