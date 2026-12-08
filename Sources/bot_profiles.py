"""Home Chat profiles and the role instructions shared with built-in workers."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import uuid

import manager_store

ROLES = {
    "manager": ("Manager", "Coordinate workstreams, prepare briefings and help agents with decisions."),
    "scout": ("Scout", "Watch GitHub and Linear for actionable feedback and route it to the right workstream."),
    "reviewer": ("Reviewer", "Review implementation handoffs with Fable and Codex in separate workstream terminals."),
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


def hermes_home():
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser().resolve()
    if home.parent.name != "profiles":
        try:
            active = (home / "active_profile").read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeError):
            active = ""
        if active != "default" and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", active):
            profile = home / "profiles" / active
            if profile.is_dir():
                return profile
    return home


def hermes_title(folder):
    return "Meridian-" + chat_session_id(folder)


def hermes_chat(folder):
    """Read only the named bot session from the local Hermes profile."""
    database = hermes_home() / "state.db"
    if not database.is_file():
        return None
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            return db.execute("""SELECT id, COALESCE(last_activity_at, started_at) FROM sessions
                                 WHERE title=? ORDER BY started_at DESC LIMIT 1""",
                              (hermes_title(folder),)).fetchone()
    except sqlite3.Error:
        return None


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
