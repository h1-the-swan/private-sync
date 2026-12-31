"""Build small Projects with real git, and check that a run left them alone."""

import io
import os
import random
import re
import shutil
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from private_sync.cli import main


def give_input(monkeypatch: pytest.MonkeyPatch, content: str | bytes) -> None:
    content = content.encode() if isinstance(content, str) else content
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(content)))


def preview_error(capsys: pytest.CaptureFixture[str], *argv: str | Path) -> str:
    """What `preview` prints when it can't show anything."""
    assert main(["preview", *map(str, argv)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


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


def write_sparse(path: Path, megabytes: int) -> Path:
    """Write a large file of zeros that takes almost no space."""
    write(path, b"")
    os.truncate(path, megabytes * 1024 * 1024)
    return path


def random_bytes(size: int, seed: int = 0) -> bytes:
    """Content that can't be compressed, and is the same in every run."""
    return random.Random(seed).randbytes(size)


def parse_size(text: str) -> float:
    """The bytes that a printed size such as "~1.5 MB" stands for."""
    amount, unit = text.strip("~ ").split()
    return float(amount) * 1024 ** ["B", "KB", "MB", "GB", "TB"].index(unit)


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
        # Layer name -> file count, size, running total, estimated Archive size.
        self.rows = {
            fields[0]: fields[1:]
            for line in out.splitlines()
            if len(fields := re.split(r"  +", line)) == 5
        }

    def layer(self, name: str) -> tuple[str, str]:
        files, size, *_ = self.rows[name]
        return files, size

    def section(self, title: str) -> str:
        """The indented lines below `title`, or "" if it isn't there."""
        match = re.search(rf"^{title}.*\n((?:  .*\n)+)", self.out, re.MULTILINE)
        return match.group(1) if match else ""

    def savings(self) -> dict[str, dict[str, tuple[float, float]]]:
        """Each suggested Rules line, with what it saves at every Cut-off it names.

        A saving is the bytes of content, and the estimated bytes of an Archive.
        """
        names = ["unsaved", "history", "small-private", "everything-else", "extras"]
        found: dict[str, dict[str, tuple[float, float]]] = {}
        lines = self.section("Large content").splitlines()
        for line, following in zip(lines, lines[1:], strict=False):
            if not following.startswith("      saves "):
                continue
            saved = found[line.removeprefix("    ")] = {}
            for adds, size, archive, first, last in re.findall(
                r"(adds )?([\d.]+ \w+) \(~([\d.]+ \w+)\) (?:at|from) ([\w-]+)"
                r"( on| to [\w-]+)?",
                following,
            ):
                last = {"": first, " on": "extras"}.get(last, last.removeprefix(" to "))
                sign = -1 if adds else 1
                for name in names[names.index(first) : names.index(last) + 1]:
                    saved[name] = (sign * parse_size(size), sign * parse_size(archive))
        return found


class Explanation:
    """What `private-sync explain` printed and returned."""

    def __init__(self, code: int, out: str) -> None:
        self.code = code
        self.out = out
        fields = (line.split(": ", 1) for line in out.splitlines() if ": " in line)
        self.fields = {field[0]: field[1] for field in fields}

    @property
    def layer(self) -> str:
        return self.fields["Layer"]

    @property
    def reason(self) -> str:
        return self.fields["Reason"]

    @property
    def cut_offs(self) -> str:
        return self.fields["Cut-offs that include it"]

    def row(self, layer: str) -> list[str]:
        """The files, size and reason in the only table row for a Layer."""
        (row,) = (line for line in self.out.splitlines() if line.startswith(layer))
        return row.split(maxsplit=4)[1:]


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


def wait_for(condition) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)
