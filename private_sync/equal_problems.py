"""Show problems and notes that differ only in the place they are about once."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from private_sync.checkout import CheckoutScan, Notice
from private_sync.git_directory_copy import ABOUT_GIT_DIRECTORY
from private_sync.paths import display_path, printable
from private_sync.plan import MISSING_WORKTREE
from private_sync.project import UNLISTED_CHECKOUT
from private_sync.saved_state import GIT_STATE

_MAX_GROUPS = 20
_MAX_PLACES = 5
# Where nothing else has the whole list.
_MAX_PLACES_ONLY_HERE = 20
_ITSELF = "the Project itself"
_OTHER_NAMES = (
    "This names a path or object of the first one here. The others have their own:"
)

# Messages with these codes start with what they are about, up to a separator. The rest
# can be the same for several, and then has this in place of the subject. That is the
# same in Archives of older versions.
_AFTER_SUBJECT = {
    GIT_STATE: (" isn't saved: ", "some of git's state isn't saved: "),
    MISSING_WORKTREE: (": ", ""),
    UNLISTED_CHECKOUT: (": ", ""),
}
_OBJECT_ID = re.compile(
    r"(?<![0-9a-zA-Z])(?:[0-9a-f]{40}(?:[0-9a-f]{24})?"
    r"|[0-9a-f]{2}/[0-9a-f]{38}(?:[0-9a-f]{24})?)(?![0-9a-zA-Z])"
)
# So that a path isn't found at the start of a longer name.
_NAME_ENDS = re.compile(r"(?![\w-]|\.\w)")
_MODULES = ".git/modules/"
# An Archive can have messages and paths of any length, so the work for one is limited.
_MAX_MODULES = 3
_MAX_NAME_PARTS = 100


@dataclass(frozen=True, slots=True)
class Problem:
    """A message for people, and the place it is about.

    `place` is ready to be shown, and "" for the whole Project. `path` is the absolute
    path of the place, if it is known, which messages of git can repeat. `number` is how
    many problems this stands for.
    """

    message: str
    place: str = ""
    path: str = ""
    code: str = ""
    number: int = 1

    def __str__(self) -> str:
        return f"{self.place}: {self.message}" if self.place else self.message


def problem_of_project(
    code: str, message: str, root: Path, *, is_copied: bool
) -> Problem:
    """What concerns a whole Project. If its git directory is copied, a message about
    that names the Project."""
    path = str(root)
    names_it = is_copied and code in ABOUT_GIT_DIRECTORY
    return Problem(message, display_path(path) if names_it else "", path, code)


def problem_of_checkout(
    notice: Notice, scan: CheckoutScan, place: str, number: int = 1
) -> Problem:
    """What concerns a Checkout or something in it. `place` is as in `Problem`."""
    path = str(scan.root / notice.path)
    return Problem(notice.message, place, path, notice.code, number)


def join_places(*places: str) -> str:
    """One place from the parts that aren't empty, the outermost first."""
    return ": ".join(filter(None, places))


def group_equal(problems: Iterable[Problem]) -> list[list[Problem]]:
    """Put problems together that differ only in their place, in the order of the first.

    git's messages can repeat the path of the repository, or name an object by its id.
    Those don't make a difference, and anything else does.
    """
    groups: dict[tuple[str, str], list[Problem]] = {}
    for problem in problems:
        message = _split(problem)[1]
        key = (problem.code, _without_names(message, problem.path))
        groups.setdefault(key, []).append(problem)
    return list(groups.values())


def describe_problems(
    problems: Iterable[Problem], *, all_listed_in: str = ""
) -> list[str]:
    """An item for each message, without what could control a terminal.

    An item has the message and then a line for each place. `all_listed_in` is where to
    look for the places that are cut off. Without it, more of them are shown.
    """
    limit = _MAX_PLACES if all_listed_in else _MAX_PLACES_ONLY_HERE
    groups = group_equal(problems)
    shown = [_describe(group, limit, all_listed_in) for group in groups[:_MAX_GROUPS]]
    more = sum(it.number for group in groups[_MAX_GROUPS:] for it in group)
    if more:
        shown.append(_and_more(more, all_listed_in))
    return list(map(printable, shown))


def problems_in_markdown(problems: Iterable[Problem]) -> list[str]:
    """All problems with all of their places, as a list in Markdown. Every message that
    differs is there in full."""
    items = []
    for group in group_equal(problems):
        by_message: dict[str, list[Problem]] = {}
        for problem in group:
            by_message.setdefault(_split(problem)[1], []).append(problem)
        items += map(_describe, by_message.values())
    return ["- " + item.replace("\n", "\n  ") for item in items]


def _describe(
    group: list[Problem], limit: int | None = None, all_listed_in: str = ""
) -> str:
    first = group[0]
    if len(group) == 1:
        return str(first)
    parts = [_split(problem) for problem in group]
    if len({subject for subject, _ in parts}) == 1:
        lines = [first.message]
        places = [problem.place for problem in group]
    else:
        lines = [parts[0][1]]
        places = [
            join_places(problem.place, subject)
            for problem, (subject, _) in zip(group, parts, strict=True)
        ]
    if len({message for _, message in parts}) > 1:
        lines.append(_OTHER_NAMES)
    shown = places[:limit]
    lines += [f"- {place or _ITSELF}" for place in shown]
    more = sum(problem.number for problem in group[len(shown) :])
    if more:
        lines.append(_and_more(more, all_listed_in))
    return "\n".join(lines)


def _and_more(number: int, all_listed_in: str) -> str:
    where = f", all listed in {all_listed_in}" if all_listed_in else ""
    return f"and {number:,} more{where}"


def _split(problem: Problem) -> tuple[str, str]:
    """What a message is about, if it starts with that, and a message without it."""
    if problem.code in _AFTER_SUBJECT:
        separator, start = _AFTER_SUBJECT[problem.code]
        subject, found, reason = problem.message.partition(separator)
        if found:
            return subject, f"{start}{reason}"
    return "", problem.message


def _without_names(message: str, path: str) -> str:
    """The message with the same text for every path of the place and every object."""
    if _MODULES in message:
        message = _without_git_directory(message, path)
    if path.strip("/"):
        first, *others = message.split(path)
        parts = [first]
        for text in others:
            parts += ["<path>" if _NAME_ENDS.match(text) else path, text]
        message = "".join(parts)
    return _OBJECT_ID.sub("<object>", message)


def _without_git_directory(message: str, path: str) -> str:
    """git keeps the git directory of a submodule under its name, which is its path."""
    names = _ends_of(path)
    first, *others = message.split(_MODULES, _MAX_MODULES)
    parts = [first]
    for text in others:
        found = (it for it in names if text.startswith(it))
        name = next((it for it in found if _NAME_ENDS.match(text, len(it))), None)
        if name is None:
            parts += [_MODULES, text]
            continue
        before, end = parts[-1], len(parts[-1])
        while before.endswith("../", 0, end):
            end -= len("../")
        parts[-1] = before[:end]
        parts += ["<git directory>", text[len(name) :]]
    return "".join(parts)


def _ends_of(path: str) -> list[str]:
    """What a path ends with, from one of its last names on, the longest first."""
    last = path.strip("/").rsplit("/", _MAX_NAME_PARTS)[-_MAX_NAME_PARTS:]
    return ["/".join(last[i:]) for i in range(len(last)) if last[i]]
