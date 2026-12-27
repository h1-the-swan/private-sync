"""Check names in an Archive the way git does, before they reach a git command."""

from __future__ import annotations

import re
import unicodedata

# What `git check-ref-format` refuses. Every part of the name is looked at on its own.
_BAD_IN_REF = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|\.$")
_BAD_REF_PART = re.compile(r"\.|.*\.lock$|$", re.DOTALL)


def is_ref_name(name: str) -> bool:
    """Whether git allows a full name of a ref."""
    is_bad = _BAD_IN_REF.search(name) or any(
        map(_BAD_REF_PART.match, name.removeprefix("refs/").split("/"))
    )
    return name.startswith("refs/") and not is_bad


def is_remote_name(name: str) -> bool:
    """Whether a remote can have a name.

    git makes the same check in `git remote add`, but not when it reads its config. It
    also passes the name to commands such as `git fetch`, without a `--` before it, so
    this refuses names that git would take for an option.
    """
    return not name.startswith("-") and is_ref_name(f"refs/remotes/{name}/main")


# In plain ASCII, as nearly all names are. The second is a short name on Windows drives.
_LIKE_GIT = re.compile(r"(?:\.git|git~1)[. ]*(?::.*)?", re.IGNORECASE | re.DOTALL)


def plain_name(name: str) -> str:
    """The simplest name that some file system could take this one for.

    Case, invisible characters, what follows a colon, and dots or spaces at the end make
    no difference on some.
    """
    visible = (letter for letter in name if unicodedata.category(letter) != "Cf")
    return "".join(visible).partition(":")[0].rstrip(". ").casefold()


def is_git_name(name: str) -> bool:
    """Whether a file system could take this for the name `.git`."""
    if name.isascii():
        return _LIKE_GIT.fullmatch(name) is not None
    return plain_name(name) in (".git", "git~1")


def git_name_in(path: str) -> str | None:
    """The part of a path up to the first such name, or None if it has none."""
    if path.isascii() and "git" not in path.lower():
        return None
    parts = path.split("/")
    for number, part in enumerate(parts, start=1):
        if is_git_name(part):
            return "/".join(parts[:number])
    return None


def is_refused_in_index(path: str) -> bool:
    """Whether git with its usual settings refuses a path for such a name in it.

    Some repositories have one nevertheless. That can't be `.git` itself, in upper or
    lower case, which no git lets into an index. A backslash separates directories on
    Windows.
    """
    if ".git" in path.lower().split("/"):
        return False
    return git_name_in(path.replace("\\", "/")) is not None
