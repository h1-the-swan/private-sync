"""Turn the `.private-sync-ignore` file of version 0.1 into Rules."""

from __future__ import annotations

import os
from pathlib import Path

from private_sync.built_in_ignores import is_built_in_pattern
from private_sync.layers import NEVER
from private_sync.paths import display_path

OLD_IGNORE_FILE_NAME = ".private-sync-ignore"


def conversion_message(directory: Path, rules_file_name: str) -> str | None:
    """Explain how to convert the old file in `directory`, or None if there is none."""
    path = directory / OLD_IGNORE_FILE_NAME
    if not os.path.lexists(path):
        return None
    lines = [
        f"{display_path(str(path))} is from an older version and isn't used any more. "
        f"Rules in `{rules_file_name}` replace it.",
    ]
    try:
        content = os.fsdecode(path.read_bytes())
    except OSError as exc:
        lines.append(f"It can't be read: {exc.strerror}")
        return "\n  ".join(lines)

    rules, not_converted, any_file_pattern = _convert(content)
    if rules:
        lines += [
            f"To convert it, copy these lines to `{rules_file_name}` in the same "
            f"directory, and delete `{OLD_IGNORE_FILE_NAME}`:",
            "",
            *(f"  {rule}" for rule in rules),
            "",
        ]
    else:
        lines.append("It has no pattern that needs a Rule. Delete it to continue.")
    if not_converted:
        lines += ["These lines weren't converted:", *not_converted]
    if any_file_pattern:
        lines.append(
            "A Rule can't match files only, so those from `file:` lines also match "
            "directories."
        )
    lines += [
        "The built-in ignores still apply and needn't be copied. If the old file left "
        "one out on purpose, name a Layer to keep that content, as in "
        "`everything-else dist/`.",
        "`private-sync preview` shows the result.",
    ]
    return "\n  ".join(lines)


def unused_file_message(directory: Path, rules_file_name: str) -> str | None:
    """Say that the old file has no effect beside a Rules file, if both are there."""
    if not os.path.lexists(directory / OLD_IGNORE_FILE_NAME):
        return None
    return (
        f"{OLD_IGNORE_FILE_NAME} isn't used, because `{rules_file_name}` replaces it. "
        "Delete it once no older version of private-sync needs it"
    )


def _convert(content: str) -> tuple[list[str], list[str], bool]:
    """The Rules for the old file, the lines without one, and if any was for files."""
    rules: dict[str, None] = {}
    not_converted: list[str] = []
    any_file_pattern = False
    for number, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        only_directories = line.startswith("dir:") or line.endswith("/")
        only_files = line.startswith("file:")
        if line.startswith("dir:") or only_files:
            line = line.partition(":")[2].strip()
        pattern = line.rstrip("/")
        if is_built_in_pattern(pattern) or pattern == ".git":
            continue
        if not pattern or pattern.startswith("/") or "//" in pattern:
            shown = display_path(raw_line.strip())
            not_converted.append(f"line {number}: {shown} never matched anything")
            continue
        rule = f"{NEVER} {_to_gitignore(pattern)}"
        if only_directories and not only_files:
            rule += "/"
        if not rule.isprintable():
            shown = display_path(raw_line.strip())
            not_converted.append(
                f"line {number}: {shown} has characters that can't be printed here"
            )
            continue
        rules[rule] = None
        any_file_pattern = any_file_pattern or only_files
    return list(rules), not_converted, any_file_pattern


def _to_gitignore(pattern: str) -> str:
    """The `.gitignore` pattern for one that Python's `fnmatch` used to match.

    A pattern with a "/" was matched against the whole path, where `*` also matches "/".
    This keeps that meaning for a `*` at the start of a part. Elsewhere, as in
    `data/a*b/c`, the `*` now stops at a "/".
    """
    *parents, name = pattern.split("/")
    if not parents:
        escaped = _escape(name)
        return f"\\{escaped}" if escaped.startswith("!") else escaped
    parts: list[str] = []
    for parent in parents:
        if not parent.strip("*"):
            parts += ["*", "**"]
        else:
            parts += _escape_part(parent)
    parts += _escape_part(name) if name.strip("*") else ["*"]
    return "/" + "/".join(parts)


def _escape_part(part: str) -> list[str]:
    if part.startswith("*"):
        return ["**", "*" + _escape(part.lstrip("*"))]
    return [_escape(part)]


def _escape(text: str) -> str:
    """Escape what is special in `.gitignore` but wasn't for `fnmatch`."""
    escaped = ""
    position = 0
    while position < len(text):
        character = text[position]
        position += 1
        if character == "[":
            negated = text.startswith("!", position)
            start = position + negated
            end = text.find("]", start + 1)
            if end == -1:
                escaped += "\\["
                continue
            members = "".join(
                f"\\{member}" if member in "\\[]^!" else member
                for member in text[start:end]
            )
            escaped += f"[{'!' if negated else ''}{members}]"
            position = end + 1
        else:
            escaped += "\\\\" if character == "\\" else character
    return escaped
