"""Recognise the version 0.1 command line and say what replaces it."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

from private_sync.paths import display_path
from private_sync.user_directories import config_file

_OLD_FORM_REPLACEMENT = (
    "`private-sync <source> <target>` was replaced by `private-sync backup <project> "
    "--to <target>`, where <target> is the name of a Target in {config}. "
    "`private-sync preview <project>` shows what a backup would contain."
)

_REMOVED_OPTIONS = {
    "--multi-repo": "use `backup --multi-project`.",
    "--max-total-mb": (
        "use `backup --through <layer>` to choose what is included, and `--max-size` "
        "to make a larger backup fail."
    ),
    "--max-file-mb": (
        "use a Rule in `.private-sync-rules` to leave out a large file or move it to "
        "a later Layer."
    ),
    "--no-size-exclusions": (
        "Layers are always included whole. Use `backup --max-size` to make a backup "
        "over a given size fail."
    ),
    "--print-rsync-command": (
        "rsync is no longer used. Use `preview` to see what a backup would contain."
    ),
    "--human-readable": "rsync is no longer used. `preview` prints readable sizes.",
    "--summary-json": (
        "use `preview --json`. Each Archive also contains a `manifest.json`."
    ),
    "--init-ignore": (
        "`.private-sync-ignore` was replaced by `.private-sync-rules`, which adds to "
        "the built-in ignores. `preview` suggests lines for it."
    ),
}

# Old options followed by a value, which isn't the source or a command.
_OPTIONS_WITH_VALUE = ("--machine", "--max-total-mb", "--max-file-mb")


def _first_word(argv: list[str]) -> str | None:
    """The first argument that is neither an option nor an old option's value."""
    is_value = False
    for argument in argv:
        if is_value:
            is_value = False
        elif argument.startswith("-"):
            is_value = argument in _OPTIONS_WITH_VALUE
        else:
            return argument
    return None


def _looks_like_path(word: str) -> bool:
    return "/" in word or Path(word).is_dir()


def replacement_message(argv: list[str], commands: Collection[str]) -> str | None:
    """Say what replaces the old usage in `argv`, or return None if there is none.

    `commands` are the names of the current subcommands. A directory with the same name
    as one of them isn't taken for the old form's source.
    """
    lines: list[str] = []
    word = _first_word(argv)
    if word is not None and word not in commands and _looks_like_path(word):
        config = display_path(str(config_file()))
        lines.append(_OLD_FORM_REPLACEMENT.format(config=config))

    options = argv[: argv.index("--")] if "--" in argv else argv
    names = dict.fromkeys(option.partition("=")[0] for option in options)
    lines.extend(
        f"{name} was removed: {_REMOVED_OPTIONS[name]}"
        for name in names
        if name in _REMOVED_OPTIONS
    )
    if not lines:
        return None
    lines.append("`private-sync --help` lists the commands this version has.")
    return "\n  ".join(["this command line is from an older version.", *lines])
