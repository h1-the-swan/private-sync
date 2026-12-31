"""Less common kinds of nested repositories, and what Rules and suggestions do."""

import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups
from json_helpers import run_json
from nested_helpers import add_submodule, clone, commit, make_library
from project_helpers import git, make_repo, tree_state, write, write_sparse

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


@pytest.fixture
def library(tmp_path: Path) -> Path:
    return make_library(tmp_path / "library")


@pytest.fixture
def repo(home: Path) -> Path:
    return make_repo(home / "repo", {"a.txt": "a"})


def test_repository_that_is_tracked_without_a_submodule_entry(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = clone(library, repo / "lib")
    mine = commit(nested, "local.txt", "mine")
    git(repo, "-c", "advice.addEmbeddedRepo=false", "add", "lib")
    git(repo, "commit", "-q", "-m", "add a repository")
    write(nested / "new.txt", "new")
    before = tree_state(repo)

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 1)
    assert tree_state(repo) == before
    restored = tmp_path / "new" / "repo"
    assert git(restored / "lib", "rev-parse", "HEAD").strip() == mine
    assert (restored / "lib" / "new.txt").read_text() == "new"
    assert f"160000 commit {mine}\tlib" in git(restored, "ls-tree", "HEAD")


def test_submodule_that_was_never_initialised(
    repo: Path, library: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    add_submodule(repo, library, "lib")
    git(repo, "commit", "-q", "-m", "add a submodule")
    fresh = clone(repo, home / "fresh")

    run = backups.run(fresh)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 0), run.out + outcome.out
    restored = tmp_path / "new" / "fresh"
    assert list((restored / "lib").iterdir()) == []
    assert git(restored, "status", "--porcelain") == ""
    assert "lib" in run.unpack(tmp_path / "unpacked").not_included


