"""Save and restore repositories inside a Project."""

import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from nested_helpers import add_submodule, clone, commit, make_library, with_work
from project_helpers import git, make_repo, tree_state, write
from recording_remote import Remote

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

REFS = ("for-each-ref", "--format=%(refname) %(objectname) %(symref)", "refs/heads")


@pytest.fixture
def library(tmp_path: Path) -> Path:
    return make_library(tmp_path / "library")


@pytest.fixture
def repo(home: Path) -> Path:
    ignore = "/ignored/\nnode_modules/\n"
    return make_repo(home / "repo", {"a.txt": "a", ".gitignore": ignore})


def files_in(checkout: Path) -> dict[str, str]:
    return {
        str(path.relative_to(checkout)): path.read_text()
        for path in sorted(checkout.rglob("*"))
        if path.is_file() and ".git" not in path.parts
    }


@pytest.mark.parametrize("place", ["vendor/lib", "ignored/lib", "node_modules/x"])
def test_clone_without_and_with_its_remote(
    place: str, repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = with_work(clone(library, repo / place))
    before = tree_state(repo)

    run = backups.run(repo)
    away = library.rename(tmp_path / "away")
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert run.code == 0, run.out
    assert tree_state(repo) == before
    restored = tmp_path / "new" / "repo" / place
    # The files that didn't change since the remote had them aren't there.
    assert outcome.code == 1
    assert files_in(restored) == {
        "code.py": "edited",
        "docs/1.txt": "changed page",
        "local.txt": "mine",
        "new.txt": "new",
        "secret.env": "TOKEN=1",
        "staged.txt": "staged",
    }
    assert git(restored, *REFS) == git(nested, *REFS)
    assert git(restored, "stash", "list") == git(nested, "stash", "list")
    log = ("log", "-2", "--format=%H %an %ad %s")
    assert git(restored, *log) == git(nested, *log)
    staged = ("diff", "--cached")
    assert git(restored, *staged) == git(nested, *staged)
    assert git(restored, "remote", "-v") == git(nested, "remote", "-v")

    # git gets single objects by itself, once the remote is there.
    away.rename(library)
    assert git(restored, "log", "-2", "-p") == git(nested, "log", "-2", "-p")
    script = tmp_path / "new" / "repo-get-from-remotes.sh"
    assert str(script) in outcome.out
    assert "shows these files as deleted and can't commit" in outcome.out
    write(restored / "code.py", "edited after the restore")
    subprocess.run(["sh", "-eu", str(script)], check=True)

    assert files_in(restored) == files_in(nested) | {
        "code.py": "edited after the restore"
    }
    write(restored / "code.py", "edited")
    assert git(restored, "status", "--short") == git(nested, "status", "--short")
    assert git(restored, "log", "--stat") == git(nested, "log", "--stat")
    git(restored, "fsck", "--full")


def test_history_from_clones_on_this_machine(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    first = with_work(clone(library, repo / "first"))
    second = with_work(clone(library, repo / "second"))
    git(second, "worktree", "add", "-q", str(repo / "second-linked"), "HEAD~1")
    archive = backups.run(repo).archive
    clones = tmp_path / "clones"
    clone(library, clones / "library")
    make_repo(clones / "unrelated", {"b.txt": "b"})
    before = tree_state(clones)
    options = ("--key", str(backups.key_file), "--history-from", str(clones))

    verified = backups.verify(archive, *options)
    outcome = backups.restore(archive, tmp_path / "new", *options)

    assert (verified.code, outcome.code) == (0, 0), outcome.out
    assert tree_state(clones) == before
    shutil.rmtree(clones)
    restored = tmp_path / "new" / "repo"
    assert files_in(restored) == files_in(repo)
    for nested, name in ((first, "first"), (second, "second")):
        assert git(restored / name, "status", "--short") == git(
            nested, "status", "--short"
        )
        assert git(restored / name, "log", "--stat") == git(nested, "log", "--stat")
        git(restored / name, "fsck", "--full")
        assert not (restored / name / ".git" / "shallow").exists()
    listed = git(restored / "second", "worktree", "list")
    assert str(restored / "second-linked") in listed


def test_repository_without_a_remote(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = with_work(make_repo(repo / "own", {"code.py": "a", "docs/1.txt": "b"}))
    inner = make_repo(nested / "node_modules" / "inner", {"c.txt": "c"})
    empty = repo / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    write(empty / "new.txt", "new")

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 0, outcome.out
    restored = tmp_path / "new" / "repo"
    assert files_in(restored) == files_in(repo)
    for place in ("own", "own/node_modules/inner", "empty"):
        same = ("status", "--short", "--branch")
        assert git(restored / place, *same) == git(repo / place, *same)
        assert git(restored / place, *REFS) == git(repo / place, *REFS)
    assert git(restored / "own", "log", "-p") == git(nested, "log", "-p")
    assert git(inner, "rev-parse", "HEAD") == git(
        restored / "own/node_modules/inner", "rev-parse", "HEAD"
    )


def test_submodules(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    for name in ("clean", "changed", "detached", "gone", "libs/deep", "old"):
        add_submodule(repo, library, name)
    old = repo / "old"
    (old / ".git").unlink()
    os.rename(repo / ".git" / "modules" / "old", old / ".git")
    config = str(old / ".git" / "config")
    git(repo, "config", "--file", config, "--unset", "core.worktree")
    git(repo, "commit", "-q", "-m", "add submodules")
    with_work(repo / "changed")
    git(repo / "detached", "checkout", "-q", "--detach")
    of_detached = commit(repo / "detached", "local.txt", "mine")
    of_gone = commit(repo / "gone", "local.txt", "mine")
    git(repo, "rm", "-q", "-f", "gone")
    before = tree_state(repo)
    run = backups.run(repo)
    options = ("--key", str(backups.key_file), "--history-from", str(library))

    outcome = backups.restore(run.archive, tmp_path / "new", *options)

    assert (run.code, outcome.code) == (0, 0), run.out + outcome.out
    assert tree_state(repo) == before
    restored = tmp_path / "new" / "repo"
    assert files_in(restored) == files_in(repo)
    status = ("submodule", "status")
    assert git(restored, *status) == git(repo, *status)
    assert git(restored, "status", "--short") == git(repo, "status", "--short")
    assert git(restored / "detached", "rev-parse", "HEAD").strip() == of_detached
    beside = tmp_path / "new" / "gone.git"
    assert str(beside) in outcome.out
    assert git(beside, "rev-parse", "main").strip() == of_gone
    assert "Not in effect" not in outcome.out


def test_submodule_of_a_linked_worktree(
    home: Path, repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    add_submodule(repo, library, "sub")
    git(repo, "commit", "-q", "-m", "add submodule")
    linked = home / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    allowed = ("-c", "protocol.file.allow=always")
    git(linked, *allowed, "submodule", "--quiet", "update", "--init")
    with_work(linked / "sub")

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 1
    restored = tmp_path / "new" / "linked" / "sub"
    assert (restored / "new.txt").read_text() == "new"
    log = ("log", "-2", "--format=%H")
    assert git(restored, *log) == git(linked / "sub", *log)
    clean = tmp_path / "new" / "repo" / "sub"
    assert files_in(clean) == {}
    head = git(clean, "rev-parse", "HEAD")
    assert head == git(library, "rev-parse", "HEAD")


def test_linked_worktree_outside_of_the_project(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = clone(library, repo / "lib")
    outside = tmp_path / "outside"
    git(nested, "worktree", "add", "-q", str(outside))
    write(outside / "new.txt", "new")
    mine = commit(outside, "local.txt", "mine")
    run = backups.run(repo)

    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 1)
    assert str(outside) in run.out
    restored = tmp_path / "new" / "repo" / "lib"
    assert git(restored, "rev-parse", "outside").strip() == mine


def test_bare_repository(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    bare = repo / "store" / "lib.git"
    bare.parent.mkdir()
    git(repo, "clone", "-q", "--bare", str(library), str(bare))
    git(bare, "remote", "remove", "origin")
    linked = bare / "linked"
    git(bare, "worktree", "add", "-q", str(linked), "-b", "topic")
    write(linked / "new.txt", "new")

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 0, outcome.out
    restored = tmp_path / "new" / "repo" / "store" / "lib.git"
    assert git(restored, *REFS) == git(bare, *REFS)
    assert files_in(restored / "linked") == files_in(linked)
    assert git(restored / "linked", "status", "--short") == "?? new.txt\n"


@pytest.mark.parametrize(
    "options",
    [("--depth=2",), ("--filter=blob:none",), ("--depth=2", "--filter=tree:0")],
)
def test_shallow_or_partial_clone(
    options: tuple[str, ...],
    repo: Path,
    library: Path,
    tmp_path: Path,
    backups: Backups,
) -> None:
    git(library, "config", "uploadpack.allowFilter", "true")
    nested = repo / "lib"
    git(repo, "clone", "-q", *options, library.as_uri(), str(nested))
    with_work(nested)
    run = backups.run(repo)
    history = ("--key", str(backups.key_file), "--history-from", str(library))

    alone = backups.restore(run.archive, tmp_path / "alone")
    outcome = backups.restore(run.archive, tmp_path / "new", *history)

    assert (run.code, alone.code, outcome.code) == (0, 1, 0), outcome.out
    assert files_in(tmp_path / "alone" / "repo" / "lib")["local.txt"] == "mine"
    restored = tmp_path / "new" / "repo" / "lib"
    assert files_in(restored) == files_in(nested)
    assert git(restored, "stash", "list") == git(nested, "stash", "list")


@pytest.mark.parametrize("options", [("--depth=2",), ()], ids=["shallow", "whole"])
def test_bare_clone_without_the_trees_of_pushed_commits(
    options: tuple[str, ...],
    repo: Path,
    tmp_path: Path,
    backups: Backups,
    preview,
) -> None:
    remote = Remote(tmp_path)
    nested = remote.clone(repo / "lib.git", "--bare", "--filter=tree:0", *options)
    git(nested, "update-ref", "refs/remotes/origin/main", "main")
    tree = git(nested, "hash-object", "-t", "tree", "-w", "/dev/null").strip()
    mine = git(nested, "commit-tree", tree, "-p", "main", "-m", "mine").strip()
    git(nested, "branch", "mine", mine)
    remote.trace.unlink(missing_ok=True)
    before = tree_state(repo)

    counted = preview(repo)
    run = backups.run(repo)
    verified = backups.verify(run.archive)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (counted.code, run.code, verified.code) == (0, 0, 0), run.out
    assert outcome.code == 1  # The rest is only on the remote.
    assert "git failed" not in counted.out + run.out + verified.out + outcome.out
    assert tree_state(repo) == before
    restored = tmp_path / "new" / "repo" / "lib.git"
    assert git(restored, *REFS) == git(nested, *REFS)
    assert git(restored, "log", "-1", "--format=%H %s", "mine") == f"{mine} mine\n"
    assert not remote.was_contacted

    script = tmp_path / "new" / "repo-get-from-remotes.sh"
    subprocess.run(["sh", "-eu", str(script)], check=True)
    git(restored, "fsck", "--full")
    log = ("log", "--stat", "--format=%H", "main")
    assert git(restored, *log) == git(remote.path, *log)


def test_damaged_nested_repository(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = make_repo(repo / "own", {"code.py": "a"})
    write(nested / "new.txt", "new")
    healthy = make_repo(repo / "healthy", {"b.txt": "b"})
    (nested / ".git" / "refs" / "heads" / "main").write_text("0" * 7)

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (1, 1)
    assert "own: all files are split by size" in run.out
    restored = tmp_path / "new" / "repo"
    assert files_in(restored) == files_in(repo)
    log = ("log", "--format=%H")
    assert git(restored / "healthy", *log) == git(healthy, *log)


@pytest.mark.parametrize("has_remote", [False, True])
@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_nested_repository_that_has_lost_an_object(
    damage: str,
    has_remote: bool,
    repo: Path,
    library: Path,
    tmp_path: Path,
    backups: Backups,
    preview,
) -> None:
    """git can still say what is unsaved, and fails only when it reads the history."""
    if has_remote:
        nested = clone(library, repo / "own")
    else:
        nested = make_repo(repo / "own", {"code.py": "code"})
    commit(nested, "lost.txt", "only on disk")
    commit(nested, "whole.txt", "whole")
    blob = git(nested, "rev-parse", "HEAD:lost.txt").strip()
    place = nested / ".git" / "objects" / blob[:2] / blob[2:]
    place.unlink()
    if damage == "changed":
        write(place, "garbage")
    before = tree_state(repo)

    seen = preview(repo)
    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    # A preview finds a missing object, but not one that is damaged.
    assert seen.code == (1 if damage == "missing" else 0)
    assert (run.code, outcome.code) == (1, 1)
    assert run.out.count("own: all files are split by size") == 1
    assert files_in(tmp_path / "new" / "repo") == files_in(repo)
    assert tree_state(repo) == before


def test_submodule_that_has_lost_its_git_file_and_an_object(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = add_submodule(repo, library, "lib")
    commit(nested, "lost.txt", "only on disk")
    blob = git(nested, "rev-parse", "HEAD:lost.txt").strip()
    (repo / ".git" / "modules" / "lib" / "objects" / blob[:2] / blob[2:]).unlink()
    (nested / ".git").unlink()

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (1, 1)
    restored = tmp_path / "new" / "repo" / "lib" / "lost.txt"
    assert restored.read_text() == "only on disk"


@pytest.mark.parametrize("holds", ["nothing", "empty directories"])
def test_nested_git_directory_without_files(
    holds: str, repo: Path, tmp_path: Path, backups: Backups
) -> None:
    write(repo / "own" / "new.txt", "new")
    (repo / "own" / ".git").mkdir()
    if holds == "empty directories":
        (repo / "own" / ".git" / "objects" / "pack").mkdir(parents=True)

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")
    compared = backups.outcome(
        "compare", str(run.archive), str(repo), "--key", str(backups.key_file)
    )

    assert (run.code, outcome.code, compared.code) == (1, 1, 1), outcome.err
    assert (tmp_path / "new" / "repo" / "own" / "new.txt").read_text() == "new"


def test_nested_repository_in_a_damaged_one(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = make_repo(repo / "own", {"code.py": "a"})
    write(nested / "new.txt", "new")
    (repo / ".git" / "refs" / "heads" / "main").write_text("0" * 7)

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 1
    restored = tmp_path / "new" / "repo"
    assert files_in(restored) == files_in(repo)
    assert git(restored / "own", "status", "--short") == "?? new.txt\n"


def test_restore_by_hand(
    home: Path, repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    lib = with_work(clone(library, repo / "vendor" / "a lib"))
    (lib / "docs" / "2.txt").unlink()
    git(lib, "worktree", "add", "-q", str(repo / "lib-linked"))
    write(repo / "lib-linked" / "new.txt", "new")
    own = with_work(make_repo(repo / "own", {"code.py": "a", "docs/1.txt": "b"}))
    git(repo, "clone", "-q", "--bare", str(own), "bare.git")
    git(repo / "bare.git", "remote", "remove", "origin")
    linked = home / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    of_linked = with_work(clone(library, linked / "lib"))
    damaged = make_repo(repo / "damaged", {"code.py": "a"})
    write(damaged / "new.txt", "new")
    (damaged / ".git" / "refs" / "heads" / "main").write_text("0" * 7)

    run = backups.run(repo)
    away = library.rename(tmp_path / "away")
    unpacked = run.unpack(tmp_path / "unpacked")
    restored = unpacked.follow_instructions()

    assert files_in(restored / "own") == files_in(own)
    same = ("status", "--short")
    assert git(restored / "own", *same) == git(own, *same)
    assert git(restored / "own", "stash", "list") == git(own, "stash", "list")
    assert files_in(restored / "damaged") == files_in(damaged)
    away.rename(library)
    needing_remotes = [
        line for line in unpacked.restore.splitlines() if line.startswith("    git -C")
    ]
    assert len(needing_remotes) == 9
    text = unpacked.restore
    for block in text.split("\n\n"):
        if block.startswith("    git -C"):
            subprocess.run(["sh", "-c", block], cwd=unpacked.root, check=False)
    of_worktree = unpacked.root / "restored-worktrees" / "linked" / "lib"
    for copy, original in (
        (restored / "vendor" / "a lib", lib), (of_worktree, of_linked)
    ):  # fmt: skip
        assert files_in(copy) == files_in(original)
        assert git(copy, *same) == git(original, *same)
        assert git(copy, "log", "--stat") == git(original, "log", "--stat")
    bare = next((unpacked.root / "restored-repositories").iterdir())
    assert git(bare, *REFS) == git(repo / "bare.git", *REFS)


def test_what_is_not_included(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = clone(library, repo / "lib")
    url = "https://user:hunter2@example.com/lib.git"
    git(nested, "remote", "set-url", "origin", url)
    commit(clone(library, repo / "private"), "local.txt", "mine")
    add_submodule(repo, library, "unused")
    git(repo, "commit", "-q", "-m", "add submodule")
    git(repo, "submodule", "--quiet", "deinit", "unused")
    write(repo / ".private-sync-rules", "never private/\n")

    run = backups.run(repo)
    unpacked = run.unpack(tmp_path / "unpacked")

    assert "A restore also needs its remote" in run.out
    assert "1 nested repository left out by a Rule" in run.out
    text = unpacked.not_included.partition("## Nested repositories")[2]
    text = text.partition("\n## ")[0]
    assert "- main/lib. Its remotes: origin (https://example.com/lib.git)" in text
    assert "A Rule leaves these out" in text and "\n- main/private\n" in text
    assert "weren't checked out" in text and "\n- main/unused" in text
    for file in unpacked.root.rglob("*"):
        assert not file.is_file() or b"hunter2" not in file.read_bytes()
    assert not any(path.startswith("main/private/") for path in unpacked.files)


def test_cut_off_without_the_history(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = with_work(clone(library, repo / "lib"))
    run = backups.run(repo, "--through", "unsaved")

    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 0)
    head = git(nested, "rev-parse", "HEAD").strip()
    assert head in outcome.out
    restored = tmp_path / "new" / "repo" / "lib"
    assert set(files_in(restored)) == {"code.py", "new.txt", "staged.txt"}
    unpacked = run.unpack(tmp_path / "unpacked")
    assert f"- main/lib/: branch main, at commit {head}" in unpacked.restore
    assert "- main/lib\n" in unpacked.not_included


def test_no_command_uses_the_network_or_changes_the_source(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    remote = Remote(tmp_path)
    for number, options in enumerate(
        [(), ("--depth=2",), ("--filter=blob:none",), ("--filter=tree:0",)]
    ):
        nested = remote.clone(repo / f"lib{number}", *options)
        commit(nested, "local.txt", "mine")
        write(nested / "changing.txt", "edited")
    remote.trace.unlink(missing_ok=True)
    before = tree_state(repo)

    archive = backups.run(repo).archive
    key = ("--key", str(backups.key_file))
    for command in (
        ("preview", str(repo)),
        ("preview", str(repo), "--json"),
        ("explain", str(repo / "lib0" / "changing.txt")),
        ("verify", str(archive), *key),
        ("compare", str(archive), str(repo), *key),
    ):
        backups.outcome(*command)
    outcome = backups.restore(archive, tmp_path / "new")

    assert not remote.was_contacted
    assert tree_state(repo) == before
    assert outcome.code == 1
    for number in range(4):
        restored = tmp_path / "new" / "repo" / f"lib{number}"
        assert (restored / "changing.txt").read_text() == "edited"
        assert (restored / "local.txt").read_text() == "mine"


def test_verify_says_which_need_a_remote(
    repo: Path, library: Path, backups: Backups
) -> None:
    clone(library, repo / "lib")
    make_repo(repo / "own", {"a.txt": "a"})
    archive = backups.run(repo).archive

    outcome = backups.verify(archive)

    assert outcome.code == 0
    listed = outcome.section("Nested repositories that a restore can't complete")
    assert listed == [f"{repo / 'lib'}: origin ({library})"]


def test_damaged_objects_of_a_nested_repository_fail_the_check(
    repo: Path, tmp_path: Path, backups: Backups, library: Path
) -> None:
    commit(clone(library, repo / "lib"), "local.txt", "mine")
    backups.without_encryption()
    forgery = Forgery(backups.run(repo).archive)
    names = [entry.name for entry, _ in forgery.entries]
    assert any(name.startswith("nested/1/git/objects/pack/") for name in names)
    forgery.entries = [
        (entry, data[:-30] + b"\0" * 30 if entry.name.endswith(".pack") else data)
        for entry, data in forgery.entries
    ]
    archive = forgery.write(tmp_path / "forged.tar.gz")

    assert backups.verify(archive).code == 2
    assert backups.restore(archive, tmp_path / "new").code == 2


def test_database_that_is_left_out(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = clone(library, repo / "lib")
    write(nested / ".git" / "info" / "exclude", "*.sqlite\n")
    connection = sqlite3.connect(nested / "data.sqlite")
    connection.execute("CREATE TABLE t (x)")
    connection.commit()
    connection.close()

    unpacked = backups.run(repo, "--through", "history").unpack(tmp_path / "unpacked")

    assert "main/lib/data.sqlite" in unpacked.not_included


def test_merge_in_progress(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = clone(library, repo / "lib")
    git(nested, "switch", "-q", "-c", "topic")
    commit(nested, "code.py", "topic")
    git(nested, "switch", "-q", "main")
    commit(nested, "code.py", "other")
    subprocess.run(["git", "-C", str(nested), "merge", "-q", "topic"], check=False)
    assert (nested / ".git" / "MERGE_HEAD").exists()

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    restored = tmp_path / "new" / "repo" / "lib"
    assert str(restored) in outcome.out.partition("In progress")[2]
    same = ("diff", "--name-only", "--diff-filter=U")
    assert git(restored, *same) == "code.py\n"
    assert (restored / ".git" / "MERGE_HEAD").exists()


def test_size_limit_counts_nested_repositories(repo: Path, backups: Backups) -> None:
    nested = make_repo(repo / "own", {"a.txt": "a"})
    (nested / "big.bin").write_bytes(os.urandom(300_000))
    git(nested, "add", "big.bin")
    git(nested, "commit", "-q", "-m", "big")
    git(nested, "rm", "-q", "big.bin")
    git(nested, "commit", "-q", "-m", "gone")

    error = backups.fail(repo, "--max-size", "200KB")

    assert "--max-size, which is 200.0 KB" in error
