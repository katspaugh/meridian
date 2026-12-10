"""Home Chat profiles and the role instructions shared with built-in workers."""
from contextlib import closing
import datetime
import json
import os
from pathlib import Path
import re
import tempfile
import time
import uuid

import manager_store

ROLES = {
    "manager": ("Manager", "Coordinate workstreams, prepare briefings and help agents with decisions."),
    "scout": ("Scout", "Watch GitHub and Linear for actionable feedback and route it to the right workstream."),
    "reviewer": ("Reviewer", "Review implementation handoffs with Fable and Codex, whichever is installed, in separate workstream terminals."),
    "reviews": ("Review buddy", "Track direct PR review requests and the workstreams carrying out those reviews."),
    "retro": ("Retro", "Finds repeat review findings and proposes rule and reviewer changes."),
}

FREQUENCIES = {"onDemand": 0, "hourly": 3600, "daily": 86400, "weekly": 604800}

MANAGER_ROLE = Path(__file__).with_name("manager_role.md")
CUSTOM_ID = re.compile(r"custom-[0-9a-f]{32}")


def chat_folder(root, bot):
    return Path(root) / "manager" / ("terminal" if bot == "manager" else bot)


def chat_session_id(folder):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, folder.as_uri()))


def chat_transcript(folder, session):
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    projects = config / "projects"
    filename = session + ".jsonl"
    # The usual project path takes a single lookup during the app's status refresh.
    path = projects / re.sub(r"[^a-zA-Z0-9]", "-", str(folder)) / filename
    if path.is_file():
        return path
    return next((p for p in projects.glob(f"*/{filename}") if p.is_file()), None)


def _first_payload(path):
    with path.open(encoding="utf-8") as source:
        return json.loads(source.readline()).get("payload", {})


def _rollout_files(since=None):
    """Codex rollout files, under sessions/YYYY/MM/DD. With since, only the day folders a
    conversation started after that time can be in, with a day of slack for time zones."""
    sessions = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    if not since:
        yield from sessions.glob("**/rollout-*.jsonl")
        return
    start = (datetime.datetime.fromtimestamp(since) - datetime.timedelta(days=1)).date()
    for day in sessions.glob("*/*/*"):
        try:
            if datetime.date(int(day.parent.parent.name), int(day.parent.name), int(day.name)) < start:
                continue
        except ValueError:
            continue
        yield from day.glob("rollout-*.jsonl")


def _codex_rollout(folder, newer_than=0, since=None, skip=None):
    """(mtime, path, id) of the newest Codex conversation recorded in this folder and changed after
    newer_than. Codex records the resolved folder. Only the first line of each recent file is read."""
    folder, found = os.path.realpath(folder), []
    for path in _rollout_files(since):
        if skip and str(path) == skip:
            continue
        try:
            modified = path.stat().st_mtime
            if modified <= newer_than:
                continue
            payload = _first_payload(path)
            cwd = payload.get("cwd")
            if isinstance(cwd, str) and (cwd == folder or os.path.realpath(cwd) == folder):
                found.append((modified, path, payload.get("id")))
        except (OSError, ValueError, AttributeError):
            continue
    return max(found, key=lambda item: item[:2]) if found else None


def codex_transcript(folder, newer_than=0):
    rollout = _codex_rollout(folder, newer_than)
    return rollout[1] if rollout else None


def codex_activity(folder, scan):
    """The latest Codex activity time in this bot folder, or None. scan carries what earlier refreshes
    learned ({"scanned": time, "path": rollout}) and is updated in place. The known conversation is
    checked directly. Only conversations changed since the last scan are read, and only from day
    folders they can have started in, so refreshes settle even when the bot has no conversation."""
    started = time.time()
    best = None
    if isinstance(scan.get("path"), str):
        try:
            best = Path(scan["path"]).stat().st_mtime
        except OSError:
            scan.pop("path")
    scanned = scan.get("scanned") if isinstance(scan.get("scanned"), (int, float)) else None
    rollout = _codex_rollout(folder, newer_than=scanned or 0, since=scanned, skip=scan.get("path"))
    if rollout and (best is None or rollout[0] > best):
        best, scan["path"] = rollout[0], str(rollout[1])
    scan["scanned"] = started
    return best