def test_rule_that_names_a_layer(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = clone(library, repo / "lib")
    commit(nested, "local.txt", "mine")
    write(nested / "new.txt", "new")
    write(nested / "secret.env", "TOKEN=1")
    write(repo / ".private-sync-rules", "extras /lib/\n")

    small = backups.run(repo, "--through", "small-private").unpack(tmp_path / "small")
    full = backups.run(repo).unpack(tmp_path / "full")

    inside = {path.name for path in (small.root / "main/lib").rglob("*")}
    assert not inside & {"new.txt", "secret.env"}
    assert (full.root / "main/lib/new.txt").read_text() == "new"
    assert (full.root / "main/lib/secret.env").exists()
    # A Layer for its files doesn't move its history.
    assert len(small.manifest["nested_repositories"]) == 1


def test_suggestions_for_large_content(
    repo: Path, library: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("mine", "pushed"):
        nested = clone(library, repo / name)
        for number in range(3):
            write_sparse(nested / f"{number}.env", 90)
    commit(repo / "mine", "local.txt", "mine")

    items = run_json(capsys, "preview", "--json", repo).preview["large_items"]["items"]

    assert {item["path"] for item in items} == {"mine/", "pushed/"}
    for item in items:
        suggested = {it["code"] for it in item["suggestions"]}
        withheld = {it["reason_code"] for it in item["withheld"]}
        if item["path"] == "mine/":
            assert suggested == {"move-to-extras"}
            assert withheld == {"holds-nested-repository"}
        else:
            assert (suggested, withheld) == ({"move-to-extras", "leave-out"}, set())


def test_only_a_large_file_in_a_nested_repository_can_be_left_out(
    repo: Path, library: Path, preview, tmp_path: Path
) -> None:
    nested = clone(library, repo / "lib")
    commit(nested, "local.txt", "mine")
    write_sparse(nested / "large.env", 200)

    result = preview(repo)
    assert "never /lib/large.env" in result.out
    write(tmp_path / "rules", "never /lib/large.env\n")
    after = preview(repo, "--rules", str(tmp_path / "rules"))

    assert after.layer("everything-else") == ("0", "0 B")
    assert "lib: 1 commit on no remote" in after.out


def test_problem_in_a_run_for_several_projects(
    home: Path, library: Path, preview
) -> None:
    repo = make_repo(home / "code" / "one", {"a.txt": "a"})
    make_repo(home / "code" / "two", {"a.txt": "a"})
    nested = clone(library, repo / "lib")
    (nested / ".git" / "HEAD").unlink()

    result = preview(home / "code", "--multi-project")

    assert result.code == 1
    assert "lib" in result.out
    assert "library" not in result.section("Summary")


# Checkouts in places that a restore has to look at closely.


def test_file_tracked_where_the_project_has_a_worktree(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    """The nested repository tracks `linked/a.txt`, which the worktree has too."""
    nested = make_repo(repo / "own", {"linked/a.txt": "of the nested", "b.txt": "b"})
    shutil.rmtree(nested / "linked")
    git(repo, "worktree", "add", "-q", str(nested / "linked"))
    write(nested / "linked" / "new.txt", "new")

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 0), outcome.out
    restored = tmp_path / "new" / "repo" / "own"
    assert (restored / "linked" / "a.txt").read_text() == "a"
    for place in ("", "linked"):
        status = git(nested / place, "status", "--porcelain")
        assert git(restored / place, "status", "--porcelain") == status


@pytest.mark.parametrize("kind", ["linked", "main"])
def test_copies_of_a_checkout_with_its_git_file(
    kind: str, repo: Path, tmp_path: Path, backups: Backups
) -> None:
    """git knows of one place at most, so an Archive can mix up the copies."""
    if kind == "linked":
        own = make_repo(repo / "own", {"b.txt": "b"})
        git(own, "worktree", "add", "-q", str(repo / "gone"))
        source = repo / "gone"
    else:
        source = make_repo(repo / "gone", {"b.txt": "b"})
        separate = str(tmp_path / "separate")
        git(source, "init", "-q", "--separate-git-dir", separate)
    for name in ("c1", "c2"):
        shutil.copytree(source, repo / name)
        write(repo / name / "new.txt", f"in {name}")
        write(repo / name / "b.txt", f"changed in {name}")
    shutil.rmtree(source)

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 0), run.out + outcome.out + outcome.err
    places = {
        path.read_text().removeprefix("in "): path.parent
        for path in (tmp_path / "new").rglob("new.txt")
    }
    assert places.keys() == {"c1", "c2"}
    for name, place in places.items():
        assert place.name == name
        assert (place / "b.txt").read_text() == f"changed in {name}"
    in_project = tmp_path / "new" / "repo"
    misplaced = {
        name: place for name, place in places.items() if place != in_project / name
    }
    assert misplaced
    assert outcome.section("Checkouts of nested repositories that aren't in") == [
        f"main/{name}: {place}" for name, place in sorted(misplaced.items())
    ]
    assert outcome.section("Nested repositories without a checkout") == []


def copy_twice(repo: Path, library: Path) -> int:
    """The submodule has no checkout any more, and both copies name its place."""
    add_submodule(repo, library, "sub")
    git(repo, "commit", "-q", "-m", "add a submodule")
    for name in ("x.git", "y.git"):
        shutil.copytree(repo / ".git" / "modules" / "sub", repo / name)
    git(repo, "submodule", "deinit", "-q", "-f", "sub")
    return 2


def copy_beside_the_submodule(repo: Path, library: Path) -> int:
    """The relative path in the copy leads to the submodule from there too."""
    add_submodule(repo, library, "sub")
    git(repo, "commit", "-q", "-m", "add a submodule")
    write(repo / "sub" / "new.txt", "of the submodule")
    copy = repo / "old" / "copies" / "sub"
    shutil.copytree(repo / ".git" / "modules" / "sub", copy)
    assert git(copy, "rev-parse", "--show-toplevel").strip() == str(repo / "sub")
    return 1


def damage_git_file(repo: Path, library: Path) -> int:
    nested = make_repo(repo / "own", {"b.txt": "b"})
    git(nested, "init", "-q", "--separate-git-dir", str(repo / "own.git"))
    git(nested, "config", "core.worktree", str(nested))
    write(nested / "new.txt", "of its own")
    write(nested / ".git", "damaged")
    return 1


@pytest.mark.parametrize(
    "prepare", [copy_twice, copy_beside_the_submodule, damage_git_file]
)
def test_git_directory_that_names_the_place_of_another(
    prepare, repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    """`core.worktree` says where a main checkout is, but another repository, or none,
    can be there."""
    beside = prepare(repo, library)
    contents = {
        path.relative_to(repo): path.read_text() for path in repo.rglob("new.txt")
    }

    run = backups.run(repo)
    archive = str(run.archive)
    key = ("--key", str(backups.key_file))
    verified = backups.outcome("verify", archive, *key)
    restored = backups.restore(run.archive, tmp_path / "new")
    if prepare is damage_git_file:  # Comparing with it needs a repository that works.
        write(repo / "own" / ".git", f"gitdir: {repo / 'own.git'}\n")
    compared = backups.outcome("compare", archive, str(repo), *key)

    for outcome in (run, verified, restored, compared):
        assert outcome.code in (0, 1), outcome.err
    for path, content in contents.items():
        assert (tmp_path / "new" / "repo" / path).read_text() == content
    listed = restored.section("Nested repositories without a checkout")
    assert len(listed) == beside
    for line in listed:
        place = Path(line.rpartition(": ")[2])
        assert place.parent == tmp_path / "new"
        git(place, "rev-parse", "--verify", "HEAD")
