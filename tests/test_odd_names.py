"""Projects, repositories and files whose names have characters that control a terminal
or that a shell acts on."""

import shutil
import subprocess
from pathlib import Path

import pytest
from backup_helpers import Backups
from nested_helpers import clone, make_library, with_work
from project_helpers import git, make_repo, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

NAMES = [
    "a\x1b[2Jb",
    "a\ntouch evil\n#",
    "ends\n\n",
    'it\'s 100% \\ "$(touch evil)"\r',
    "\u202egpj.exe",
    "no\udcffutf8\x07",
]


def is_plain(text: str) -> bool:
    return all(letter.isprintable() or letter == "\n" for letter in text)


@pytest.mark.parametrize("name", NAMES)
def test_names_in_what_a_restore_writes_and_prints(
    name: str,
    home: Path,
    tmp_path: Path,
    backups: Backups,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    library = make_library(tmp_path / "library")
    repo = make_repo(home / name, {"a.txt": "a"})
    with_work(clone(library, repo / "sub" / name))
    git(repo, "worktree", "add", "-q", "-b", "other", str(home / "linked" / name))
    git(repo, "config", "alias.hello", "!echo hello")
    git(repo, "config", "extensions.worktreeConfig", "true")
    git(home / "linked" / name, "config", "--worktree", "core.editor", "true")
    write(repo / ".git/hooks/post-merge", "#!/bin/sh\n")
    write(repo / name, "new")

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    # The code is that of the nested repository, which needs its remote.
    assert (run.code, outcome.code) == (0, 1), run.out + outcome.out
    assert is_plain(run.out) and is_plain(outcome.out)
    restored = tmp_path / "new" / name
    assert (restored / name).read_text() == "new"
    (script,) = (tmp_path / "new").glob("*.sh")
    (instructions,) = (tmp_path / "new").rglob("HOW-TO-TURN-ON.txt")
    for file in (script, instructions):
        assert is_plain(file.read_text())
    subprocess.run(["sh", "-eu", str(script)], check=True)
    git(restored / "sub" / name, "fsck", "--full")
    assert git(restored / "sub" / name, "status", "--short").count("\n") == 3
    commands = [
        line[4:]
        for line in instructions.read_text().splitlines()
        if line.startswith("    ")
    ]
    assert len(commands) == 4
    for command in commands:
        assert f"  {command}\n" in outcome.out
        subprocess.run(["bash", "-eu", "-c", command], check=True)
    assert git(restored, "hello") == "hello\n"
    assert (restored / ".git/hooks/post-merge").exists()
    assert not list(tmp_path.rglob("evil"))


@pytest.mark.parametrize("name", NAMES)
def test_names_in_the_instructions_of_an_archive(
    name: str, home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / name, {"a.txt": "a", "b.txt": "b"})
    write(repo / "a.txt", "stashed")
    git(repo, "stash", "-q", "-m", name.strip() or "x")
    git(repo, "worktree", "add", "-q", "-b", "other", str(home / "linked" / name))
    git(repo, "remote", "add", "origin", f"/srv/{name}")
    nested = with_work(make_repo(repo / name, {"code.py": "a", "docs/1.txt": "b"}))
    write(home / "linked" / name / name, "new")

    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")

    assert is_plain(unpacked.restore) and is_plain(unpacked.not_included)
    restored = unpacked.follow_instructions()
    assert git(restored / name, "status", "--short") == git(nested, "status", "--short")
    assert git(restored, "remote", "get-url", "origin") == f"/srv/{name}\n"
    assert git(restored, "stash", "list") == git(repo, "stash", "list")
    assert not list(tmp_path.rglob("evil"))
