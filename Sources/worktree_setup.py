"""Prepare a new workstream worktree: start from the fetched default branch, clone the chosen checkout's
ignored dependency and build folders copy-on-write, and link its env files, so the agent can work without installing
or copying secrets."""
from contextlib import contextmanager
import ctypes
import errno
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time

NETWORK_BUDGET = 30  # Seconds for asking origin its default branch and fetching it, together.
REFRESH_TTL = 120  # A long-lived bridge process must not reuse an old fetch.
LOCKED = stat.UF_IMMUTABLE | stat.UF_APPEND  # Flags that keep even the owner from deleting a file.
CLONED_DIRECTORIES = {"node_modules", ".venv", ".build", "target", "Pods"}
# Linked when they cannot be cloned. The others are left out then: a build or install through a link would write into
# the original checkout, and the agent can create its own.
LINKED_DIRECTORIES = {"node_modules"}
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
    """Whether this donor path is one to prepare: a dependency or build folder or a .env file, under a name an
    info/exclude line can hold."""
    if "\n" in name or "\r" in name:
        return False
    leaf = name.rsplit("/", 1)[-1]
    path = Path(donor) / name
    if leaf in CLONED_DIRECTORIES:
        return path.is_dir()
    return bool(SHARED_FILE.fullmatch(leaf)) and path.is_file()


