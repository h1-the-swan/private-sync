"""What is said about the repository around a plain directory."""

import os
import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups
from json_helpers import run_json
from project_helpers import Preview, git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


TITLE = "this directory is part of the git repository in "


def around(result: Preview, repo: Path) -> str:
    """What the note says about a repository after naming it."""
    start = f"  {TITLE}{repo}, whose history isn't saved with it. "
    (line,) = result.section("Notes").splitlines()
    assert line.startswith(start)
    assert result.code == 0
    return line.removeprefix(start)


def assert_no_note(result: Preview) -> None:
    assert result.code == 0
    assert TITLE not in result.out


def commits(number: int) -> str:
    """The note for several commits, or for none."""
    them = "them" if number else "its history"
    return (
        f"{number} commits on no remote change files in the directory. Back up the "
        f"repository to save {them}"
    )


ONE_COMMIT = (
    "1 commit on no remote changes files in the directory. Back up the repository to "
    "save that commit"
)


def commit(repo: Path, name: str, content: int | str = 10) -> None:
    write(repo / name, content)
    git(repo, "add", "-f", "--", f"./{name}")
    git(repo, "commit", "-q", "-m", f"change {name}")


def push(repo: Path) -> None:
    """Make every commit of the current branch count as pushed."""
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


def test_preview_names_the_repository_and_counts_unpushed_commits(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"docs/a.txt": 10, "b.txt": 10})
    push(repo)
    commit(repo, "docs/a.txt", 20)
    commit(repo, "docs/deep/c.txt")
    commit(repo, "b.txt", 20)
    before = tree_state(repo)

    result = preview(repo / "docs")

    assert result.code == 0
    assert result.section("Notes") == (
        f"  this directory is part of the git repository in {repo}, whose history "
        "isn't saved with it. 2 commits on no remote change files in the directory. "
        "Back up the repository to save them\n"
    )
    assert result.layer("small-private")[0] == "2"
    assert tree_state(repo) == before


def test_backup_says_it_in_the_output_and_in_the_archive(
    tmp_path: Path, home: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"docs/a.txt": 10, "b.txt": 10})
    before = tree_state(repo)

    run = backups.run(repo / "docs")

    assert run.code == 0
    assert f"{TITLE}{repo}, whose history" in run.out
    assert ONE_COMMIT in run.out
    unpacked = backups.verify(run.archive)
    assert unpacked.code == 0
    archive = run.unpack(tmp_path / "unpacked")
    assert f"- {TITLE}{repo}, whose history" in archive.not_included
    assert ONE_COMMIT in archive.not_included
    assert archive.notes == [("inside-repository", None, None)]
    assert [*archive.files] == ["main/a.txt"]
    assert tree_state(repo) == before


def test_json_has_the_note(tmp_path: Path, capsys) -> None:
    repo = make_repo(tmp_path / "repo", {"docs/a.txt": 10})

    run = run_json(capsys, "preview", repo / "docs", "--json")

    assert run.code == 0
    (note,) = run.preview["notes"]["items"]
    assert note["code"] == "inside-repository"
    assert ONE_COMMIT in note["message"]


# When the repository has history of the directory.


def test_no_note_without_history_of_the_directory(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "home", {".bashrc": 10, "photos": 10, "notes-old/a": 1})
    git(repo, "rm", "-q", "photos")  # A file that once had the name of the directory.
    git(repo, "commit", "-q", "-m", "remove")
    write(repo / ".gitignore", "music/\n")
    commit(repo, ".gitignore", "music/\n")
    for name in ("photos", "music", "notes"):
        write(repo / name / "a.txt", 10)
        assert_no_note(preview(repo / name))


def test_history_of_a_directory_without_tracked_files(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "data/x.csv")
    git(repo, "rm", "-q", "-r", "data")
    git(repo, "commit", "-q", "-m", "remove")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "side", "-m", "merge")
    commit(repo, ".gitignore", "/data/\n")
    write(repo / "data" / "y.csv", 10)

    assert around(preview(repo / "data"), repo) == commits(2)
    push(repo)
    git(repo, "branch", "-q", "-D", "side")
    assert around(preview(repo / "data"), repo) == commits(0)


