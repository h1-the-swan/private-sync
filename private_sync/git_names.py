"""Check names in an Archive the way git does, before they reach a git command."""

from __future__ import annotations

import re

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
