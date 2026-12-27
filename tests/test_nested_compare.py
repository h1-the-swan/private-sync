"""Compare what an Archive has of nested repositories with those here."""

import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups, Outcome
from nested_helpers import add_submodule, clone, commit, make_library, with_work
from project_helpers import git, make_repo, tree_state

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

NOTHING = "Nothing that is compared is missing or different here."


@pytest.fixture
def library(tmp_path: Path) -> Path:
    return make_library(tmp_path / "library")


@pytest.fixture
def there(home: Path) -> Path:
    return make_repo(home / "there" / "api", {"a.txt": "a"})


@pytest.fixture
def here(home: Path, there: Path) -> Path:
    return clone(there, home / "here" / "api")


def compare(backups: Backups, archive: Path, project: Path) -> Outcome:
    before = tree_state(project)
    key = ("--key", str(backups.key_file))
    outcome = backups.outcome("compare", str(archive), str(project), *key)
    assert tree_state(project) == before
    return outcome


def test_work_in_a_clone(
    there: Path, here: Path, library: Path, backups: Backups
) -> None:
    nested = with_work(clone(library, there / "lib"))
    clone(library, here / "lib")
    archive = backups.run(there).archive

    outcome = compare(backups, archive, here)

    assert outcome.code == 0
    assert f"{nested}: Commits that are missing here (2 in all)" in outcome.out
    assert "main: 2 commits\n" in outcome.out
    assert f"{nested}: Stashes that are missing here" in outcome.out
    assert "main/lib/new.txt: missing" in outcome.out
    assert "main/lib/secret.env: missing" in outcome.out
    assert "main/lib/code.py: different" in outcome.out
    assert compare(backups, archive, there).out.count(NOTHING) == 1


def test_nested_repositories_that_are_not_here(
    there: Path, here: Path, library: Path, backups: Backups
) -> None:
    clone(library, there / "clean")
    commit(clone(library, there / "changed"), "local.txt", "mine")

    outcome = compare(backups, backups.run(there).archive, here)

    title = "Nested repositories that aren't here"
    section = outcome.out.partition(title)[2].partition("\n\n")[0]
    assert f"{there / 'clean'}. Remotes: {library}" in section
    assert str(there / "changed") in section
    assert f"{there / 'clean'}: " not in outcome.out
    commits = f"{there / 'changed'}: Commits that are missing here (1 in all)"
    assert commits in outcome.out
    assert NOTHING not in outcome.out


def test_clone_here_that_is_behind(
    there: Path, here: Path, library: Path, backups: Backups
) -> None:
    clone(library, here / "lib")
    commit(library, "code.py", "newer")
    commit(clone(library, there / "lib"), "local.txt", "mine")

    outcome = compare(backups, backups.run(there).archive, here)

    assert "main: 2 commits, 1 of them on a remote" in outcome.out


def test_removed_submodule(
    there: Path, here: Path, library: Path, backups: Backups
) -> None:
    add_submodule(there, library, "gone")
    commit(there / "gone", "local.txt", "mine")
    git(there, "rm", "-q", "-f", "--cached", "gone")
    shutil.rmtree(there / "gone")
    archive = backups.run(there).archive

    assert "Commits that are missing here (1 in all)" in (
        compare(backups, archive, here).out
    )
    assert NOTHING in compare(backups, archive, there).out


def test_only_some_files_of_a_nested_repository(
    there: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    with_work(clone(library, there / "lib"))
    archive = backups.run(there).archive

    outcome = backups.restore(
        archive, tmp_path / "new", "--only", "main/lib/new.txt",
        "--key", str(backups.key_file),
    )  # fmt: skip

    assert outcome.code == 0, outcome.err
    found = [path for path in (tmp_path / "new").rglob("*") if path.is_file()]
    assert found == [tmp_path / "new" / "main" / "lib" / "new.txt"]
