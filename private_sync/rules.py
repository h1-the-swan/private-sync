"""Read a Project's Rules, and find the Rule that decides a path."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

from private_sync.errors import (
    OLD_IGNORE_FILE,
    RULES_INVALID,
    RULES_UNREADABLE,
    CodedError,
)
from private_sync.layers import HISTORY, LAYERS, NEVER, Rule
from private_sync.old_ignore_file import conversion_message
from private_sync.paths import display_path

RULES_FILE_NAME = ".private-sync-rules"

_DESTINATIONS = {
    NEVER: None,
    **{layer.name: layer.name for layer in LAYERS if layer != HISTORY},
}
_BYTE_ORDER_MARK = b"\xef\xbb\xbf"


class RulesError(CodedError):
    """The Rules can't be used. The message names each line that is wrong."""


class Rules:
    """The Rules of a Project, in the order of their lines.

    `text` is what they were read from, and `source` names where that came from. Paths
    are relative to a Checkout, with "/", and patterns are compared with their bytes, as
    git does.
    """

    def __init__(
        self, text: str = "", source: str = RULES_FILE_NAME, rules: Iterable[Rule] = ()
    ) -> None:
        self.text = text
        self.source = source
        self.rules = tuple(rules)
        self._latest_first = [
            (rule, _Pattern(rule.pattern)) for rule in reversed(self.rules)
        ]

    def match(self, path: str, *, is_directory: bool = False) -> Rule | None:
        """The last Rule that matches a path or a directory above it."""
        rule: Rule | None = None
        for index, character in enumerate(path):
            if character == "/":
                rule = self.match_entry(path[:index], is_directory=True, above=rule)
        return self.match_entry(path, is_directory=is_directory, above=rule)

    def match_entry(
        self, path: str, *, is_directory: bool, above: Rule | None
    ) -> Rule | None:
        """Like `match`, given the Rule that decides the directory the path is in."""
        encoded = os.fsencode(path)
        for rule, pattern in self._latest_first:
            if above is not None and rule.line <= above.line:
                break
            if pattern.matches(encoded, is_directory):
                return rule
        return above

    def may_include_below(self, directory: str, decided_by: Rule | None) -> bool:
        """Whether a Rule could put something below an Ignored directory in a Layer.

        `decided_by` is the Rule for the directory itself, if any. Only a later one can
        override it. The answer is False only if that is certain.
        """
        encoded = os.fsencode(directory)
        for rule, pattern in self._latest_first:
            if decided_by is not None and rule.line <= decided_by.line:
                break
            if rule.layer is not None and pattern.may_match_below(encoded):
                return True
        return False

    def may_match_below(self, directory: str) -> bool:
        """Whether any Rule could match something below a directory."""
        encoded = os.fsencode(directory)
        return any(
            pattern.may_match_below(encoded) for _, pattern in self._latest_first
        )


def load_rules(directory: Path) -> Rules:
    """Read the Rules file in a directory. Without one, there are no Rules.

    Raises RulesError if it can't be used, or if the directory has only the ignore file
    of an older version. With both, `unused_file_message` in `old_ignore_file.py` says
    that the old one has no effect.
    """
    path = directory / RULES_FILE_NAME
    if not os.path.lexists(path):
        old_file = conversion_message(directory, RULES_FILE_NAME)
        if old_file is not None:
            raise RulesError(old_file, OLD_IGNORE_FILE)
        return Rules()
    if not path.is_file():
        message = f"can't read {display_path(str(path))}: not a file"
        raise RulesError(message, RULES_UNREADABLE)
    return parse_rules(_read(path))


def read_rules(source: str) -> Rules:
    """Read Rules from a file named on the command line, or from stdin for "-".

    Raises RulesError.
    """
    if source == "-":
        return parse_rules(sys.stdin.buffer.read(), "standard input")
    return parse_rules(_read(Path(source)), display_path(source))


