"""What the output of a restore says first, and what it calls a copied git directory."""

import os
import shutil
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups, Outcome
from nested_helpers import clone, make_library
from project_helpers import git, make_repo, write
from recording_remote import Remote

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

COMPLETE = "The Project itself is complete. "
RESTORED = "Everything that the Archive has of the Project itself is restored. "
ONE_NEEDS_REMOTE = "1 nested repository still needs its remote."
ONLY_NESTED = "The problems listed below concern only nested repositories."


@pytest.fixture
def library(tmp_path: Path) -> Path:
    return make_library(tmp_path / "library")


@pytest.fixture
def repo(home: Path) -> Path:
    return make_repo(home / "repo", {"a.txt": "a"})


def broken(repo: Path) -> Path:
    """Make git refuse a repository."""
    write(repo / ".git" / "refs" / "heads" / "broken", "garbage\n")
    return repo


def summary(outcome: Outcome) -> str:
    """What the output says before anything else."""
    return outcome.out.partition("Restored: ")[0]


def test_project_is_complete_when_only_nested_repositories_need_remotes(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    one = backups.run(repo).archive
    clone(library, repo / "other")
    two = backups.run(repo).archive

    outcome = backups.restore(one, tmp_path / "one")
    assert outcome.code == 1
    assert summary(outcome) == f"{COMPLETE}{ONE_NEEDS_REMOTE}\n"
    outcome = backups.restore(two, tmp_path / "two")
    assert outcome.code == 1
    assert summary(outcome) == (
        f"{COMPLETE}2 nested repositories still need their remotes.\n"
    )


def test_nothing_is_said_first_when_the_restore_has_no_problem(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    key = ("--key", str(backups.key_file))

    outcome = backups.restore(
        backups.run(repo).archive,
        tmp_path / "new",
        *key,
        "--history-from",
        str(library),
    )

    assert outcome.code == 0
    assert summary(outcome) == ""


def test_nested_repositories_in_different_states(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    """The problems of nested repositories don't make the Project incomplete."""
    clone(library, repo / "lib")
    make_repo(repo / "own", {"b.txt": "b"})
    broken(make_repo(repo / "refused", {"c.txt": "c"}))
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    broken(make_repo(linked / "refused", {"d.txt": "d"}))
    unreadable = write(repo / "own" / "unreadable.txt", "secret")
    unreadable.chmod(0)

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (1, 1)
    assert "own/unreadable.txt" in outcome.out or os.geteuid() == 0
    assert summary(outcome) == f"{COMPLETE}{ONE_NEEDS_REMOTE}\n{ONLY_NESTED}\n"
    shutil.rmtree(repo / "lib")
    outcome = backups.restore(backups.run(repo).archive, tmp_path / "without")
    assert summary(outcome) == f"{COMPLETE}\n{ONLY_NESTED}\n".replace(" \n", "\n")


@pytest.mark.parametrize("kind", ["submodule", "bare"])
def test_problem_of_a_nested_repository_without_a_checkout(
    kind: str, repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    place = repo / ("old.git" if kind == "bare" else ".git/modules/old")
    place.parent.mkdir(exist_ok=True)
    git(repo, "clone", "-q", "--bare", str(library), str(place))
    write(place / "refs" / "heads" / "broken", "garbage\n")

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (1, 1)
    assert summary(outcome) == f"{COMPLETE}{ONE_NEEDS_REMOTE}\n{ONLY_NESTED}\n"


def _unreadable_file(repo: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    write(repo / "unreadable.txt", "secret").chmod(0)


def _missing_worktree(repo: Path) -> None:
    git(repo, "worktree", "add", "-q", str(repo.parent / "linked"))
    shutil.rmtree(repo.parent / "linked")


def _name_like_git(repo: Path) -> None:
    write(repo / "d" / ".GIT", "x")


@pytest.mark.parametrize(
    "spoil", [broken, _unreadable_file, _missing_worktree, _name_like_git]
)
def test_project_with_a_problem_of_its_own_is_not_called_complete(
    spoil, repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    spoil(repo)

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 1
    assert "Not complete: nested repositories" in outcome.out
    assert summary(outcome) == ""
    assert "itself" not in outcome.out


def test_project_that_needs_its_own_remote(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    remote = tmp_path / "remote.git"
    git(repo, "clone", "-q", "--bare", str(repo), str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "fetch", "-q")
    clone(library, repo / "lib")
    backups.save_only_unpushed("~/repo")
    archive = backups.run(repo).archive
    key = ("--key", str(backups.key_file))

    alone = backups.restore(archive, tmp_path / "alone")
    base = backups.restore(
        archive, tmp_path / "base", *key, "--history-from", str(remote)
    )

    assert (alone.code, base.code) == (1, 1)
    assert "itself" not in alone.out
    assert summary(base) == f"{COMPLETE}{ONE_NEEDS_REMOTE}\n"


def test_project_that_is_a_partial_clone(
    home: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    remote = Remote(tmp_path)
    lacking = remote.clone(home / "lacking", "--filter=blob:none", "--no-checkout")
    git(lacking, "read-tree", "HEAD")
    whole = remote.clone(home / "whole", "--filter=blob:none")
    outcomes = []
    for project in (lacking, whole):
        clone(library, project / "lib")
        run = backups.run(project)
        outcomes.append(backups.restore(run.archive, tmp_path / project.name))

    assert [it.code for it in outcomes] == [1, 1]
    # A clone without some of the older content is never called complete.
    assert COMPLETE not in outcomes[0].out + outcomes[1].out
    assert summary(outcomes[1]) == f"{RESTORED}{ONE_NEEDS_REMOTE}\n"


def test_archive_with_less_than_the_whole_project(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))

    for options in (("--no-worktrees",), ("--through", "everything-else")):
        archive = backups.run(repo, *options).archive
        outcome = backups.restore(archive, tmp_path / options[0].strip("-"))
        assert outcome.code == 1
        assert summary(outcome) == f"{RESTORED}{ONE_NEEDS_REMOTE}\n"


def test_restoring_some_files_says_nothing_of_the_project(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    write(repo / "new.txt", "new")
    key = ("--key", str(backups.key_file))

    outcome = backups.restore(
        backups.run(repo).archive, tmp_path / "new", *key, "--only", "main/new.txt"
    )

    assert outcome.code == 0
    assert "itself" not in outcome.out


# Copied git directories.


def test_each_message_about_a_copied_git_directory_names_its_repository(
    repo: Path, tmp_path: Path, backups: Backups, preview
) -> None:
    for name in ("first", "second"):
        broken(make_repo(repo / name, {"b.txt": name}))
    broken(repo)
    run = backups.run(repo)

    outcome = backups.restore(run.archive, tmp_path / "new")

    new = tmp_path / "new"
    aside = new / "repo-not-in-effect"
    assert outcome.section("What is left of git directories") == [
        f"{new / 'repo'}: {aside / 'git-directory'}",
        f"{new / 'repo' / 'first'}: {aside / 'nested/1/git-directory'}",
        f"{new / 'repo' / 'second'}: {aside / 'nested/2/git-directory'}",
    ]
    lost = "refs that git couldn't read, or whose objects are missing"

    def places(root: Path, indent: str = "    ") -> str:
        return "".join(
            f"{indent}- {it}\n" for it in (root, root / "first", root / "second")
        )

    assert f"  {lost}, aren't restored: refs/heads/broken\n{places(new / 'repo')}" in (
        outcome.out
    )
    assert f"\n{repo}: git couldn't use the repository when it was saved" in outcome.out
    first = (aside / "nested/1/HOW-TO-TURN-ON.txt").read_text()
    assert str(new / "repo" / "first") in first
    verified = backups.verify(run.archive)
    assert f"  {lost}, aren't restored: refs/heads/broken\n{places(repo)}" in (
        verified.out
    )
    key = ("--key", str(backups.key_file))
    compared = backups.outcome("compare", str(run.archive), str(repo), *key)
    text = "Staged content isn't compared, because git couldn't use the repository "
    assert f"\n{text}when it was saved.\n{places(repo, '  ')}" in compared.out
    assert "without its git history" not in compared.out
    not_included = run.unpack(tmp_path / "unpacked").not_included
    copied = "all files are split by size, and an Archive that includes history"
    assert f"\n- {copied}" in not_included
    assert f"\n  - {repo}\n  - main/first\n  - main/second\n" in not_included
    for output in (preview(repo), run, outcome, verified, compared):
        assert output.out.count(f"\n  {copied}") == 1
        problem = output.out.partition(f"\n  {copied}")[2]
        assert problem.splitlines()[1] == f"    - {repo}"


@pytest.mark.parametrize("options", [("--depth=2",), ("--filter=blob:none",)])
def test_shallow_or_partial_clone_is_nowhere_called_damaged(
    options: tuple[str, ...], home: Path, tmp_path: Path, backups: Backups
) -> None:
    """Neither one that is saved as usual, nor one that git can't use."""
    remote = Remote(tmp_path)
    project = remote.clone(home / "project", *options)
    remote.clone(project / "usable", *options)
    broken(remote.clone(project / "refused", *options))
    key = ("--key", str(backups.key_file))
    for number, change in enumerate((lambda it: it, broken)):
        change(project)
        run = backups.run(project)
        archive = str(run.archive)
        unpacked = run.unpack(tmp_path / f"unpacked{number}")
        new = tmp_path / f"new{number}"
        found = [
            run.out,
            backups.restore(run.archive, new).out,
            backups.verify(run.archive).out,
            backups.outcome("compare", archive, str(project), *key).out,
            backups.outcome("compare", archive, str(make_repo(
                home / f"empty{number}", {"x": "x"})), *key).out,
            unpacked.restore,
            unpacked.not_included,
            *(file.read_text() for file in new.rglob("HOW-TO-TURN-ON.txt")),
            *(file.read_text() for file in new.glob("*.sh")),
        ]  # fmt: skip
        assert "git couldn't use" in "".join(found)
        for text in found:
            assert "damage" not in text.lower()


@pytest.mark.parametrize(
    "code, start",
    [
        ("lfs-object-not-saved", RESTORED),
        ("lfs-objects-on-remote", RESTORED),
        ("git-crypt-key-not-saved", RESTORED),
        ("outside-checkouts", RESTORED),
        ("inside-repository", RESTORED),
        ("special-file", RESTORED),
        ("of-another-version", RESTORED),
        ("moved-worktree", COMPLETE),
        ("unused-ignore-file", COMPLETE),
        ("setting-without-effect", COMPLETE),
    ],
)
def test_notes_on_content_that_is_not_saved(
    code: str, start: str, repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    """Also with one that this version doesn't know."""
    clone(library, repo / "lib")
    backups.without_encryption()
    archive = backups.run(repo).archive
    for place, expected in ((None, start), ("lib", COMPLETE)):
        note = {
            "code": code, "message": "a note", "checkout": place and "main",
            "path": place,
        }  # fmt: skip
        forgery = Forgery(archive)
        forgery.change_manifest(lambda it, note=note: it.update(notes=[note]))
        changed = forgery.write(tmp_path / f"{place}.tar.gz")
        outcome = backups.outcome("restore", str(changed), str(tmp_path / f"{place}"))
        assert summary(outcome) == f"{expected}{ONE_NEEDS_REMOTE}\n"


def test_key_that_an_unencrypted_archive_leaves_out(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    write(repo / ".git" / "git-crypt" / "keys" / "default", "key")
    backups.without_encryption()

    archive = backups.run(repo).archive
    outcome = backups.outcome("restore", str(archive), str(tmp_path / "new"))

    assert summary(outcome) == f"{RESTORED}{ONE_NEEDS_REMOTE}\n"


def test_copied_git_directory_is_never_called_complete(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    broken(repo)
    backups.without_encryption()
    forgery = Forgery(backups.run(repo).archive)
    forgery.change_manifest(lambda manifest: manifest.update(problems=[]))
    archive = forgery.write(tmp_path / "changed.tar.gz")

    outcome = backups.outcome("restore", str(archive), str(tmp_path / "new"))

    assert outcome.code == 1
    assert "itself" not in outcome.out


# Backups.


def test_backup_counts_repositories_that_need_a_remote(
    repo: Path, library: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    alone = " ".join(backups.run(repo).out.split())
    make_repo(repo / "own", {"b.txt": "b"})
    one = " ".join(backups.run(repo).out.split())
    clone(library, repo / "other")
    two = " ".join(backups.run(repo).out.split())

    rest = "or another clone, for the older commits and the unchanged files."
    assert f"1 A restore also needs its remote, {rest}" in alone
    assert f"2 For 1 of them, a restore also needs its remote, {rest}" in one
    assert f"3 For 2 of them, a restore also needs their remotes, {rest}" in two
