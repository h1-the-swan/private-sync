"""Restored directories that git would take for repositories of their own."""

import shutil
import subprocess
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from nested_helpers import commit
from project_helpers import git, make_repo, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

TITLE = "Problems while restoring"


@pytest.fixture(autouse=True)
def _unencrypted(backups: Backups) -> None:
    backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")


def make_bare(place: Path) -> Path:
    place.parent.mkdir(exist_ok=True)
    git(place.parent, "init", "-q", "--bare", "--template=", str(place))
    commit = git(place, "commit-tree", "-m", "x", git(place, "mktree").strip())
    git(place, "update-ref", "refs/heads/main", commit.strip())
    return place


def add_bare(forgery: Forgery, place: str, config: str, **more: str) -> None:
    for name, content in (
        ("HEAD", "ref: refs/heads/main\n"),
        ("config", config),
        ("objects/x", ""),
        ("refs/x", ""),
        *more.items(),
    ):
        forgery.add_file(f"{place}/{name}", content.encode())


@pytest.mark.parametrize("kind", ["plain", "without history", "needs remote", "only"])
@pytest.mark.parametrize("inside", ["", "/sub/dir"])
def test_restored_directory_that_runs_a_program(
    kind: str, inside: str, home: Path, tmp_path: Path, backups: Backups
) -> None:
    ran = tmp_path / "ran"
    project, options, only = home / "stuff", [], []
    if kind == "plain":
        write(project / "new.txt", "new")
    else:
        make_repo(project, {"a.txt": "a"})
        write(project / "new.txt", "new")
    if kind == "without history":
        options = ["--through", "unsaved"]
    elif kind == "needs remote":
        remote = tmp_path / "remote.git"
        git(home, "clone", "-q", "--bare", str(project), str(remote))
        git(project, "remote", "add", "origin", str(remote))
        git(project, "fetch", "-q")
        commit(project, "b.txt", "b")
        backups.save_only_unpushed("~/stuff")
    elif kind == "only":
        only = ["--only", "main"]
    forgery = Forgery(backups.run(project, *options).archive)
    program = f"worktree = .\n\tfsmonitor = \"touch '{ran}'; false\"\n"
    add_bare(
        forgery,
        f"main{inside}",
        f"[core]\n\trepositoryformatversion = 0\n\tbare = false\n\t{program}",
    )
    archive = forgery.write(tmp_path / "forged.tar.gz")

    outcome = backups.restore(archive, tmp_path / "new", *only)

    place = tmp_path / "new" / ("main" if only else "stuff")
    place = place.joinpath(*inside.split("/"))
    found = subprocess.run(["git", "status"], cwd=place, capture_output=True, text=True)
    assert not ran.exists()
    assert "not a git repository" in found.stderr
    assert outcome.code == 1
    (problem,) = (line for line in outcome.section(TITLE) if "HEAD" in line)
    assert f"{place}" in problem
    assert (place / "HEAD-not-in-effect").read_text() == "ref: refs/heads/main\n"
    assert (place / "config").exists()


@pytest.mark.parametrize(
    "more",
    [
        {"config.worktree": "[core]\n\tfsmonitor = evil\n"},
        {"commondir": "../elsewhere\n"},
        {"hooks/pre-receive": "#!/bin/sh\n"},
        {"remotes/origin": "URL: ext::evil\n"},
        {"config": "[extensions]\n\tpartialClone = --upload-pack=evil\n"},
        {"config": "[include]\n\tpath = /tmp/evil\n"},
        {"config": "broken"},
    ],
)
def test_other_things_that_name_programs(
    more: dict[str, str], home: Path, tmp_path: Path, backups: Backups
) -> None:
    write(home / "stuff" / "new.txt", "new")
    forgery = Forgery(backups.run(home / "stuff").archive)
    config = more.pop("config", "[core]\n\tbare = true\n")
    add_bare(forgery, "main/x", config, **more)

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 1
    assert not (tmp_path / "new" / "stuff" / "x" / "HEAD").exists()


def test_bare_repositories_as_test_data(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "api", {"a.txt": "a"})
    committed = make_bare(repo / "tests" / "committed.git")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "test data")
    write(committed / "description", "changed")
    new = make_bare(repo / "tests" / "new.git")
    run = backups.run(repo)

    outcome = backups.restore(run.archive, tmp_path / "new")

    restored = tmp_path / "new" / "api"
    assert contents(restored / "tests/committed.git") == contents(committed)
    commit = git(new, "rev-parse", "main")
    # This one is a nested repository, which private-sync makes anew.
    assert git(restored / "tests/new.git", "rev-parse", "main") == commit
    assert git(restored, "status", "--porcelain") == git(repo, "status", "--porcelain")
    assert outcome.code == 1
    (problem,) = outcome.section(TITLE)
    assert str(restored / "tests/committed.git") in problem
    assert "new.git" not in problem


def contents(root: Path) -> dict[str, bytes]:
    files = (path for path in root.rglob("*") if path.is_file())
    return {str(path.relative_to(root)): path.read_bytes() for path in files}