def exact_pattern(path: str) -> str | None:
    """A pattern that matches one path in each Checkout and nothing else.

    A path that ends in "/" is a directory. Without it, the pattern matches a file or a
    directory. Returns None for a path that can't be shown as plain text on one line.
    """
    if not path.isprintable():
        return None
    escaped = re.sub(r"([\\*?\[])", r"\\\1", path)
    name = escaped.rstrip(" ")
    return "/" + name + "\\ " * (len(escaped) - len(name))


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        reason = exc.strerror or exc
        message = f"can't read {display_path(str(path))}: {reason}"
        raise RulesError(message, RULES_UNREADABLE) from exc


def parse_rules(content: bytes, source: str = RULES_FILE_NAME) -> Rules:
    """Read Rules from the content of a file. Raises RulesError.

    Each line is a Layer name or `never`, then a pattern. Everything after the space
    between them is read like a line of a `.gitignore` file.
    """
    rules: list[Rule] = []
    errors: list[str] = []
    lines = content.removeprefix(_BYTE_ORDER_MARK).split(b"\n")
    for number, line in enumerate(lines, start=1):
        words = line.removesuffix(b"\r").lstrip(b" \t")
        if not words.strip(b" \t") or words.startswith(b"#"):
            continue
        name = os.fsdecode(re.split(rb"[ \t]", words, maxsplit=1)[0])
        rest = words[len(os.fsencode(name)) :].lstrip(b" \t")
        pattern = os.fsdecode(_without_trailing_spaces(rest))
        problem = _problem(name, pattern)
        if problem is not None:
            errors.append(f"line {number}: {problem}")
        else:
            rules.append(Rule(number, _DESTINATIONS[name], pattern))
    if errors:
        message = "\n  ".join([f"can't use the Rules in {source}:", *errors])
        raise RulesError(message, RULES_INVALID)
    return Rules(os.fsdecode(content), source, rules)


def _problem(name: str, pattern: str) -> str | None:
    """What is wrong with a line, or None."""
    if name == HISTORY.name:
        return (
            f"`{name}` can't be a destination, because it holds only what is "
            "committed or staged in git"
        )
    if name not in _DESTINATIONS:
        *others, last = _DESTINATIONS
        return (
            f"{display_path(name)} isn't a Layer. A line starts with "
            f"{', '.join(others)} or {last}, followed by a pattern"
        )
    if not pattern:
        return f"there is no pattern after `{name}`"
    if pattern.startswith("!"):
        return (
            "a pattern can't start with `!`. To bring a path back, name the Layer it "
            f"should be in, as in `small-private {display_path(pattern[1:])}`. For a "
            r"file name that starts with `!`, write `\!`"
        )
    return None


def _without_trailing_spaces(line: bytes) -> bytes:
    r"""Remove the spaces at the end of a line, except after a backslash."""
    return re.match(rb"(?:\\.?|[^\\ ]| +(?=[^ ]))*", line, re.DOTALL)[0]


# What follows translates git's `wildmatch.c` and `match_pathname` to regular
# expressions. `tests/test_rules.py` compares the result with `git check-ignore`.

_SLASH = ord("/")
_BACKSLASH = ord("\\")
_NO_MATCH = b"(?!)"

_CHARACTER_CLASSES = {
    b"alnum": rb"[0-9A-Za-z]",
    b"alpha": rb"[A-Za-z]",
    b"blank": rb"[ \t]",
    b"cntrl": rb"[\x00-\x1f\x7f]",
    b"digit": rb"[0-9]",
    b"graph": rb"[!-~]",
    b"lower": rb"[a-z]",
    b"print": rb"[ -~]",
    b"punct": rb"[!-/:-@\[-`{-~]",
    b"space": rb"[ \t\n\r]",
    b"upper": rb"[A-Z]",
    b"xdigit": rb"[0-9A-Fa-f]",
}


