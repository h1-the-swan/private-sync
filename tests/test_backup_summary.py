"""What a backup prints at the end."""

import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

KB = 1024


@pytest.fixture
def repo(home: Path) -> Path:
    return make_repo(
        home / "api", {".gitignore": "*.db\n*.bin\nnode_modules/\n", "a.txt": "a"}
    )


def add_database(path: Path, rows: int = 100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.execute("create table t (x)")
        connection.executemany("insert into t values (?)", [("x" * 1000,)] * rows)
    connection.close()


def section(out: str, title: str) -> list[str]:
    """The indented lines below a title."""
    lines = iter(out.splitlines())
    assert any(line.startswith(title) for line in lines), out
    found = []
    for line in lines:
        if not line.startswith("  "):
            break
        found.append(line.strip())
    return found


def test_databases_that_were_left_out_are_named(repo: Path, backups: Backups) -> None:
    add_database(repo / "data" / "app.db")
    add_database(repo / "node_modules" / "cache.db")
    add_database(repo / "tiny.db", rows=1)
    before = sorted(repo.rglob("*"))

    run = backups.run(repo, "--through", "small-private")

    assert run.code == 0
    found = section(run.out, "SQLite databases that aren't in the Archive")
    assert [line.partition(":")[0] for line in found] == [
        "data/app.db",
        "node_modules/cache.db",
    ]
    assert found[0].endswith("KB, in everything-else")
    assert found[1].endswith("KB, Ignored")
    assert sorted(repo.rglob("*")) == before


def test_databases_in_the_archive_are_not_mentioned(
    repo: Path, backups: Backups
) -> None:
    add_database(repo / "data" / "app.db")
    git(repo, "add", "-f", "data/app.db")
    git(repo, "commit", "-q", "-m", "database")
    add_database(repo / "other.db")

    assert "SQLite" not in backups.run(repo).out
    assert "data/app.db" in backups.run(repo, "--through", "unsaved").out


def test_summary_with_many_worktrees(repo: Path, home: Path, backups: Backups) -> None:
    for number in range(30):
        worktree = home / "trees" / f"w{number:02}"
        git(repo, "worktree", "add", "-q", str(worktree))
        add_database(worktree / "app.db")
        write(worktree / "model.bin", b"\0" * 20 * KB)
        write(worktree / "node_modules" / "a.js", "a")
        write(worktree / "secret.txt", "x").chmod(0)
        for name in range(30):
            write(worktree / "locked" / f"{number}-{name}", "x").chmod(0)
    shutil.rmtree(home / "trees" / "w00")

    run = backups.run(repo, "--through", "small-private")

    assert run.code == 1
    assert "Checkouts: main checkout and 29 linked worktrees" in run.out
    assert "Left out: extras (58 files, " in run.out
    assert "Ignored, and in no Layer: node_modules (29)" in run.out
    [database] = section(run.out, "SQLite databases that aren't in the Archive")
    assert database.startswith("app.db (in 29 Checkouts): ")
    problems = section(run.out, "Problems")
    assert problems[0].startswith("missing worktree w00")
    assert problems[1:4] == [
        "secret.txt (in 29 Checkouts): can't be read: Permission denied",
        "worktree w01, locked/1-0 and 29 more: can't be read: Permission denied",
        "worktree w02, locked/2-0 and 29 more: can't be read: Permission denied",
    ]
    # Another 11 worktrees with 30 files each.
    assert problems[-1] == "and 330 more, all listed in NOT-INCLUDED.md in the Archive"
    assert len(run.out.splitlines()) < 50


def test_summary_shows_the_size_before_compression(
    repo: Path, backups: Backups
) -> None:
    write(repo / "large.bin", b"\0" * 1024 * KB)

    run = backups.run(repo)

    assert "Size: " in run.out
    assert "(1.0 MB before compression)" in run.out


def test_left_out_worktrees_are_mentioned(
    repo: Path, home: Path, backups: Backups
) -> None:
    git(repo, "worktree", "add", "-q", str(home / "linked"))

    run = backups.run(repo, "--no-worktrees")

    assert "Checkouts: main checkout (1 linked worktree left out)" in run.out


# Output that can't be written. The backup itself is finished.


def closed_pipe() -> int:
    reader, writer = os.pipe()
    os.close(reader)
    return writer


@pytest.mark.parametrize("problem", [False, True])
@pytest.mark.parametrize("stdout", ["closed pipe", "full disk", "closed"])
def test_summary_that_cannot_be_printed(
    stdout: str, problem: bool, repo: Path, backups: Backups
) -> None:
    if problem:
        write(repo / "secret.txt", "x").chmod(0)
    if stdout == "closed":
        options = {"preexec_fn": lambda: os.close(1)}
    else:
        place = closed_pipe() if stdout == "closed pipe" else open("/dev/full", "w")
        options = {"stdout": place}

    run = backups.finish(backups.start(repo, **options))

    assert run.code == (1 if problem else 0)
    [archive] = backups.files()
    assert archive.suffix == ".age"
    assert f"the Archive was saved: {archive}" in run.err
    assert "Traceback" not in run.err
    assert "Exception ignored" not in run.err


def test_no_output_at_all(repo: Path, backups: Backups) -> None:
    both = {"stdout": closed_pipe(), "stderr": closed_pipe()}
    assert backups.finish(backups.start(repo, **both)).code == 0
    assert backups.finish(backups.start(repo, "--max-size", "0B", **both)).code == 2


@pytest.mark.parametrize("encoding", ["ascii", "latin-1", "utf-16", "utf-8"])
def test_summary_in_another_encoding(
    encoding: str, home: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = home / "caf\u00e9 \u4f60"
    write(project / os.fsdecode(b"\xff.txt"), "x").chmod(0)
    monkeypatch.setenv("PYTHONIOENCODING", encoding)

    process = backups.start(project, text=False)
    out, err = process.communicate(timeout=60)

    assert (process.returncode, err) == (1, b"")
    assert "Problems" in out.decode(encoding)
