"""Copy the git directory of a repository that git can't use.

Such an Archive has the git directory in `git/directory/`, where files have the names
that they had. Caches, locks and unfinished files are left out, and so are credentials.
Only an encrypted Archive has the keys of git-crypt.
Objects that the repository borrows from others, as a clone with `--shared` does, are
copied to where its own objects are.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive import ArchiveWriter, CopyResult, SavedFile
from private_sync.checkout import GIT_FAILED, Notice
from private_sync.git_names import is_git_name
from private_sync.git_settings import (
    read_settings,
    without_secret_lines,
    without_secrets,
    without_url_credentials,
    write_settings,
)
from private_sync.git_status import GitError
from private_sync.object_files import OBJECTS, borrowed_directories, is_object_file
from private_sync.paths import display_path
from private_sync.saved_state import (
    CONFIG,
    DOT_GIT,
    GIT_COPY,
    GIT_STATE,
    HOOKS,
    WORKTREE_CONFIG,
)

GIT_DIRECTORY_CHANGED = "git-directory-changed"
# If the git directory is copied, problems with these codes are about it. Those of the
# Project itself name no place, so its path is printed with them.
ABOUT_GIT_DIRECTORY = frozenset({GIT_DIRECTORY_CHANGED, GIT_FAILED, GIT_STATE})

_UNFINISHED = re.compile(r".*\.lock|.*\.sw[op]")
_CACHES = re.compile(
    r"gc\.(?:log|pid)|FETCH_HEAD|fsmonitor--daemon.*|lfs/(?:incomplete|tmp)"
)
# Passwords that git and other tools keep in the git directory.
_CREDENTIALS = re.compile(r"annex/creds|\.?(?:git-)?credentials")
_KEYS = re.compile(r"(?:(?:modules|worktrees)/.+/)?git-crypt")
_OBJECT_DIRECTORY = re.compile(r"(?:.+/)?objects(?:/(?:pack|[0-9a-f]{2}))?")
# These can have URLs with passwords in them, whatever their size is.
_LOGS = re.compile(r"(?:(?:modules|worktrees)/.+/)?logs/.*")
# Any other file is searched for them only if it is at most this long.
_MAX_TEXT = 10 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class _Item:
    """A file at `source` that is saved with the path `name` below `git/directory/`.

    `is_followed` means that the content is saved even if `source` is a symlink.
    """

    source: Path
    name: str
    is_followed: bool = False


@dataclass
class GitDirectoryCopy:
    """What an Archive has of a git directory that git can't use, and why it can't.

    `files` is by path in the Archive. `without_secrets` names files that were saved
    without a password or token, and those left out because they are one.
    """

    reason: str
    files: dict[str, SavedFile] = field(default_factory=dict)
    without_secrets: list[str] = field(default_factory=list)


def git_directory_size(git_directory: Path, leave_out: Collection[Path] = ()) -> int:
    """The bytes that a copy in an encrypted Archive takes. Raises OSError if nothing
    can be read."""
    total = 0
    for item in _Search(git_directory, leave_out, with_keys=True).items():
        try:
            info = os.stat(item.source, follow_symlinks=item.is_followed)
        except OSError:
            continue
        total += info.st_size
    return total


def save_git_directory(
    git_directory: Path,
    leave_out: Collection[Path],
    copy: GitDirectoryCopy,
    writer: ArchiveWriter,
    temporary: Path,
    into: str = "",
    *,
    with_keys: bool,
) -> list[Notice]:
    """Write the files of a git directory to an Archive, and return the problems.

    `into` is the directory of a nested repository in the Archive.

    `leave_out` are directories in it that belong to something else, such as Checkouts.
    `temporary` is a new directory for files that are changed before they are saved.
    `with_keys` is whether to save the keys of git-crypt.
    """
    problems: dict[str, Notice] = {}
    secrets: set[str] = set()
    changed: list[str] = []
    done: set[str] = set()
    # `git gc` puts objects into new files, which the second search finds.
    for _ in range(2):
        search = _Search(git_directory, leave_out, with_keys=with_keys)
        for item in search.items():
            if item.name in done:
                continue
            done.add(item.name)
            if any(map(is_git_name, item.name.split("/"))):
                reason = "it has a name that only a git directory may have"
                problems[item.name] = _not_saved(item.name, reason)
                continue
            result, has_secrets = _save(item, writer, temporary, into)
            if has_secrets:
                secrets.add(item.name)
            if result.saved is not None:
                copy.files[f"{GIT_COPY}/{item.name}"] = result.saved
            if result.notice is not None:
                changed.append(f"{display_path(item.name)} {result.notice.message}")
        secrets |= search.credentials
        for name in search.unreadable:
            problems[name] = _not_saved(name, "it can't be read")
    copy.without_secrets = sorted(secrets)
    found = [problems[name] for name in sorted(problems)]
    if changed:
        more = f", and {len(changed) - 1:,} more like this" if len(changed) > 1 else ""
        message = f"the copy of the git directory is incomplete: {changed[0]}{more}"
        found.append(Notice(GIT_DIRECTORY_CHANGED, "", message))
    return found


def _not_saved(name: str, reason: str) -> Notice:
    message = f"{display_path(name)} in the git directory isn't saved: {reason}"
    return Notice(GIT_STATE, "", message)


class _Search:
    """Finds what to copy. `unreadable` are directories, and `credentials` the names of
    what is left out because it is a secret."""

    def __init__(
        self, git_directory: Path, leave_out: Collection[Path], *, with_keys: bool
    ) -> None:
        self._with_keys = with_keys
        self.unreadable: set[str] = set()
        self.credentials: set[str] = set()
        self._root = git_directory
        self._leave_out = {str(path) for path in leave_out} - {str(git_directory)}

    def items(self) -> Iterator[_Item]:
        if not self._root.is_dir():
            if os.path.lexists(self._root):
                yield _Item(self._root, DOT_GIT)
            return
        own_objects: set[str] = set()
        to_visit = [""]
        while to_visit:
            directory = to_visit.pop()
            for entry in self._entries(directory):
                name = f"{directory}/{entry.name}" if directory else entry.name
                if not self._is_wanted(name, entry.path):
                    continue
                # `git-new-workdir` makes a git directory whose parts are symlinks.
                is_part = not directory or name == "logs/refs"
                follows = entry.is_symlink() and is_part and name != HOOKS
                try:
                    mode = entry.stat(follow_symlinks=follows).st_mode
                except OSError:  # It leads nowhere, or has vanished.
                    follows, mode = False, stat.S_IFLNK
                if stat.S_ISDIR(mode):
                    to_visit.append(name)
                elif stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                    own_objects.add(name)
                    yield _Item(Path(entry.path), name, follows)
        for place in borrowed_directories(self._root / OBJECTS):
            for dirpath, _, filenames in os.walk(place):
                for filename in filenames:
                    source = Path(dirpath, filename)
                    object_name = str(source.relative_to(place))
                    name = f"{OBJECTS}/{object_name}"
                    if is_object_file(object_name) and name not in own_objects:
                        own_objects.add(name)
                        yield _Item(source, name, True)

    def _entries(self, directory: str) -> list[os.DirEntry[str]]:
        try:
            with os.scandir(self._root / directory) as found:
                return sorted(found, key=lambda entry: entry.name)
        except FileNotFoundError:
            return []
        except OSError:
            self.unreadable.add(f"{directory}/")
            return []

    def _is_wanted(self, name: str, place: str) -> bool:
        if place in self._leave_out:
            return False
        is_key = _KEYS.fullmatch(name) and not self._with_keys
        if is_key or _CREDENTIALS.fullmatch(name):
            self.credentials.add(name)
            return False
        parts = name.split("/")
        if parts[0] == HOOKS or (parts[0] == "modules" and HOOKS in parts):
            return not name.endswith(".sample")
        in_objects = parts[0] == OBJECTS or (parts[0] == "modules" and OBJECTS in parts)
        if in_objects:
            # The rest there is caches, and `info/alternates`, which leads elsewhere.
            inside = name.rpartition(f"{OBJECTS}/")[2]
            return is_object_file(inside) or bool(_OBJECT_DIRECTORY.fullmatch(name))
        return not (_UNFINISHED.fullmatch(name) or _CACHES.fullmatch(name))


def _save(
    item: _Item, writer: ArchiveWriter, temporary: Path, top: str
) -> tuple[CopyResult, bool]:
    """Copy one file, and return whether passwords or tokens were taken out of it."""
    clean = _without_credentials(item, temporary)
    source = item.source
    if clean is not None or item.is_followed or item.name == DOT_GIT:
        # The file gets another content or name than it has.
        source = temporary / "changed" / item.name
        source.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(item.source, source, follow_symlinks=item.is_followed)
        except OSError:
            source = item.source  # The writer says what is wrong with it.
        else:
            if clean is not None:
                source.chmod(0o600)
                source.write_bytes(clean)
    into = "/".join(filter(None, (top, GIT_COPY, item.name.rpartition("/")[0])))
    return writer.copy(source.parent, source.name, into), clean is not None


def _without_credentials(item: _Item, temporary: Path) -> bytes | None:
    """The content without passwords and tokens, or None if there are none in it."""
    parts = item.name.split("/")
    is_data = not {OBJECTS, HOOKS, "git-crypt"}.isdisjoint(parts)
    if is_data or parts[0] in ("lfs", "annex"):
        return None
    try:
        info = os.stat(item.source, follow_symlinks=item.is_followed)
        is_long = info.st_size > _MAX_TEXT and not _LOGS.fullmatch(item.name)
        if not stat.S_ISREG(info.st_mode) or is_long:
            return None
        content = item.source.read_bytes()
    except OSError:
        return None
    if parts[-1] in (CONFIG, WORKTREE_CONFIG):
        clean = _clean_config(item.source, content, temporary)
    elif b"\0" in content:
        return None
    else:
        clean = without_url_credentials(content)
    return clean if clean != content else None


def _clean_config(place: Path, content: bytes, temporary: Path) -> bytes:
    try:
        settings, changed = without_secrets(read_settings(place, isolated=True))
        if not changed:
            return content
        file = temporary / "config"
        file.unlink(missing_ok=True)
        write_settings(file, settings)
        return file.read_bytes()
    except GitError:  # The config is part of what is damaged.
        return without_secret_lines(content)
