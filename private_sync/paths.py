"""Write file names that may hold any byte as text."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path

_ESCAPES = {ord('"'): '\\"', ord("\\"): "\\\\", ord("\n"): "\\n", ord("\t"): "\\t"}


def absolute_path(path: Path) -> Path:
    """The path from the top, with the symlinks that the user came through."""
    if path.is_absolute():
        return path
    # A shell says here how the user got to the current directory.
    here = os.environ.get("PWD", "")
    with suppress(OSError):
        if os.path.isabs(here) and os.path.samefile(here, "."):
            return Path(here) / path
    return Path.cwd() / path


def quote_path(path: str) -> str:
    """Quote a path the way git does, as printable ASCII on one line."""
    return '"' + "".join(map(_escape_byte, os.fsencode(path))) + '"'


def display_path(path: str) -> str:
    """The path itself if it is plain printable text, and otherwise quoted."""
    if path.isprintable() and path == path.strip() and '"' not in path:
        return path
    return quote_path(path)


def name_some(paths: Sequence[str], limit: int = 5) -> str:
    """The first of some paths, and how many more there are."""
    names = ", ".join(map(display_path, paths[:limit]))
    more = len(paths) - limit
    return f"{names} and {more:,} more" if more > 0 else names


def shell_word(path: str, newline: str = "$'\\n'") -> str:
    """The path as one word for a shell, on one line and in printable characters.

    A shell drops newlines at the end of what a command prints, so `newline` stands for
    one there. The default is for bash, zsh and ksh, and `script_lines` has another.
    """
    if path.isprintable():
        return shlex.quote(path)
    kept = path.rstrip("\n")
    word = shlex.quote(kept)
    if not kept.isprintable():
        text = "".join(
            letter if letter.isprintable() and letter not in "'\\%" else _octal(letter)
            for letter in kept
        )
        word = f"\"$(printf -- '{text}')\""
    return word + newline * (len(path) - len(kept))


def _octal(letter: str) -> str:
    return "".join(f"\\{byte:03o}" for byte in os.fsencode(letter))


# What any POSIX shell can do in place of `$'\n'`.
_NEWLINE = '"$newline"'
_SET_NEWLINE = "newline=$(printf '\\012_'); newline=${newline%_}"


def script_word(path: str) -> str:
    """Like `shell_word`, for a command that goes through `script_lines`."""
    return shell_word(path, _NEWLINE)


def script_lines(commands: Sequence[str]) -> list[str]:
    """Commands with words from `script_word`, for a script that `sh` runs."""
    needs_newline = any(_NEWLINE in command for command in commands)
    return [_SET_NEWLINE] * needs_newline + list(commands)


def printable(text: str) -> str:
    """Text from an Archive, without characters that could control a terminal."""
    return "".join(
        (
            letter
            if letter.isprintable() or letter == "\n"
            else "".join(map(_escape_byte, os.fsencode(letter)))
        )
        for letter in text
    )


def portable_path(path: str) -> str:
    """The path as text that stands for exactly one path, for programs.

    That is the path itself, unless it isn't valid UTF-8 or starts with a double quote.
    Then it is quoted.
    """
    if path.startswith('"'):
        return quote_path(path)
    try:
        path.encode()
    except UnicodeEncodeError:
        return quote_path(path)
    return path


def _escape_byte(byte: int) -> str:
    if byte in _ESCAPES:
        return _ESCAPES[byte]
    return chr(byte) if 32 <= byte < 127 else f"\\{byte:03o}"


def unquote_path(text: str) -> str:
    """The path that git wrote, which it quotes only if it has to."""
    if not (len(text) > 1 and text.startswith('"') and text.endswith('"')):
        return text
    letters = {b"a": 7, b"b": 8, b"t": 9, b"n": 10, b"v": 11, b"f": 12, b"r": 13}

    def value(match: re.Match[bytes]) -> bytes:
        code = match.group(1)
        if code.isdigit():
            return bytes([int(code, 8)])
        return bytes([letters[code]]) if code in letters else code

    content = os.fsencode(text[1:-1])
    return os.fsdecode(re.sub(rb"\\([0-3][0-7]{2}|.)", value, content))