class _Pattern:
    def __init__(self, pattern: str) -> None:
        text = os.fsencode(pattern)
        self._only_directories = text.endswith(b"/")
        text = text.removesuffix(b"/")
        self._is_name = b"/" not in text
        regex, prefixes = _translate(text.removeprefix(b"/"))
        self._regex = re.compile(regex, re.DOTALL)
        self._below = re.compile(b"|".join(prefixes) or _NO_MATCH, re.DOTALL)

    def matches(self, path: bytes, is_directory: bool) -> bool:
        if self._only_directories and not is_directory:
            return False
        if self._is_name:
            path = path[path.rfind(b"/") + 1 :]
        return self._regex.fullmatch(path) is not None

    def may_match_below(self, directory: bytes) -> bool:
        return self._is_name or self._below.fullmatch(directory + b"/") is not None


def _translate(pattern: bytes) -> tuple[bytes, list[bytes]]:
    """A regular expression for a pattern, and one for each way to split it at a "/".

    The second kind match a directory, with a "/" at the end, that can hold a match.
    """
    regex = b""
    prefixes: list[bytes] = []
    first_special = re.match(rb"[^*?\[\\]*", pattern).end()
    position = 0
    while position < len(pattern):
        byte = pattern[position]
        if byte == ord("*"):
            end = re.compile(rb"\*+").match(pattern, position).end()
            # git matches the text before the first wildcard separately, so `**` right
            # after it counts as being at the start.
            starts_part = position in (0, first_special) or (
                pattern[position - 1] == _SLASH
            )
            ends_part = re.compile(rb"\\?/|\Z").match(pattern, end) is not None
            if end - position == 1 or not (starts_part and ends_part):
                regex += rb"[^/]*"
            elif pattern[end : end + 1] == b"/":
                regex += rb"(?:.*/)?"
                prefixes.append(regex)
                end += 1
            else:
                regex += rb".*"
                prefixes.append(regex)
            position = end
        elif byte == ord("?"):
            regex += rb"[^/]"
            position += 1
        elif byte == ord("["):
            found = _translate_class(pattern, position + 1)
            if found is None:
                return _NO_MATCH, []
            part, position = found
            regex += part
        else:
            if byte == _BACKSLASH:
                position += 1
                if position == len(pattern):
                    return _NO_MATCH, []
            regex += re.escape(pattern[position : position + 1])
            if pattern[position] == _SLASH:
                prefixes.append(regex)
            position += 1
    return regex, prefixes


def _translate_class(pattern: bytes, position: int) -> tuple[bytes, int] | None:
    """Translate a character class, from after its "[".

    Returns the regular expression and the position after the class, or None if the
    class makes the whole pattern invalid.
    """
    negated = pattern[position : position + 1] in (b"!", b"^")
    position += negated
    members: set[int] = set()
    start: int | None = None  # The byte that a following "-" starts a range from.
    first = position
    while position < len(pattern):
        byte = pattern[position]
        if byte == ord("]") and position > first:
            if negated:
                members = set(range(256)) - members
            members.discard(_SLASH)
            escaped = b"".join(b"\\x%02x" % member for member in sorted(members))
            return b"[%s]" % escaped if escaped else _NO_MATCH, position + 1
        next_byte = pattern[position + 1 : position + 2]
        if byte == ord("-") and start is not None and next_byte not in (b"", b"]"):
            position += 1
            if pattern[position] == _BACKSLASH:
                position += 1
                if position == len(pattern):
                    return None
            members.update(range(start, pattern[position] + 1))
            start = None
        elif byte == ord("[") and next_byte == b":":
            end = pattern.find(b"]", position + 2)
            if end == -1:
                return None
            name = pattern[position + 2 : end]
            if name.endswith(b":"):
                members_of_class = _CHARACTER_CLASSES.get(name[:-1])
                if members_of_class is None:
                    return None
                members.update(_bytes_matching(members_of_class))
                start = None
                position = end
            else:
                members.add(byte)
                start = byte
        else:
            if byte == _BACKSLASH:
                position += 1
                if position == len(pattern):
                    return None
            start = pattern[position]
            members.add(start)
        position += 1
    return None


def _bytes_matching(regex: bytes) -> Iterator[int]:
    return (byte for byte in range(256) if re.fullmatch(regex, bytes([byte])))
