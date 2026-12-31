"""Put repositories into other ones."""

from pathlib import Path

from project_helpers import git, make_repo, write

_ALLOW_FILES = ("-c", "protocol.file.allow=always")


def clone(remote: Path, place: Path, *options: str) -> Path:
    place.parent.mkdir(parents=True, exist_ok=True)
    git(place.parent, "clone", "-q", *options, str(remote), str(place))
    return place


def commit(repo: Path, name: str, content: str) -> str:
    """Commit one file, and return the commit."""
    write(repo / name, content)
    git(repo, "add", "-f", name)
    git(repo, "commit", "-q", "-m", f"add {name}", "--", name)
    return git(repo, "rev-parse", "HEAD").strip()


def add_submodule(repo: Path, remote: Path, name: str) -> Path:
    git(repo, *_ALLOW_FILES, "submodule", "--quiet", "add", str(remote), name)
    return repo / name


def make_library(place: Path) -> Path:
    """What stands for a remote, with some history."""
    files = {"code.py": "code\n", "README": "read me", ".gitignore": "*.env\n"}
    library = make_repo(place, files)
    for number in range(3):
        commit(library, "code.py", f"version {number}\n")
        commit(library, f"docs/{number}.txt", f"page {number}")
    return library


def with_work(nested: Path) -> Path:
    """Give a clone some of everything that is only there."""
    commit(nested, "local.txt", "mine")
    commit(nested, "docs/1.txt", "changed page")
    write(nested / "code.py", "stashed")
    git(nested, "stash", "-q")
    write(nested / "code.py", "edited")
    write(nested / "staged.txt", "staged")
    git(nested, "add", "staged.txt")
    write(nested / "new.txt", "new")
    write(nested / "secret.env", "TOKEN=1")
    return nested
