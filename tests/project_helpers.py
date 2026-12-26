"""Build small Projects with real git, and check that a run left them alone."""

import os
import stat
import subprocess
from pathlib import Path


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