def shared_paths(donor, checkout=None):
    """Ignored dependency and build folders and .env files anywhere in the donor checkout, repository-relative.
    Git lists a wholly ignored folder as one entry; when the new worktree has that folder, whatever its name, it is
    kept and only looked into.
    Nothing inside a listed folder is listed itself, as it comes with that folder."""
    listing = output(donor, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z") or ""
    paths = set()

    def there(name):
        return bool(checkout) and (Path(checkout) / name).is_dir()
    for entry in filter(None, listing.split("\0")):
        name = entry.rstrip("/")
        if shared(donor, name) and not there(name):
            paths.add(name)
        elif entry.endswith("/") and there(name):
            for folder, directories, files in os.walk(Path(donor) / name):
                relative = Path(folder).relative_to(donor).as_posix()
                candidates = [f"{relative}/{child}" for child in directories + files]
                paths.update(name for name in candidates if shared(donor, name) and not there(name))
                directories[:] = [child for child in directories if child != ".git" and (
                    child not in CLONED_DIRECTORIES or there(f"{relative}/{child}"))]
    return sorted(name for name in paths if not any(str(parent) in paths for parent in PurePosixPath(name).parents))


def clone(source, destination):
    """Clone a folder copy-on-write, or raise OSError. Its .env files are found first and become links instead of
    copies. One that appears after that is copied, for `detach` to replace. Cloning file by file would avoid that copy,
    but takes many times as long for a large node_modules, while every other bridge call waits."""
    split, folders = set(), [source]  # The folders above a .env file, which are created rather than cloned.
    while folders:
        folder = folders.pop()
        with os.scandir(folder) as listing:
            for entry in listing:
                if entry.is_dir(follow_symlinks=False):
                    folders.append(Path(entry.path))
                elif SHARED_FILE.fullmatch(entry.name) and not entry.is_dir():
                    split.update(parent for parent in Path(entry.path).parents if parent.is_relative_to(source))

    def copy(folder, new):
        os.mkdir(new)
        for child in sorted(folder.iterdir()):
            if child in split:
                copy(child, new / child.name)
            elif SHARED_FILE.fullmatch(child.name) and not child.is_dir():
                os.symlink(child, new / child.name)
            else:
                clone_whole(child, new / child.name)
        os.chmod(new, stat.S_IMODE(folder.stat().st_mode))
    if split:
        copy(Path(source), Path(destination))
    else:
        clone_whole(source, destination)


def clone_whole(source, destination):
    """Clone a file, link or folder with clonefile(2). `cp -c` instead copies every byte where the volume cannot
    clone."""
    try:
        clonefile = ctypes.CDLL(None, use_errno=True).clonefile
    except AttributeError as error:
        raise OSError(errno.ENOTSUP, "This system has no clonefile") from error
    clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
    if clonefile(os.fsencode(source), os.fsencode(destination), 1):  # CLONE_NOFOLLOW
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


@contextmanager
def parent(checkout, path):
    """The folder that holds `path` in the worktree, opened without following links, so that replacing a folder
    meanwhile cannot lead anywhere else. Raises OSError if a link leads there."""
    held = os.open(checkout, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in path.relative_to(checkout).parts[:-1]:
            inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=held)
            os.close(held)
            held = inner
        yield held
    finally:
        os.close(held)


def move(source, name, held):
    """Rename a folder to `name` in the open folder `held`, never onto anything that is already there."""
    if ctypes.CDLL(None, use_errno=True).renameatx_np(-2, os.fsencode(source), held, os.fsencode(name), 4):
        code = ctypes.get_errno()  # -2 is AT_FDCWD and 4 is RENAME_EXCL.
        raise OSError(code, os.strerror(code), name)


def relink(path, target):
    os.unlink(path)
    os.symlink(target, path)


def within(path, folder):
    """`path` relative to `folder`, or None outside it, however the volume lets either be spelled, as in other case."""
    if path.is_relative_to(folder):
        return path.relative_to(folder)
    for parent in (path, *path.parents):
        try:
            if os.path.samefile(parent, folder):
                return path.relative_to(parent)
        except OSError:
            continue
    return None


class Plan(dict):
    """The final path of each clone in the worktree -> its copy, and of each folder that will be linked -> a symlink
    like it. Letter case counts only where it does on the worktree's volume."""
    def __init__(self, checkout):
        super().__init__()
        try:
            self.sensitive = os.pathconf(checkout, 11) != 0  # _PC_CASE_SENSITIVE, which Python does not name.
        except OSError:
            self.sensitive = True

    def key(self, path):
        return str(path) if self.sensitive else str(path).casefold()


def staged(path, planned):
    """Where `path` of the finished worktree is now."""
    head = path
    while head != "/":
        if planned.key(head) in planned:
            return planned[planned.key(head)] + path[len(head):]
        head = os.path.dirname(head)
    return path


def follow(folder, target, planned):
    """Where the link text `target` in `folder` leads once everything planned is in place, or None if it loops. Unlike
    realpath, this reads links below planned paths, where nothing is yet, from their copies."""
    current, parts, links = str(folder), target.split("/")[::-1], 0
    if target.startswith("/"):
        current = "/"
    while parts:
        part = parts.pop()
        if part in ("", "."):
            continue
        if part == "..":
            current = os.path.dirname(current)
            continue
        step = os.path.join(current, part)
        try:
            link = os.readlink(staged(step, planned))
        except OSError:  # Not a link, or nothing there.
            current = step
            continue
        links += 1
        if links > 40:  # More than macOS itself follows.
            return None
        parts += link.split("/")[::-1]
        if link.startswith("/"):
            current = "/"
    return Path(current)


def into_donor(donor, checkout, name, copy, inner, planned):
    """(path, within): where the link `inner` of a clone leads, and that path relative to the donor, or None when it
    leads elsewhere."""
    actual = follow((checkout / name / inner).parent, os.readlink(copy / inner), planned)
    return actual, within(actual, donor) if actual and not actual.is_relative_to(checkout) else None


def env_file(path):
    return bool(SHARED_FILE.fullmatch(path.name)) and path.is_file()


def detach(donor, checkout, name, copy, planned):
    """Cut the ways back into the donor out of `copy`, a clone that will become `name` in the worktree: a link that
    leads into the donor, however it is spelled, moves to the same path in the worktree; .env files become links, as
    everywhere else, instead of further copies of the secrets; and virtualenvs run from the worktree. Folders become
    writable for their owner and locked files are unlocked, as `git worktree remove` stops at others. Returns the links
    that are not env files."""
    folders, links = [str(copy)], []
    venvs = {copy} if PurePosixPath(name).name == ".venv" else set()
    while folders:
        folder = folders.pop()
        status = os.lstat(folder)
        unlock(folder, status)
        mode = stat.S_IMODE(status.st_mode)
        if mode & stat.S_IRWXU != stat.S_IRWXU:
            os.chmod(folder, mode | stat.S_IRWXU)
        with os.scandir(folder) as listing:
            entries = list(listing)
        for entry in entries:
            link = entry.is_symlink()
            if not link and entry.is_dir():
                folders.append(entry.path)
                continue
            unlock(entry.path, entry.stat(follow_symlinks=False))
            if entry.name == "pyvenv.cfg":
                venvs.add(Path(entry.path).parent)
            secret = SHARED_FILE.fullmatch(entry.name)
            if not link and not secret:
                continue
            inner = Path(entry.path).relative_to(copy)
            if secret and not (donor / name / inner).is_dir():
                relink(entry.path, donor / name / inner)
                continue
            links.append(inner)
            actual, inside = into_donor(donor, checkout, name, copy, inner, planned)
            if inside is not None:
                relink(entry.path, actual if env_file(actual) else checkout / inside)
    for venv in sorted(venvs):
        relocate(donor, checkout, name, copy, venv.relative_to(copy), planned)
    return links


def leads_into(path, folder):
    """Where in `folder` opening `path` leads on its way, relative to it, or None. Unlike realpath, this also sees a
    link to a link that leads out again, as a virtualenv's python does."""
    for _ in range(40):
        path = Path(os.path.realpath(path.parent), path.name)
        if not os.path.lexists(path):
            return None
        inside = within(path, folder)
        if inside is not None or not path.is_symlink():
            return inside
        path = path.parent / os.readlink(path)
    return None


def relocate(donor, checkout, name, copy, inner, planned):
    """Point the virtualenv at `inner` in a clone at the worktree: its activate scripts, commands and editable installs
    name the donor by absolute path, so running them would change the donor's virtualenv or import its source. Raises
    when one of them is a link out of the clone to such a file, which is not Meridian's to change."""
    new, final = os.fsencode(checkout), checkout / name
    if re.search(rb"[\"'$`\\\n]", new):
        raise OSError(errno.EINVAL, "Cannot quote this path in a script", str(checkout))

    def located(path):
        """Where a path of the finished clone is now, through any links."""
        actual = follow("/", str(path), planned)
        return Path(staged(str(actual), planned)) if actual else None

    def children(folder):
        here = located(folder)
        return [folder / child for child in sorted(os.listdir(here))] if here and here.is_dir() else []
    venv = final / inner
    paths = children(venv / "bin")
    for python in children(venv / "lib"):
        if python.name.startswith("python"):
            paths += [path for path in children(python / "site-packages") if path.suffix in (".pth", ".egg-link")
                      or path.name.startswith("__editable__") and path.suffix == ".py"]
    texts = {}
    for path in {located(path) for path in paths} - {None}:  # A command can be a link to its script.
        data = path.read_bytes() if path.is_file() else b"\0"
        if b"\0" not in data[:4096]:
            texts[path] = data
    # A file may name the donor through any link to it or into it, such as /tmp for /private/tmp.
    roots, known = {os.fsencode(donor): new}, {}
    for data in texts.values():
        # Each way to delimit a path is tried by itself, as one can hide another: a line can be a path with spaces, or a
        # command with a path in its arguments.
        for found in (found for form in (rb"""(?<=["'])/[^"'\n\0]+""", rb"^/[^\n\0]+", rb"""/[^\s"':;,)\0]+""",
                                         rb"""/[^\s"':;,()&|<>`\0]+""") for found in re.findall(form, data, re.M)):
            spelled = Path(os.fsdecode(found))
            for folder in (*reversed(spelled.parents), spelled):
                if folder not in known:
                    known[folder] = leads_into(folder, donor)
                if known[folder] is not None:
                    roots.setdefault(os.fsencode(folder), os.fsencode(checkout / known[folder]))
                    break
        for found in re.findall(rb"""/(?:\\.|[^\s"':;,()&|<>`\0\\])+""", data):
            spelled = Path(os.fsdecode(re.sub(rb"\\(.)", rb"\1", found)))
            if b"\\" in found and any(leads_into(path, donor) is not None for path in (spelled, *spelled.parents)):
                raise OSError(errno.EINVAL, "Cannot change an escaped path to the original", str(spelled))
    old = b"(?:" + b"|".join(map(re.escape, sorted(roots, key=len, reverse=True))) + rb")(?=[/\"'\s:;,()&|<>`]|$)"
    for path, data in sorted(texts.items()):
        if not re.search(old, data):
            continue
        if not path.is_relative_to(copy):
            raise OSError(errno.EPERM, "The virtualenv runs a file outside it that uses the original", str(path))
        if path.name.startswith("activate") or re.match(rb"#!.*sh\b", data):  # The new path may need quotes.
            data = re.sub(rb"(?<=[=\s;&|(<>`])" + old + rb"[^\s\"';()&|<>`]*", rb'"\g<0>"', data)
        # A shebang cannot hold the space in Meridian's data folder, so let sh start Python, as pip itself does.
        data = re.sub(rb"\A#!(" + old + rb"\S*)([^\n]*)\n", rb"""#!/bin/sh\n'''exec' "\1"\2 "$0" "$@"\n' '''\n""", data)
        path.write_bytes(re.sub(old, lambda match: roots[match[0]], data))


def unlock(path, status):
    flags = getattr(status, "st_flags", 0)  # Only BSD systems have flags.
    if flags & LOCKED:
        os.chflags(path, flags & ~LOCKED, follow_symlinks=False)


def remove(path):
    """Delete a folder with everything in it, even where folders inside are read-only or files are locked."""
    os.chmod(path, 0o700)
    for folder, directories, files in os.walk(path):
        for child in directories + files:
            child = os.path.join(folder, child)
            unlock(child, os.lstat(child))
            if not os.path.islink(child) and os.path.isdir(child):
                os.chmod(child, 0o700)
    shutil.rmtree(path)  # Never follows links.


def identity(folder):
    """What identifies a folder on disk, also after a rename."""
    status = os.lstat(folder)
    return status.st_dev, status.st_ino


def discard(checkout, clones):
    """Delete the clones that `link_shared` recorded. Raises before deleting any if something else took one's place,
    so that the caller leaves the worktree alone. Each is first moved out of the worktree, through folders held open
    without following links, so that replacing a folder meanwhile cannot lead the deletion elsewhere."""
    checkout = Path(checkout)
    present = [folder for folder in clones if os.path.lexists(folder)]
    for folder in present:
        if identity(folder) != clones[folder]:
            raise ValueError(f"{folder} was replaced during creation.")
    if not present:
        return
    trash = Path(tempfile.mkdtemp(prefix=f".{checkout.name}-", dir=checkout.parent))
    for number, folder in enumerate(present):
        moved = trash / str(number)
        try:
            with parent(checkout, folder) as held:
                os.rename(folder.name, moved, src_dir_fd=held)
        except Exception:
            remove(trash)  # Holds only clones.
            raise
        if identity(moved) != clones[folder]:
            raise ValueError(f"{folder} was replaced during creation. Its replacement is now {moved}.")
    remove(trash)


def stage(donor, checkout, names, staging):
    """Clone the folders among `names` into `staging` and cut their ways back into the donor: {name: copy}. All are
    cloned first, as a link in one can lead through another. A folder is not in the result when it cannot be cloned, or
    when it still leads into the donor, through a folder that will be linked."""
    copies, planned, links = {}, Plan(checkout), {}

    def fall_back(name):
        copies.pop(name, None)
        planned.pop(planned.key(checkout / name), None)
        if PurePosixPath(name).name in LINKED_DIRECTORIES:
            link = os.path.join(tempfile.mkdtemp(dir=staging), "link")
            os.symlink(donor / name, link)
            planned[planned.key(checkout / name)] = link
    for name in names:
        try:
            if not (donor / name).is_dir() or (donor / name).is_symlink():
                raise OSError(errno.ENOTDIR, "Not a folder to clone", name)
            copy = Path(tempfile.mkdtemp(dir=staging)) / PurePosixPath(name).name
            clone(donor / name, copy)
            copies[name] = copy
            planned[planned.key(checkout / name)] = str(copy)
        except Exception:
            fall_back(name)
    for name, copy in list(copies.items()):
        try:
            links[name] = detach(donor, checkout, name, copy, planned)
        except Exception:
            fall_back(name)

    def leads_back(name):
        for inner in links[name]:
            actual, inside = into_donor(donor, checkout, name, copies[name], inner, planned)
            if inside is not None and not env_file(actual):
                return True
        return False
    while True:  # Each folder that falls back can open a way into the donor for the others.
        unsafe = next((name for name in copies if leads_back(name)), None)
        if unsafe is None:
            return copies
        fall_back(unsafe)


def place(donor, checkout, name, copy):
    """Put one donor path into the worktree: `copy`, its finished clone, or without one a symlink. A folder without a
    clone is linked or left out, by LINKED_DIRECTORIES. Nothing enters the worktree before Git ignores it: where the
    branch does not, a clone ignores itself, but a link needs a line in info/exclude. Raises when the path cannot be
    placed, leaving the worktree and info/exclude as they were. Returns what `exclude` did, if it was needed."""
    target, final, undo = donor / name, checkout / name, None
    if not copy and target.name in CLONED_DIRECTORIES - LINKED_DIRECTORIES:  # Also when it is gone by now.
        raise OSError(errno.ENOTSUP, "Cannot clone this folder", str(target))
    if not copy and not target.exists():
        raise FileNotFoundError(errno.ENOENT, "Gone from the original checkout", str(target))
    shown = name + "/" if copy else name  # A pattern such as `node_modules/` does not match a link.
    try:
        hidden = not visible(checkout, [shown])
        if copy and not hidden:
            ignore_itself(copy)
        elif not hidden:
            undo = exclude(checkout, [name])
            if visible(checkout, [shown]):
                raise OSError(errno.EPERM, "Cannot hide this path from Git", name)
        with parent(checkout, final) as held:
            if copy:
                move(copy, final.name, held)
            else:
                os.symlink(target, final.name, dir_fd=held)
    except Exception:
        if undo:
            undo()
        raise
    return undo


class Made:
    """What `link_shared` did, for undoing it after a failed creation."""
    def __init__(self):
        self.clones = {}  # Path -> identity, for `discard`.
        self.excluded = []  # Functions that take a line out of info/exclude again.

    def show(self):
        """Take the lines out of info/exclude, once the worktree is gone."""
        while self.excluded:
            self.excluded.pop()()


def link_shared(donor, checkout, notes=None, made=None):
    """Clone or symlink each shared path into the new worktree, where its folder exists and nothing is there yet.
    Returns the paths it placed, all hidden from Git; those that are symlinks are shared with the donor. It never
    raises: a path it cannot place, or cannot hide from Git, is left out. Clones are prepared in a folder beside the
    worktree, so an unfinished one never appears in it; `notes` says when that folder could not be deleted. `made`
    receives what a failed creation has to undo."""
    checkout, made = Path(checkout), made or Made()
    placed, staging = [], None
    try:
        donor, inside = Path(donor).resolve(), checkout.resolve()

        def free(name):
            """Whether the path can be filled. A tracked symlinked folder could lead outside the worktree; never write
            there."""
            final = inside / name
            return (final.parent.is_dir() and not os.path.lexists(final)
                    and final.parent.resolve().is_relative_to(inside))
        names, copies = [name for name in shared_paths(donor, checkout) if free(name)], {}
        try:
            staging = Path(tempfile.mkdtemp(prefix=f".{checkout.name}-", dir=inside.parent))
            copies = stage(donor, inside, names, staging)
        except Exception:
            pass  # Nothing can be cloned then, but the rest can still be linked.
        for name in names:
            try:
                copy = copies.get(name)
                original = identity(copy) if copy else None
                if free(name):
                    undo = place(donor, inside, name, copy)
                    placed.append(name)
                    if undo:
                        made.excluded.append(undo)
                    if copy:
                        made.clones[checkout / name] = original
            except Exception:
                continue
    except Exception:
        pass  # Keep whatever was placed before discovery failed.
    finally:  # Also when interrupted.
        if staging:
            try:
                remove(staging)
            except Exception:
                if notes is not None:
                    notes.append(f"Could not delete Meridian's temporary folder {staging}. It is safe to delete.")
    return placed


def visible(checkout, names):
    """The names Git would show as untracked. When Git cannot answer, every name counts as shown."""
    try:
        return [name for name in names if git(checkout, "check-ignore", "-q", "--", name).returncode != 0]
    except Exception:
        return list(names)


def ignore_itself(folder):
    """Hide a clone from Git with a .gitignore of its own, as virtualenvs do. A line in info/exclude would hide the same
    path in every other checkout of the repository, and stay when this worktree is gone."""
    file = folder / ".gitignore"
    data = b""
    if os.path.lexists(file):
        data = file.read_bytes() if file.is_file() else b""
        os.unlink(file)  # It can be a link.
    file.write_bytes(data + b"\n*\n")  # The last match wins.


def literal(name):
    """An info/exclude pattern that matches exactly this repository-relative path."""
    escaped = re.sub(r"([\\*?\[\]])", r"\\\1", name)
    stripped = escaped.rstrip(" ")
    return "/" + stripped + "\\ " * (len(escaped) - len(stripped))


def exclude(checkout, names):
    """A pattern such as `node_modules/` matches directories only, not a symlink. Append exact paths to
    info/exclude, which lives in the shared Git directory and so applies to every checkout of the repository. Returns a
    function that takes the lines out again, unless the file has changed since."""
    path = output(checkout, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude")
    if not path:
        raise ValueError("Git did not report its info/exclude path.")
    file = Path(path)
    data = file.read_bytes() if file.exists() else b""
    present = set(data.decode("utf-8", "surrogateescape").splitlines())
    lines = [literal(name) for name in names if literal(name) not in present]
    added = b""
    if lines:
        added = (b"\n" if data and not data.endswith(b"\n") else b"") + "\n".join(lines).encode(
            "utf-8", "surrogateescape") + b"\n"
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("ab") as handle:
            handle.write(added)

    def undo():
        if added and file.read_bytes() == data + added:
            os.truncate(file, len(data))
    return undo


def guide(metadata):
    """Agent guidance about how this worktree was prepared."""
    text = ""
    links = metadata.get("sharedLinks") or []
    if links:
        text += (f"\nMeridian linked these ignored paths in this worktree to the original checkout at "
                 f"{metadata.get('repository')}: {', '.join(links)}. They are shared with that checkout and other "
                 "workstreams, so changes there affect all of them.")
        if any(PurePosixPath(name).name in LINKED_DIRECTORIES for name in links):
            text += (" Before any install or clean install (such as npm ci) in a folder with a linked node_modules, "
                     "remove only the link with `rm node_modules`: no trailing slash and no -r, which would empty the "
                     "original checkout's folder through the link.")
    clones = metadata.get("clonedDirectories") or []
    if clones:
        text += (f"\nMeridian cloned these ignored folders into this worktree from the original checkout at "
                 f"{metadata.get('repository')}: {', '.join(clones)}. They are separate copies, so installing, "
                 "rebuilding or deleting there leaves that checkout and other workstreams alone, with two limits. Any "
                 ".env file inside, or link to one, still leads to the original. And a build cache or script can "
                 "record absolute paths into the original checkout, as CMakeCache.txt does, which a tool may then read "
                 "or write: if a build mentions that checkout, delete the clone and rebuild. "
                 "Links into the original now lead to the "
                 "same path in this worktree, and are broken if nothing is there; links to anywhere outside it are "
                 "unchanged. The copies match the original checkout, not necessarily this branch, so install or "
                 "rebuild when the lockfile differs.")
        if any(PurePosixPath(name).name == ".venv" for name in clones):
            text += (" In a cloned .venv, activate, the commands in bin and editable installs were changed to use this "
                     "worktree; scripts elsewhere in it were not.")
    if metadata.get("worktreeSetupNote"):
        text += "\n" + metadata["worktreeSetupNote"] + " Tell the owner in your first reply."
    return text
