"""What a restored repository lacks, and the commands that get it from a remote.

An Archive of a partial clone doesn't have the content of all files, and one of a nested
repository leaves out what is on its remote. private-sync itself contacts no remote.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.paths import script_lines, script_word, shell_word

# In the git directory of a Checkout. Its paths end with a NUL each.
MISSING_FILES = "private-sync-missing-files"
# git takes this to mean the whole history, also of a repository that has it all.
WHOLE_HISTORY = "2147483647"


@dataclass
class MissingFiles:
    """The files that a Checkout at `place` lacks. git shows them as deleted."""

    place: Path
    git_directory: Path
    paths: list[str]

    def write_list(self) -> None:
        """Without a list, a command could only restore every file, and would undo the
        edits in others."""
        content = "".join(f"{path}\0" for path in self.paths)
        (self.git_directory / MISSING_FILES).write_bytes(os.fsencode(content))

    @property
    def command(self) -> list[str]:
        file = self.git_directory / MISSING_FILES
        return [
            *("git", "-C", str(self.place), "--literal-pathspecs", "restore"),
            *("--pathspec-file-nul", f"--pathspec-from-file={file}"),
        ]


@dataclass
class Incomplete:
    """A nested repository that has only its unpushed commits, and the lists of files of
    those they build on. `remotes` are the names of those that have the rest."""

    git_directory: Path
    remotes: list[str]
    missing: list[MissingFiles] = field(default_factory=list)

    @property
    def commands(self) -> list[list[str]]:
        # git keeps a filter in the config once it has fetched a single file by itself.
        fetch = ["git", "-C", str(self.git_directory), "fetch", "--no-filter"]
        # The names come from an Archive, and git allows one that looks like an option.
        return [
            # A single command would leave out files of the commits in between.
            *([*fetch, "--refetch", "--", name] for name in self.remotes),
            *(
                [*fetch, f"--depth={WHOLE_HISTORY}", "--", name]
                for name in self.remotes
            ),
            *(missing.command for missing in self.missing),
        ]


def for_people(command: Iterable[str]) -> str:
    return " ".join(map(shell_word, command))


def write_script(file: Path, repositories: Iterable[Incomplete]) -> None:
    """Write the commands for all repositories into a new shell script."""
    lines = [
        "#!/bin/sh",
        "# Gets what the nested repositories lack from their remotes. Needs git 2.36",
        "# or later. In the checkouts, it writes only the files that were missing.",
    ]
    commands = []
    for repository in repositories:
        commands += ["", *map(_for_script, repository.commands)]
    text = "\n".join([*lines, *script_lines(commands)]) + "\n"
    file.write_bytes(text.encode())


def _for_script(command: Iterable[str]) -> str:
    return " ".join(map(script_word, command))
