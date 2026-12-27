"""What a backup saves of a Project's git history, and restoring it by hand."""

import shutil
import subprocess
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


def refs(repo: Path) -> dict[str, str]:
    lines = git(repo, "for-each-ref", "--format=%(refname) %(objectname) %(symref)")
    return dict(line.split(" ", 1) for line in lines.splitlines())


def commit(repo: Path, message: str, *options: str) -> str:
    git(repo, "commit", "-q", "--allow-empty", "-m", message, *options)
    return git(repo, "rev-parse", "HEAD").strip()


def test_every_ref_is_restored(home: Path, tmp_path: Path, backups: Backups) -> None:
    upstream = make_repo(tmp_path / "upstream", {"a.txt": "a"})
    git(upstream, "branch", "other")
    repo = home / "repo"
    git(tmp_path, "clone", "-q", str(upstream), str(repo))
    git(repo, "branch", "not-checked-out")
    commit(repo, "local")
    git(repo, "tag", "-a", "v1", "-m", "version 1")
    git(repo, "tag", "plain")
    git(repo, "tag", "blob", git(repo, "rev-parse", "HEAD:a.txt").strip())
    git(repo, "notes", "add", "-m", "note")
    # Awkward names: some that differ only in case, and tags named like branches.
    git(repo, "branch", "Case")
    git(repo, "branch", "case", "HEAD~1")
    git(repo, "branch", "it's-$HOME")
    git(repo, "worktree", "add", "-q", "-b", "twice", str(home / "linked"))
    git(repo, "tag", "twice", "HEAD~1")
    git(repo, "tag", "main", "HEAD~1")
    before = tree_state(repo)

    run = backups.run(repo)

    assert run.code == 0
    assert tree_state(repo) == before
    unpacked = run.unpack(tmp_path / "unpacked")
    saved = unpacked.manifest["git"]
    assert saved["symbolic_refs"] == [
        {"name": "refs/remotes/origin/HEAD", "target": "refs/remotes/origin/main"}
    ]
    names = [ref["name"] for ref in saved["refs"]]
    assert len(names) == len(set(names)) == len(refs(repo)) - 1
    heads = git(
        repo, "bundle", "list-heads", str(unpacked.root / saved["bundle"]["path"])
    )
    assert heads.count(" refs/remotes/origin/main\n") == 1

    restored = unpacked.follow_instructions()

    assert refs(restored) == refs(repo)
    assert git(restored, "symbolic-ref", "HEAD") == "refs/heads/main\n"
    assert git(restored, "status", "--porcelain") == ""
    assert git(restored, "fsck", "--strict") == ""
    assert git(restored, "config", "remote.origin.url").strip() == str(upstream)
    linked = unpacked.root / "restored-worktrees" / "linked"
    assert git(linked, "symbolic-ref", "HEAD") == "refs/heads/twice\n"


