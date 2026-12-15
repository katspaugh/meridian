"""Prepare a new workstream worktree: start from the fetched default branch and link the chosen checkout's
ignored dependencies and env files, so the agent can work without installing or copying secrets."""
import os
from pathlib import Path
import re
import subprocess
import time

NETWORK_BUDGET = 30  # Seconds for asking origin its default branch and fetching it, together.
REFRESH_TTL = 120  # A long-lived bridge process must not reuse an old fetch.
SHARED_DIRECTORIES = {"node_modules"}
SHARED_FILE = re.compile(r"\.env(\..+)?")
GIT_ENV = dict(os.environ, LC_ALL="C", GIT_TERMINAL_PROMPT="0")


def git(folder, *args, timeout=None):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, env=GIT_ENV,
                          timeout=timeout)


def output(folder, *args):
    proc = git(folder, *args)
    return proc.stdout.strip() if proc.returncode == 0 else None


def remaining(deadline):
    return max(1.0, deadline - time.monotonic())


def default_branch(repository, deadline):
    """(branch, asked): origin's current default branch, and whether origin itself said so. Origin can change its
    default, so ask it first; fall back to the remembered origin/HEAD when origin cannot be reached."""
    try:
        proc = git(repository, "ls-remote", "--symref", "origin", "HEAD", timeout=remaining(deadline))
        match = re.search(r"^ref: refs/heads/(\S+)\s+HEAD$", proc.stdout, re.M) if proc.returncode == 0 else None
    except subprocess.TimeoutExpired:
        match = None
    if match:
        return match[1], True
    head = output(repository, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return (head[len("origin/"):] if head and head.startswith("origin/") else None), False


_refreshed = {}


def fetch_default(repository):
    """(has_origin, branch, asked, fetched): the network part of choosing a base, within NETWORK_BUDGET."""
    if output(repository, "remote", "get-url", "origin") is None:
        return False, None, False, False
    deadline = time.monotonic() + NETWORK_BUDGET
    branch, asked = default_branch(repository, deadline)
    if not branch:
        return True, None, asked, False
    try:
        fetched = git(repository, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "origin",
                      f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
                      timeout=remaining(deadline)).returncode == 0
    except subprocess.TimeoutExpired:
        fetched = False
    return True, branch, asked, fetched


def refresh(folder):
    """Fetch the default branch of the checkout that holds `folder` ahead of `base`. Callers run this before
    taking bridge.lock, which the app's refresh and every agent hook wait on, so a slow remote stalls nothing."""
    top = output(folder, "rev-parse", "--show-toplevel") if Path(folder).is_dir() else None
    if top:
        repository = Path(top).resolve()
        _refreshed[repository] = (time.monotonic(), fetch_default(repository))


def base(repository):
    """(commit, ref, note): the commit a new worktree starts from, the remote ref it came from, and a note for
    the owner when that could not be the freshly fetched current default branch."""
    head = output(repository, "rev-parse", "--verify", "HEAD^{commit}")
    when, result = _refreshed.pop(Path(repository).resolve(), (0, None))
    fresh = result and time.monotonic() - when < REFRESH_TTL
    has_origin, branch, asked, fetched = result if fresh else fetch_default(repository)
    if not has_origin:
        return head, None, None
    if not branch:
        return head, None, ("Could not find origin's default branch, so this worktree starts from the checkout's "
                            "current commit.")
    ref = "origin/" + branch
    commit = output(repository, "rev-parse", "--verify", f"refs/remotes/{ref}^{{commit}}")
    if not commit:
        return head, None, (f"Could not fetch {branch} from origin, so this worktree starts from the checkout's "
                            "current commit.")
    if not fetched:
        return commit, ref, (f"Could not fetch {branch} from origin, so this worktree starts from the last fetched "
                             f"{ref}, which may be behind.")
    if not asked:
        return commit, ref, (f"Could not ask origin for its default branch, so this worktree starts from {ref}, "
                             "fetched just now, which origin may no longer use as its default branch.")
    return commit, ref, None


def shared(donor, name):
    """Whether this donor path is one to link: a node_modules folder or a .env file, under a name an
    info/exclude line can hold."""
    if "\n" in name or "\r" in name:
        return False
    leaf = name.rsplit("/", 1)[-1]
    path = Path(donor) / name
    if leaf in SHARED_DIRECTORIES:
        return path.is_dir()
    return bool(SHARED_FILE.fullmatch(leaf)) and path.is_file()


def shared_paths(donor, checkout=None):
    """Ignored node_modules folders and .env files anywhere in the donor checkout, repository-relative.
    Git lists a wholly ignored folder as one entry; when the new worktree has that folder, look inside it."""
    listing = output(donor, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z") or ""
    paths = set()
    for entry in filter(None, listing.split("\0")):
        name = entry.rstrip("/")
        if shared(donor, name):
            paths.add(name)
        elif entry.endswith("/") and checkout and (Path(checkout) / name).is_dir():
            for folder, directories, files in os.walk(Path(donor) / name):
                relative = Path(folder).relative_to(donor).as_posix()
                for child in list(directories):
                    if child in SHARED_DIRECTORIES or child == ".git":
                        directories.remove(child)
                candidates = [f"{relative}/{child}" for child in directories + files]
                candidates += [f"{relative}/{child}" for child in SHARED_DIRECTORIES]
                paths.update(name for name in candidates if shared(donor, name))
    return sorted(paths)


def link_shared(donor, checkout):
    """Symlink each shared path into the new worktree, where its folder exists and nothing is there yet.
    Returns the paths it linked and left hidden from Git. It never raises: a path it cannot link, or cannot
    hide from Git, is left out, and its link is removed."""
    donor, checkout = Path(donor), Path(checkout)
    linked = []
    try:
        inside = checkout.resolve()
        for name in shared_paths(donor, checkout):
            target, link = donor / name, checkout / name
            try:
                if not link.parent.is_dir() or os.path.lexists(link):
                    continue
                # A tracked symlinked folder could lead outside the worktree; never write there.
                if not link.parent.resolve().is_relative_to(inside):
                    continue
                link.symlink_to(target, target_is_directory=target.is_dir())
            except OSError:
                continue
            linked.append(name)
    except Exception:
        pass  # Keep whatever was linked before discovery failed; it is checked below like the rest.
    shown = visible(checkout, linked)
    if shown:
        try:
            exclude(checkout, shown)
        except Exception:
            pass
        shown = visible(checkout, shown)
    for name in shown:
        unlink(donor, checkout, name)
    return [name for name in linked if name not in shown]


def visible(checkout, names):
    """The names Git would show as untracked. When Git cannot answer, every name counts as shown."""
    try:
        return [name for name in names if git(checkout, "check-ignore", "-q", "--", name).returncode != 0]
    except Exception:
        return list(names)


def unlink(donor, checkout, name):
    link = Path(checkout) / name
    try:
        if link.is_symlink() and os.readlink(link) == str(Path(donor) / name):
            link.unlink()
    except OSError:
        pass


def literal(name):
    """An info/exclude pattern that matches exactly this repository-relative path."""
    escaped = re.sub(r"([\\*?\[\]])", r"\\\1", name)
    stripped = escaped.rstrip(" ")
    return "/" + stripped + "\\ " * (len(escaped) - len(stripped))


def exclude(checkout, names):
    """A pattern such as `node_modules/` matches directories only, not a symlink. Append exact paths to
    info/exclude, which lives in the shared Git directory and so applies to every checkout of the repository."""
    path = output(checkout, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude")
    if not path:
        raise ValueError("Git did not report its info/exclude path.")
    file = Path(path)
    data = file.read_bytes() if file.exists() else b""
    present = set(data.decode("utf-8", "surrogateescape").splitlines())
    lines = [literal(name) for name in names if literal(name) not in present]
    if lines:
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("ab") as handle:
            handle.write((b"\n" if data and not data.endswith(b"\n") else b"")
                         + "\n".join(lines).encode("utf-8", "surrogateescape") + b"\n")


def guide(metadata):
    """Agent guidance about how this worktree was prepared."""
    text = ""
    links = metadata.get("sharedLinks") or []
    if links:
        text += (f"\nMeridian linked these ignored paths in this worktree to the original checkout at "
                 f"{metadata.get('repository')}: {', '.join(links)}. They are shared with that checkout and other "
                 "workstreams, so changes there affect all of them. Before any install or clean install (such as "
                 "npm ci) in a folder with a linked node_modules, remove only the link with `rm node_modules`: no "
                 "trailing slash and no -r, which would empty the original checkout's folder through the link.")
    if metadata.get("worktreeSetupNote"):
        text += "\n" + metadata["worktreeSetupNote"] + " Tell the owner in your first reply."
    return text
