"""Write file names that may hold any byte as text."""

from __future__ import annotations

import os

_ESCAPES = {ord('"'): '\\"', ord("\\"): "\\\\", ord("\n"): "\\n", ord("\t"): "\\t"}


def quote_path(path: str) -> str:
    """Quote a path the way git does, as printable ASCII on one line."""
    return '"' + "".join(map(_escape_byte, os.fsencode(path))) + '"'


def display_path(path: str) -> str:
    """The path itself if it is plain printable text, and otherwise quoted."""
    if path.isprintable() and path == path.strip() and '"' not in path:
        return path
    return quote_path(path)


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