def test_unsaved_work_is_put_over_the_history(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a", "b.txt": "b", ".gitignore": ".env"})
    outside = write(tmp_path / "outside.txt", "outside")
    (repo / "link").symlink_to(outside)
    git(repo, "add", "link")
    git(repo, "commit", "-q", "-m", "link")
    linked = home / "it's linked"
    git(repo, "worktree", "add", "-q", "-b", "feature", str(linked))
    write(repo / "a.txt", "edited")
    write(repo / ".env", "TOKEN=1")
    # A file now takes the place of a tracked symlink.
    (repo / "link").unlink()
    write(repo / "link", "a file")
    write(linked / "b.txt", "edited there")

    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")
    restored = unpacked.follow_instructions()

    names = [item["worktree"] for item in unpacked.manifest["checkouts"]]
    [_, worktree] = names
    restored_linked = unpacked.root / "restored-worktrees" / worktree
    for source, copy in ((repo, restored), (linked, restored_linked)):
        assert git(copy, "status", "--porcelain") == git(
            source, "status", "--porcelain"
        )
        for path in source.iterdir():
            if path.name != ".git":
                assert (copy / path.name).read_bytes() == path.read_bytes()
    assert outside.read_text() == "outside"
    assert git(restored_linked, "symbolic-ref", "HEAD") == "refs/heads/feature\n"


def test_commits_of_detached_heads_are_saved(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    linked, gone = home / "linked", home / "gone"
    git(repo, "worktree", "add", "-q", "--detach", str(linked))
    git(repo, "worktree", "add", "-q", "--detach", str(gone))
    in_linked = commit(linked, "in linked")
    in_gone = commit(gone, "in gone")
    shutil.rmtree(gone)
    git(repo, "checkout", "-q", "--detach")
    in_main = commit(repo, "in main")

    run = backups.run(repo)

    assert run.code == 1
    assert "missing worktree gone" in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.problems == [("missing-worktree", None, None)]
    states = {
        item["worktree"]: (item["state"], item["head"]["commit"])
        for item in unpacked.manifest["checkouts"]
    }
    assert states == {
        None: ("included", in_main),
        "gone": ("missing", in_gone),
        "linked": ("included", in_linked),
    }

    restored = unpacked.follow_instructions()

    assert git(restored, "rev-parse", "HEAD").strip() == in_main
    copy = unpacked.root / "restored-worktrees" / "linked"
    assert git(copy, "rev-parse", "HEAD").strip() == in_linked
    # No Checkout holds this one, so its ref stays, and the instructions name it.
    [extra] = set(refs(restored)) - set(refs(repo))
    assert git(restored, "rev-parse", extra).strip() == in_gone
    assert f"- {extra}: gone" in unpacked.restore

    # The names that were added must not clash when the restored copy is backed up.
    shutil.move(restored, home / "again")
    git(home / "again", "worktree", "prune")
    second = commit(home / "again", "second")
    again = backups.run(home / "again").unpack(tmp_path / "again")
    assert git(again.follow_instructions(), "rev-parse", "HEAD").strip() == second


@pytest.mark.parametrize("other_branch", [False, True])
def test_branch_without_commits(
    other_branch: bool, home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"} if other_branch else {})
    if other_branch:
        git(repo, "switch", "-q", "--orphan", "fresh")
    write(repo / "new.txt", "new")
    head = git(repo, "symbolic-ref", "HEAD")

    run = backups.run(repo)

    assert run.code == 0
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.manifest["git"]["head"]["commit"] is None
    assert (unpacked.manifest["git"]["bundle"] is None) is not other_branch
    restored = unpacked.follow_instructions()
    assert git(restored, "symbolic-ref", "HEAD") == head
    assert refs(restored) == refs(repo)
    assert git(restored, "status", "--porcelain") == "?? new.txt\n"


def test_worktree_on_a_branch_without_commits(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    git(repo, "worktree", "add", "-q", "--orphan", "-b", "fresh", str(home / "linked"))
    write(home / "linked" / "new.txt", "new")

    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")
    unpacked.follow_instructions()

    copy = unpacked.root / "restored-worktrees" / "linked"
    assert git(copy, "symbolic-ref", "HEAD") == "refs/heads/fresh\n"
    assert (copy / "new.txt").read_text() == "new"


def test_sha256_repository(home: Path, tmp_path: Path, backups: Backups) -> None:
    repo = home / "repo"
    git(home, "init", "-q", "-b", "main", "--object-format=sha256", str(repo))
    write(repo / "a.txt", "a")
    git(repo, "add", "a.txt")
    commit(repo, "initial")

    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")

    assert unpacked.manifest["git"]["object_format"] == "sha256"
    assert refs(unpacked.follow_instructions()) == refs(repo)


def test_repository_that_borrows_objects_from_others(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    first = make_repo(tmp_path / "first", {"a.txt": "a"})
    second = tmp_path / 'the "second"'
    git(tmp_path, "clone", "-q", "--shared", str(first), str(second))
    commit(second, "second")
    third = home / "third"
    git(tmp_path, "clone", "-q", "--shared", str(second), str(third))
    commit(third, "third")

    unpacked = backups.run(third).unpack(tmp_path / "unpacked")
    shutil.rmtree(first)

    restored = unpacked.follow_instructions()
    assert git(restored, "log", "--format=%s") == "third\nsecond\ninitial\n"
    assert git(restored, "fsck") == ""


def test_replaced_objects_are_saved_as_they_are(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    first = git(repo, "rev-parse", "HEAD").strip()
    commit(repo, "second")
    commit(repo, "third")
    git(repo, "replace", "--graft", "HEAD")

    restored = backups.run(repo).unpack(tmp_path / "unpacked").follow_instructions()

    assert refs(restored) == refs(repo)
    history = git(restored, "--no-replace-objects", "rev-list", "HEAD")
    assert first in history


def test_settings_of_the_user_and_of_a_calling_git_have_no_effect(
    home: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    other = make_repo(tmp_path / "other", {})
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other / "index"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(other / ".git" / "objects"))
    monkeypatch.setenv("GIT_DEFAULT_REF_FORMAT", "reftable")
    monkeypatch.setenv("GIT_DEFAULT_HASH", "sha256")

    run = backups.run(repo)

    for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"):
        monkeypatch.delenv(name)
    assert run.code == 0
    unpacked = run.unpack(tmp_path / "unpacked")
    assert refs(unpacked.follow_instructions()) == refs(repo)


def test_what_is_not_saved_of_git_is_listed(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    write(repo / "a.txt", "stashed")
    git(repo, "stash")
    words = ("stashes", "staged content", "merge, rebase", "hooks, `info/exclude`")

    everything = backups.run(repo).unpack(tmp_path / "everything")
    early = backups.run(repo, "--through", "unsaved").unpack(tmp_path / "early")

    assert "such as those that only a reflog has" in everything.not_included
    for word in words:
        assert word not in everything.not_included
        assert word in early.not_included
    names = [ref["name"] for ref in everything.manifest["git"]["refs"]]
    assert names == ["refs/heads/main"]
    assert len(everything.manifest["git"]["stashes"]) == 1
    assert early.manifest["git"]["stashes"] == early.manifest["git"]["files"] == []
    assert not (early.root / "git").exists()


# Repositories without a usable or complete history.


@pytest.mark.parametrize("option", ["--depth=1", "--filter=blob:none"])
def test_incomplete_clone_without_its_history(
    option: str, home: Path, tmp_path: Path, backups: Backups
) -> None:
    source = make_repo(tmp_path / "source", {"a.txt": "a"})
    commit(source, "second")
    git(source, "config", "uploadpack.allowFilter", "true")
    repo = home / "repo"
    git(tmp_path, "clone", "-q", option, source.as_uri(), str(repo))
    write(repo / "new.txt", "new")

    run = backups.run(repo, "--through", "unsaved")
    assert run.code == 0
    assert set(run.unpack(tmp_path / "unpacked").files) == {"main/new.txt"}


@pytest.mark.parametrize("damage", ["ref", "missing commit", "object", "config"])
def test_damaged_repository_is_copied_as_it_is(
    damage: str, home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    if damage == "ref":
        write(repo / ".git" / "refs" / "heads" / "broken", "garbage\n")
    elif damage == "missing commit":
        write(repo / ".git" / "refs" / "heads" / "broken", "1" * 40 + "\n")
    elif damage == "object":
        name = git(repo, "rev-parse", "HEAD:a.txt").strip()
        (repo / ".git" / "objects" / name[:2] / name[2:]).unlink()
    else:
        write(repo / ".git" / "config", "[broken\n")

    run = backups.run(repo)

    assert run.code == 1
    assert "git failed: " in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.manifest["git"] is None
    for name in ("HEAD", "refs/heads/main", "config"):
        copy = unpacked.root / "git" / "directory" / name
        assert copy.read_bytes() == (repo / ".git" / name).read_bytes()
    assert set(unpacked.files) == {"main/a.txt"}


def test_nested_repository_is_a_problem(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    make_repo(repo / "vendor" / "lib", {"b.txt": "b"})

    run = backups.run(repo)

    assert run.code == 1
    assert "vendor/lib: nested repository" in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert ("nested-repository", "main", "vendor/lib") in unpacked.problems
    assert "main/vendor/lib: nested repository" in unpacked.not_included
    assert set(unpacked.files) == {"main/vendor/lib/b.txt"}


def test_filtered_file_is_saved_beside_the_history(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    git(repo, "config", "filter.short.clean", "head -c 3")
    write(repo / ".gitattributes", "*.dat filter=short\n*.txt filter=unknown\n")
    write(repo / "large.dat", "real content")
    git(repo, "add", "-A")
    commit(repo, "filtered")

    run = backups.run(repo)

    assert run.code == 0
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.problems == []
    assert set(unpacked.files) == {"main/large.dat"}
    assert (unpacked.root / "main" / "large.dat").read_text() == "real content"


def test_unusable_git_state_of_one_worktree_is_a_problem(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    linked = home / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    (linked / ".git").unlink()

    run = backups.run(repo)

    assert run.code == 1
    unpacked = run.unpack(tmp_path / "unpacked")
    assert ("git-failed", "worktrees/linked", None) in unpacked.problems
    assert "worktrees/linked/a.txt" in unpacked.files
    subprocess.run(["git", "-C", unpacked.follow_instructions(), "fsck"], check=True)
