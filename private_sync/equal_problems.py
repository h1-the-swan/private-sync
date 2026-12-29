"""Show problems and notes that differ only in the place they are about once."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from private_sync.git_directory_copy import ABOUT_GIT_DIRECTORY
from private_sync.paths import display_path, printable
from private_sync.plan import MISSING_WORKTREE
from private_sync.project import UNLISTED_CHECKOUT
from private_sync.saved_state import GIT_STATE

_MAX_GROUPS = 20
MAX_PLACES = 5
# Where nothing else has the whole list.
MAX_PLACES_ONLY_HERE = 20
_ITSELF = "the Project itself"
_OTHER_NAMES = (
    "This names a path or object of the first one here. The others have their own:"
)

# Messages with these codes start with what they are about. The rest, from here on, can
# be the same for several.
_AFTER_SUBJECT = {
    GIT_STATE: " isn't saved: ",
    MISSING_WORKTREE: ": ",
    UNLISTED_CHECKOUT: ": ",
}
_OBJECT_ID = re.compile(
    r"(?<![0-9a-zA-Z])(?:[0-9a-f]{40}(?:[0-9a-f]{24})?"
    r"|[0-9a-f]{2}/[0-9a-f]{38}(?:[0-9a-f]{24})?)(?![0-9a-zA-Z])"
)
# So that a path isn't found at the start of a longer name.
_NAME_ENDS = r"(?![\w-]|\.\w)"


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
        _, message = _split(problem)
        key = (problem.code, _without_names(message, problem.path))
        groups.setdefault(key, []).append(problem)
    return list(groups.values())


def describe_problems(
    problems: Iterable[Problem], *, all_listed_in: str = "", limit: int = MAX_PLACES
) -> list[str]:
    """An item for each message, without what could control a terminal.

    An item has one line for the message and one for each place, with at
    most `limit` places. `all_listed_in` is where to look for the others.
    """
    groups = group_equal(problems)
    shown = [_describe(group, limit, all_listed_in) for group in groups[:_MAX_GROUPS]]
    more = sum(it.number for group in groups[_MAX_GROUPS:] for it in group)
    if more:
        shown.append(_and_more(more, all_listed_in))
    return list(map(printable, shown))


def problems_in_markdown(problems: Iterable[Problem]) -> list[str]:
    """All problems with all of their places, as a list in Markdown."""
    return [
        "- " + _describe(group).replace("\n", "\n  ") for group in group_equal(problems)
    ]


def _describe(
    group: list[Problem], limit: int | None = None, all_listed_in: str = ""
) -> str:
    if len(group) == 1:
        return str(group[0])
    messages = [_split(problem)[1] for problem in group]
    lines = [messages[0]]
    if len(set(messages)) > 1:
        lines.append(_OTHER_NAMES)
    shown = group[:limit]
    lines += [f"- {_split(problem)[0] or _ITSELF}" for problem in shown]
    more = sum(problem.number for problem in group[len(shown) :])
    if more:
        lines.append(_and_more(more, all_listed_in))
    return "\n".join(lines)


def _and_more(number: int, all_listed_in: str) -> str:
    where = f", all listed in {all_listed_in}" if all_listed_in else ""
    return f"and {number:,} more{where}"


def _split(problem: Problem) -> tuple[str, str]:
    """The place, also of a subject that the message starts with, and the rest."""
    separator = _AFTER_SUBJECT.get(problem.code)
    if separator is not None:
        subject, found, reason = problem.message.partition(separator)
        if found:
            return (
                join_places(problem.place, subject),
                f"{separator.lstrip(': ')}{reason}",
            )
    return problem.place, problem.message


def _without_names(message: str, path: str) -> str:
    """The message with the same text for every path of the place and every object."""
    # There can be a problem for each of many files, and a pattern for each is slow.
    if path.strip("/") and path in message:
        message = re.sub(re.escape(path) + _NAME_ENDS, "<path>", message)
    if ".git/modules/" in message:
        # git keeps the git directory of a submodule under its name, which is its path.
        parts = path.strip("/").split("/")
        names = "|".join(re.escape("/".join(parts[i:])) for i in range(len(parts)))
        directory = rf"(?:\.\./)*\.git/modules/(?:{names}){_NAME_ENDS}"
        message = re.sub(directory, "<git directory>", message)
    return _OBJECT_ID.sub("<object>", message)