def codex_session(folder):
    """The id of the bot folder's latest Codex conversation, for codex resume."""
    rollout = _codex_rollout(folder)
    return rollout[2] if rollout and isinstance(rollout[2], str) and rollout[2] else None


def codex_has_session(folder):
    return codex_session(folder) is not None


def _saved(root):
    try:
        return json.loads((Path(root) / "manager" / "bots.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _profiles(saved, deleted=()):
    profiles = {key: dict(id=key, name=name, prompt=description)
                for key, (name, description) in ROLES.items()}
    import retro
    import workstream_review
    profiles["reviewer"]["prompt"] = workstream_review.RULES
    profiles["retro"]["prompt"] = retro.ROLE
    profiles["manager"]["prompt"] = MANAGER_ROLE.read_text(encoding="utf-8").strip()
    for key, entry in saved.items():
        if key in ROLES or CUSTOM_ID.fullmatch(key):
            profiles[key] = dict(id=key, name=ROLES[key][0] if key in ROLES else entry["name"],
                                 prompt=entry["prompt"])
            if key not in ROLES:
                profiles[key]["frequency"] = entry.get("frequency", "onDemand")
    for bot in deleted:
        profiles.pop(bot, None)
    return profiles


def catalog(root, deleted=()):
    return _profiles(_saved(root), deleted)


def get(root, bot, deleted=()):
    try:
        return catalog(root, deleted)[bot]
    except KeyError:
        raise ValueError("Unknown bot.") from None


def save(bridge, payload, bot=None):
    """Update under the bridge lock. Readers see either the old catalog or the complete new one."""
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or "\0" in prompt:
        raise ValueError("Enter an initial prompt.")
    if len(prompt.encode("utf-8")) > 64000:
        raise ValueError("The initial prompt must fit within 64 KB.")
    with bridge.bridge_lock():
        overrides = _saved(bridge.ROOT)
        with closing(bridge.database()) as db:
            profiles = _profiles(overrides, manager_store.deleted_bots(db))
        if bot is None:
            name = payload.get("name")
            if not isinstance(name, str) or not name.strip() or not name.strip().isprintable():
                raise ValueError("Enter a bot name on one line.")
            name = name.strip()
            if any(p["name"].casefold() == name.casefold() for p in profiles.values()):
                raise ValueError("A bot already uses that name.")
            bot = "custom-" + uuid.uuid4().hex
        else:
            if bot not in profiles:
                raise ValueError("Unknown bot.")
            if payload.get("previousPrompt", profiles[bot]["prompt"]) != profiles[bot]["prompt"]:
                raise ValueError("This prompt has changed. Reopen the editor to load the latest version.")
            name = profiles[bot]["name"]
        profile = dict(id=bot, name=name, prompt=prompt.strip())
        if bot not in ROLES:
            previous = profiles.get(bot, {}).get("frequency", "onDemand")
            if payload.get("previousFrequency", previous) != previous:
                raise ValueError("This schedule has changed. Reopen the editor to load it.")
            frequency = payload.get("frequency", previous)
            if not isinstance(frequency, str) or frequency not in FREQUENCIES:
                raise ValueError("Choose a supported bot schedule.")
            profile["frequency"] = frequency
        elif "frequency" in payload:
            raise ValueError("This bot uses a built-in schedule.")
        directory = Path(bridge.ROOT) / "manager"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / "bots.json"
        # Save only explicit edits so untouched built-in prompts can evolve on upgrade.
        overrides[bot] = {key: value for key, value in profile.items() if key != "id"}
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as out:
            temp = Path(out.name)
            try:
                json.dump(overrides, out, ensure_ascii=False)
                out.flush()
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        return profile