def test_history_that_only_a_stash_has(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    write(repo / "data" / "x.csv", 10)
    git(repo, "add", "data")
    git(repo, "stash", "-q")
    write(repo / "data" / "y.csv", 10)

    assert around(preview(repo / "data"), repo) == commits(0)


def test_files_that_are_tracked_and_in_no_commit(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {})
    write(repo / "data" / "a.txt", 10)
    assert_no_note(preview(repo / "data"))

    git(repo, "add", "data")

    assert around(preview(repo / "data"), repo) == commits(0)


def test_commits_of_every_branch_and_checkout_count_once(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"src/a.txt": 10, "b.txt": 10})
    push(repo)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "--detach", str(linked))
    commit(linked, "src/detached.txt")
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "src/side.txt")
    git(repo, "checkout", "-q", "main")
    commit(repo, "src/main.txt")
    # This merge only brings together what others changed.
    git(repo, "merge", "-q", "side", "-m", "merge")

    assert around(preview(repo / "src"), repo) == commits(3)
    assert around(preview(linked / "src"), linked) == commits(3)

    write(repo / "src" / "a.txt", "changed in the merge")
    git(repo, "add", "src")
    git(repo, "commit", "-q", "--amend", "-m", "merge with a change")
    assert around(preview(repo / "src"), repo) == commits(4)


# Kinds of repositories, and ways to name the directory.


@pytest.mark.parametrize(
    "name", [":(exclude)x", ":!docs", "*", "[ab]", "-n", "a\\b", 'q"\n', "caf\udce9"]
)
def test_names_that_git_could_read_as_a_pattern(
    name: str, tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"docs/a.txt": 10, "a/x": 10})
    directory = repo / name
    write(directory / "b.txt", 10)
    assert_no_note(preview(directory))

    commit(repo, f"{name}/b.txt")

    assert around(preview(directory), repo) == ONE_COMMIT


def test_directory_reached_through_a_symlink(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"docs/a.txt": 10})
    (tmp_path / "link").symlink_to(repo / "docs")
    write(tmp_path / "elsewhere" / "b.txt", 10)
    (repo / "outside").symlink_to(tmp_path / "elsewhere")
    git(repo, "add", "outside")
    git(repo, "commit", "-q", "-m", "link")

    assert around(preview(tmp_path / "link"), repo) == ONE_COMMIT
    assert_no_note(preview(repo / "outside"))


def test_directory_in_a_submodule(tmp_path: Path, preview) -> None:
    source = make_repo(tmp_path / "source", {"src/a.txt": 10})
    repo = make_repo(tmp_path / "repo", {"b.txt": 10})
    git(repo, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add",
        str(source), "lib")  # fmt: skip
    git(repo, "commit", "-q", "-m", "submodule")
    commit(repo / "lib", "src/a.txt", 20)

    assert around(preview(repo / "lib" / "src"), repo / "lib") == ONE_COMMIT


def test_directories_of_a_bare_repository(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"hooks/a.txt": 10})
    bare = tmp_path / "bare.git"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(bare))
    write(bare / "hooks" / "a.txt", 10)
    write(repo / ".git" / "hooks" / "a.txt", 10)
    # Worktrees beside a bare repository, with a directory in none of them.
    beside = tmp_path / "beside"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(beside / ".bare"))
    write(beside / ".git", "gitdir: ./.bare\n")
    write(beside / "hooks" / "a.txt", 10)
    git(beside, "worktree", "add", "-q", str(beside / "tree"), "main")

    assert_no_note(preview(bare / "hooks"))
    assert_no_note(preview(repo / ".git" / "hooks"))
    assert_no_note(preview(beside / "hooks"))
    tree = beside / "tree"
    assert around(preview(tree / "hooks"), tree) == ONE_COMMIT


def test_shallow_clone(tmp_path: Path, preview) -> None:
    source = make_repo(tmp_path / "source", {"docs/a.txt": 10})
    commit(source, "docs/a.txt", 20)
    repo = tmp_path / "repo"
    git(tmp_path, "clone", "-q", "--depth=1", source.as_uri(), str(repo))
    write(repo / "other" / "a.txt", 10)
    assert around(preview(repo / "docs"), repo) == commits(0)
    commit(repo, "docs/b.txt")
    before = tree_state(repo)

    assert around(preview(repo / "docs"), repo) == ONE_COMMIT
    assert_no_note(preview(repo / "other"))
    assert tree_state(repo) == before


@pytest.mark.parametrize("kind", ["blob:none", "tree:0"])
def test_partial_clone_fetches_nothing(kind: str, tmp_path: Path, preview) -> None:
    source = make_repo(tmp_path / "source", {"docs/a.txt": 10, "gone/a.txt": 10})
    git(source, "config", "uploadpack.allowFilter", "true")
    git(source, "rm", "-q", "-r", "gone")
    git(source, "commit", "-q", "-m", "remove")
    commit(source, "docs/a.txt", 20)
    repo = tmp_path / "repo"
    git(tmp_path, "clone", "-q", f"--filter={kind}", source.as_uri(), str(repo))
    commit(repo, "docs/b.txt")
    write(repo / "gone" / "b.txt", 10)
    before = tree_state(repo)

    assert around(preview(repo / "docs"), repo) == ONE_COMMIT
    result = preview(repo / "gone")
    if kind == "blob:none":
        assert around(result, repo) == commits(0)
    else:  # git doesn't have the files of older commits, so it can't tell.
        assert_no_note(result)
    assert tree_state(repo) == before


