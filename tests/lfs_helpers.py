"""Write a store of Git LFS and pointers to it, without Git LFS."""

import hashlib
from pathlib import Path

from project_helpers import git, write


def checksum(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def pointer(content: bytes) -> str:
    return (
        "version https://git-lfs.github.com/spec/v1\n"
        f"oid sha256:{checksum(content)}\nsize {len(content)}\n"
    )


class Store:
    """What Git LFS would have in a git directory."""

    def __init__(self, repo: Path, directory: Path | None = None) -> None:
        self.repo = repo
        self.objects = (directory or repo / ".git" / "lfs") / "objects"

    def place(self, content: bytes) -> Path:
        name = checksum(content)
        return self.objects / name[:2] / name[2:4] / name

    def add(self, path: str, content: bytes) -> None:
        """Store a file and stage its pointer, as the clean filter would."""
        write(self.place(content), content)
        write(self.repo / path, pointer(content))
        git(self.repo, "add", path)

    def commit(self, path: str, content: bytes) -> None:
        self.add(path, content)
        git(self.repo, "commit", "-q", "-m", f"add {path}")

    def check_out(self, path: str, content: bytes) -> None:
        """Put the content in the place of a committed pointer, as smudge would."""
        write(self.repo / path, content)

    def names(self) -> set[str]:
        """Every file in the store, whose name and content must match."""
        files = [path for path in self.objects.rglob("*") if path.is_file()]
        for path in files:
            assert path == self.place(path.read_bytes())
        return {path.name for path in files}


def turn_filter_on(repo: Path) -> None:
    git(repo, "config", "--rename-section", "filter.unused", "filter.lfs")
