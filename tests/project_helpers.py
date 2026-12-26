"""Build small Projects with real git, and check that a run left them alone."""

import os
import re
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True
    )
    return os.fsdecode(proc.stdout)


def write(path: Path, content: int | str | bytes) -> Path:
    """Write a file, creating its directories. A number is a size, filled with text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, int):
        content = b"x" * content
    elif isinstance(content, str):
        content = content.encode()
    path.write_bytes(content)
    return path


def make_repo(repo: Path, files: dict[str, int | str | bytes]) -> Path:
    """A repository whose `files` are committed."""
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True
    )
    for name, content in files.items():
        write(repo / name, content)
    if files:
        git(repo, "add", "-A", "-f")
        git(repo, "commit", "-q", "-m", "initial")
    return repo


def tree_state(root: Path) -> dict[str, tuple[int, int, bytes]]:
    """Mode, modification time and content of everything below `root`."""
    state: dict[str, tuple[int, int, bytes]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames, "."]:
            path = Path(dirpath) / name
            info = path.lstat()
            content = b""
            if stat.S_ISREG(info.st_mode):
                content = path.read_bytes()
            elif stat.S_ISLNK(info.st_mode):
                content = os.fsencode(os.readlink(path))
            state[str(path)] = (info.st_mode, info.st_mtime_ns, content)
    return state


class Preview:
    """What `private-sync preview` printed and returned."""

    def __init__(self, code: int, out: str) -> None:
        self.code = code
        self.out = out
        # Layer name -> file count, size, running total.
        self.rows = {
            fields[0]: fields[1:]
            for line in out.splitlines()
            if len(fields := re.split(r"  +", line)) == 4
        }

    def layer(self, name: str) -> tuple[str, str]:
        files, size, _through = self.rows[name]
        return files, size

    def section(self, title: str) -> str:
        """The indented lines below `title`, or "" if it isn't there."""
        match = re.search(rf"^{title}.*\n((?:  .*\n)+)", self.out, re.MULTILINE)
        return match.group(1) if match else ""


def stand_in_program(
    name: str, code: str, directory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Put a Python program before the real one of that name on the PATH.

    The program finds the real one in the variable `REAL`.
    """
    real = shutil.which(name)
    path = write(
        directory / "stand-in" / name,
        f"#!{sys.executable}\nimport os, sys\nREAL = {real!r}\n"
        + textwrap.dedent(code)
        + "\n",
    )
    path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")
