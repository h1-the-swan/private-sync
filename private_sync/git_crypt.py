"""Save and restore the keys of git-crypt, which are files in the git directory.

Anyone with such a key can read what git-crypt encrypts, so only an encrypted Archive
has them. Without them, nobody can read the files that aren't in it in the clear.
Everything here takes a git directory, and works for any repository.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive import CHANGED, ArchiveWriter, SavedFile
from private_sync.checkout import Notice
from private_sync.paths import display_path
from private_sync.saved_state import GIT_CRYPT_KEYS, GIT_DIRECTORY, GIT_STATE

GIT_CRYPT_KEY = "git-crypt-key-not-saved"

# git-crypt allows no other names, and calls the key without a name "default".
_KEY = re.compile(rf"{GIT_CRYPT_KEYS}/[A-Za-z0-9_-]{{1,128}}")


@dataclass
class SavedKeys:
    """What was written, by path in the git directory, and what couldn't be."""

    files: dict[str, SavedFile] = field(default_factory=dict)
    problems: list[Notice] = field(default_factory=list)


def has_keys(git_directory: Path) -> bool:
    # A directory that can't be read has some, for all that anyone knows.
    try:
        return any(os.scandir(git_directory / GIT_CRYPT_KEYS))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def worktree_notice(worktree: str) -> Notice:
    message = (
        f"the key of git-crypt that only the worktree {display_path(worktree)} has "
        "isn't saved, because the files there aren't. Make sure that you have a copy "
        "of it elsewhere"
    )
    return Notice(GIT_CRYPT_KEY, "", message)


def not_saved_notice() -> Notice:
    message = (
        "the key of git-crypt isn't saved, because the Archive isn't encrypted. Make "
        "sure that you have a copy of it elsewhere"
    )
    return Notice(GIT_CRYPT_KEY, "", message)


def save_keys(
    git_directory: Path, writer: ArchiveWriter, into: str = GIT_DIRECTORY
) -> SavedKeys:
    """Write the keys to the directory `into` of an Archive, which must be encrypted.

    A linked worktree can have keys of its own, in the git directory that is only for
    it. Raises OSError if the Archive can't be used.
    """
    result = SavedKeys()
    if not has_keys(git_directory):
        return result
    try:
        names = sorted(os.listdir(git_directory / GIT_CRYPT_KEYS))
    except OSError as exc:
        result.problems.append(_problem(GIT_CRYPT_KEYS, f"it can't be read: {exc}"))
        return result
    for name in names:
        path = f"{GIT_CRYPT_KEYS}/{name}"
        key = git_directory / path
        if not _KEY.fullmatch(path) or key.is_symlink() or not key.is_file():
            reason = "it isn't a plain file with a name that git-crypt uses"
            result.problems.append(_problem(path, reason))
            continue
        copied = writer.copy(git_directory, path, into)
        if copied.saved is not None:
            result.files[path] = copied.saved
        if copied.notice is not None:
            result.problems.append(_not_copied(path, copied.notice, copied.saved))
    return result


def _not_copied(path: str, notice: Notice, saved: SavedFile | None) -> Notice:
    """`notice` says what happened to the file, after its name."""
    if saved is None and notice.code != CHANGED:
        return _problem(path, f"it {notice.message}")
    message = f"{display_path(path)} in the git directory {notice.message}"
    return Notice(GIT_STATE, "", message)


def _problem(path: str, reason: str) -> Notice:
    message = f"{display_path(path)} in the git directory isn't saved: {reason}"
    return Notice(GIT_STATE, "", message)


def is_key_file(name: str, saved: SavedFile) -> bool:
    """Whether a file below `git/` in an Archive is a key by its name."""
    return saved.target is None and _KEY.fullmatch(name) is not None


def saved_keys(
    files: Mapping[str, SavedFile], directory: str = GIT_DIRECTORY
) -> list[str]:
    """The names of the keys below a directory for files of git in an Archive."""
    names = (path.removeprefix(f"{directory}/") for path in files)
    return sorted(name for name in names if _KEY.fullmatch(name))


def move_keys(source: Path, git_directory: Path) -> None:
    """Move the keys of a git directory, or of the copy of one in an unpacked Archive,
    to a new one, where only the user can read them. Anything else stays.

    There must be no symlinks in `source`."""
    keys = source / GIT_CRYPT_KEYS
    if not keys.is_dir():
        return
    for name in sorted(os.listdir(keys)):
        path = f"{GIT_CRYPT_KEYS}/{name}"
        key = source / path
        if _KEY.fullmatch(path) and key.is_file():
            place = git_directory / path
            place.parent.parent.mkdir(mode=0o700, exist_ok=True)
            place.parent.mkdir(mode=0o700, exist_ok=True)
            key.chmod(0o600)
            os.replace(key, place)
