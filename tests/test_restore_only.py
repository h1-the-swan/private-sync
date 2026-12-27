"""Unpack single files and directories with `restore --only`."""

import os
import shutil
import stat
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups, Outcome
from project_helpers import git, make_repo, random_bytes, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


@pytest.fixture
def repo(home: Path) -> Path:
    """Unsaved and private files, also in a linked worktree."""
    repo = make_repo(
        home / "code" / "api", {".gitignore": ".env\n*.bin\n", "a.txt": "a", "b": "b"}
    )
    write(repo / "a.txt", "edited")
    write(repo / "notes" / "todo.txt", "later")
    write(repo / "notes" / "deep" / "idea.txt", "idea")
    write(repo / "notes.txt", "beside the directory")
    write(repo / ".env", "TOKEN=1").chmod(0o600)
    linked = home / "code" / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    write(linked / "run.sh", "#!/bin/sh\n").chmod(0o755)
    return repo


@pytest.fixture
def archive(repo: Path, backups: Backups) -> Path:
    return backups.run(repo).archive


class Only:
    """Runs `restore --only` into `new`."""

    def __init__(self, archive: Path, new: Path, backups: Backups) -> None:
        self.archive = archive
        self.new = new
        self._backups = backups

    def __call__(self, *paths: str) -> Outcome:
        options = [word for path in paths for word in ("--only", path)]
        key = ("--key", str(self._backups.key_file))
        return self._backups.restore(self.archive, self.new, *key, *options)

    @property
    def files(self) -> dict[str, bytes]:
        return {
            os.path.relpath(path, self.new): content
            for path, (mode, _, content) in tree_state(self.new).items()
            if not stat.S_ISDIR(mode)
        }


@pytest.fixture
def only(archive: Path, tmp_path: Path, backups: Backups) -> Only:
    return Only(archive, tmp_path / "new", backups)


def test_files_and_directories_keep_their_paths(only: Only, repo: Path) -> None:
    outcome = only("main/notes", "main/.env", "worktrees/linked/run.sh")

    assert outcome.code == 0
    assert only.files == {
        "main/.env": b"TOKEN=1",
        "main/notes/deep/idea.txt": b"idea",
        "main/notes/todo.txt": b"later",
        "worktrees/linked/run.sh": b"#!/bin/sh\n",
    }
    assert f"Restored: 4 files, 26 B, to {only.new}\n" in outcome.out
    for old, new in (
        (repo / ".env", only.new / "main" / ".env"),
        (repo / "notes", only.new / "main" / "notes"),
        (repo.parent / "linked" / "run.sh", only.new / "worktrees/linked/run.sh"),
    ):
        assert new.stat().st_mode == old.stat().st_mode
        assert new.stat().st_mtime_ns == old.stat().st_mtime_ns


def test_repeated_and_overlapping_paths(only: Only) -> None:
    outcome = only("main/notes/todo.txt", "main/notes", "main/notes/", "./main//a.txt")

    assert outcome.code == 0
    assert sorted(only.files) == [
        "main/a.txt", "main/notes/deep/idea.txt", "main/notes/todo.txt"
    ]  # fmt: skip


@pytest.mark.parametrize(
    "path", ["main/nothing", "main/notes/todo", "worktrees/other", "a.txt", "main/b"]
)
def test_a_path_that_is_not_in_the_archive(path: str, only: Only) -> None:
    # git has `b` without changes, so only the history holds it.
    for existing_before in (False, True):
        if existing_before:
            only.new.mkdir()
        outcome = only("main/a.txt", path)

        assert outcome.code == 2
        assert f"the Archive has no {path}." in outcome.err
        assert "main/a.txt" not in outcome.err
        assert only.new.exists() is existing_before
    assert os.listdir(only.new) == []


@pytest.mark.parametrize("path", ["", ".", "/", "/main/a.txt", "main/../../x", ".."])
def test_a_path_that_cannot_be_in_an_archive(path: str, only: Only) -> None:
    outcome = only("main/a.txt", path)

    assert outcome.code == 2
    assert "isn't a path in an Archive" in outcome.err
    assert not only.new.exists()


def test_directory_must_be_empty(only: Only) -> None:
    write(only.new / "mine.txt", "mine")

    assert "isn't empty" in only("main/a.txt").err
    assert only.files == {"mine.txt": b"mine"}


def test_symlinks_are_kept_as_they_are(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    (repo / "notes" / "in").symlink_to(repo / "a.txt")
    (repo / "notes" / "out").symlink_to("/etc/hosts")
    only = Only(backups.run(repo).archive, tmp_path / "new", backups)

    outcome = only("main/notes")

    assert outcome.code == 0
    assert os.readlink(only.new / "main/notes/in") == str(repo / "a.txt")
    assert outcome.section("Symlinks") == [
        f"main/notes/in -> {repo / 'a.txt'}", "main/notes/out -> /etc/hosts"
    ]  # fmt: skip


def test_files_that_are_not_wanted_are_checked_too(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    backups.configure(f'path = "{backups.target}"\nencrypt = false')
    original = backups.run(repo).archive
    for change in (
        lambda forgery: forgery.replace("main/.env", b"TOKEN=2"),
        lambda forgery: forgery.remove("main/.env"),
        lambda forgery: forgery.add("main/more.txt"),
        lambda forgery: forgery.add("../more.txt"),
        lambda forgery: forgery.add_file("main/.env/more.txt"),
    ):
        forgery = Forgery(original)
        change(forgery)
        only = Only(forgery.write(tmp_path / "forged.tar.gz"), tmp_path / "x", backups)

        assert only("main/a.txt").code == 2
        assert not only.new.exists()


def test_a_problem_from_the_backup_gives_exit_code_1(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    shutil.rmtree(repo.parent / "linked")
    only = Only(backups.run(repo).archive, tmp_path / "new", backups)

    outcome = only("main/a.txt")

    assert outcome.code == 1
    assert outcome.section("Problems from when it was saved")
    assert only.files == {"main/a.txt": b"edited"}


def test_only_the_named_files_need_space(
    repo: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(repo / "large.bin", random_bytes(300_000))
    only = Only(backups.run(repo).archive, tmp_path / "new", backups)
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage._replace(free=100_000))

    assert "enough free space" in only("main/large.bin").err
    assert "enough free space" in backups.restore(only.archive, only.new).err
    assert only("main/a.txt").code == 0
    assert only.files == {"main/a.txt": b"edited"}