def test_sparse_index_is_not_expanded(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"in/a.txt": 10, "out/deep/b.txt": 10})
    git(repo, "sparse-checkout", "set", "--cone", "--sparse-index", "in")
    # git has no tree object for this content until it expands the index.
    write(repo / "in" / "a.txt", 20)
    git(repo, "add", "in")
    write(repo / "out" / "deep" / "untracked.txt", 10)
    write(repo / "out" / "new" / "untracked.txt", 10)
    before = tree_state(repo)

    assert around(preview(repo / "out" / "deep"), repo) == ONE_COMMIT
    assert around(preview(repo / "in"), repo) == ONE_COMMIT
    assert_no_note(preview(repo / "out" / "new"))
    assert tree_state(repo) == before


def test_merge_with_a_sparse_index(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"in/a.txt": 10, "out/deep/b.txt": 10})
    git(repo, "switch", "-q", "-c", "side")
    commit(repo, "out/deep/side.txt")
    git(repo, "switch", "-q", "main")
    commit(repo, "out/deep/main.txt")
    git(repo, "merge", "-q", "--no-edit", "side")
    git(repo, "sparse-checkout", "set", "--cone", "--sparse-index", "in")
    write(repo / "in" / "a.txt", 20)
    git(repo, "add", "in")
    write(repo / "out" / "deep" / "untracked.txt", 10)
    before = tree_state(repo)

    assert around(preview(repo / "out" / "deep"), repo) == commits(3)
    assert tree_state(repo) == before


def test_other_worktrees_are_not_looked_at(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo", {"docs/a.txt": 10})
    linked = tmp_path / "linked"  # It may be on a drive that no longer responds.
    git(repo, "worktree", "add", "-q", str(linked))
    touched = []

    def record(name: str) -> None:
        real = getattr(os, name)

        def call(path=".", *args, **options):
            if str(linked) in str(path):
                touched.append((name, path))
            return real(path, *args, **options)

        monkeypatch.setattr(os, name, call)

    for name in ("scandir", "listdir", "stat", "lstat", "readlink", "open"):
        record(name)

    assert around(preview(repo / "docs"), repo) == ONE_COMMIT
    assert touched == []


def test_core_bare_set_by_mistake(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"docs/a.txt": 10})
    git(repo, "config", "core.bare", "true")

    assert around(preview(repo / "docs"), repo) == ONE_COMMIT


def test_project_with_its_own_repository_has_no_note(tmp_path: Path, preview) -> None:
    outer = make_repo(tmp_path / "outer", {"lib/a.txt": 10})
    make_repo(outer / "lib", {"a.txt": 10})

    assert_no_note(preview(outer / "lib"))
    assert_no_note(preview(outer, "--no-worktrees"))


# Repositories that git can't use.


def break_head(repo: Path) -> None:
    (repo / ".git" / "HEAD").unlink()


def break_index(repo: Path) -> None:
    write(repo / ".git" / "index", b"nonsense")


def break_git_file(repo: Path) -> None:
    shutil.rmtree(repo / ".git")
    write(repo / ".git", "gitdir: nowhere\n")


def link_to_itself(repo: Path) -> None:
    shutil.rmtree(repo / ".git")
    (repo / ".git").symlink_to(".git")


def make_unreadable(repo: Path) -> None:
    (repo / ".git").chmod(0)


def break_objects(repo: Path) -> None:
    shutil.rmtree(repo / ".git" / "objects")
    (repo / ".git" / "objects").mkdir()


@pytest.mark.parametrize(
    "damage",
    [
        break_head,
        break_index,
        break_git_file,
        link_to_itself,
        make_unreadable,
        break_objects,
    ],
)
def test_repository_that_git_cannot_use(
    damage, tmp_path: Path, home: Path, backups: Backups
) -> None:
    # The one further out has the directory too, and isn't taken for the one around it.
    outer = make_repo(home / "outer", {"repo/docs/a.txt": 10})
    repo = make_repo(outer / "repo", {"docs/a.txt": 10})
    damage(repo)
    try:
        run = backups.run(repo / "docs")
    finally:
        if damage is make_unreadable:
            (repo / ".git").chmod(0o755)

    assert run.code == 0
    assert str(outer) + "," not in run.out
    if damage is break_objects:  # The index still has the files.
        assert f"{TITLE}{repo}, " in run.out
        assert "Git can't count the commits on no remote" in run.out
    elif damage is break_index:  # The commits are intact.
        assert f"{TITLE}{repo}, " in run.out
        assert ONE_COMMIT in run.out
    else:
        assert TITLE not in run.out


def test_repository_of_another_user(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo", {"docs/a.txt": 10})
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")

    assert_no_note(preview(repo / "docs"))
