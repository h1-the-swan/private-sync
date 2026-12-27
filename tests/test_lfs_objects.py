"""Projects with a store of Git LFS, which is written here without Git LFS."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from json_helpers import run_json
from lfs_helpers import Store, checksum, pointer, turn_filter_on
from project_helpers import (
    git,
    make_repo,
    parse_size,
    random_bytes,
    tree_state,
    write,
    write_sparse,
)
from test_git_filters import set_old_times

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

NOT_SAVED = ("lfs-object-not-saved", None, None)
KB = 1024
ON_REMOTE = ("lfs-objects-on-remote", None, None)


@pytest.fixture
def repo(home: Path) -> Path:
    repo = make_repo(home / "repo", {".gitattributes": "*.bin filter=lfs -text\n"})
    # Fails if anything runs it.
    git(repo, "config", "filter.lfs.clean", "touch filter-ran; false")
    git(repo, "config", "filter.lfs.process", "touch filter-ran; false")
    return repo


@pytest.fixture
def store(repo: Path) -> Store:
    # Adding a pointer would run the filter, so it is only there while nothing is added.
    git(repo, "config", "--rename-section", "filter.lfs", "filter.unused")
    return Store(repo)


@pytest.fixture
def remote(repo: Path, tmp_path: Path) -> Path:
    """A remote that has the first commit."""
    path = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(path)], check=True)
    git(repo, "remote", "add", "origin", str(path))
    git(repo, "push", "-q", "-u", "origin", "main")
    return path


def restored_store(directory: Path) -> Store:
    return Store(directory / "repo")


def check_round_trip(
    backups: Backups, repo: Path, tmp_path: Path, wanted: list[bytes], *options: str
):
    """Back up without problems, and compare the store of a restored repository."""
    turn_filter_on(repo)
    before = tree_state(repo)

    run = backups.run(repo, *options)

    assert (run.code, run.err) == (0, ""), run.out
    assert tree_state(repo) == before
    assert backups.verify(run.archive).code == 0
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 0, outcome.out + outcome.err
    names = {checksum(content) for content in wanted}
    assert restored_store(tmp_path / "new").names() == names
    by_hand = run.unpack(tmp_path / "unpacked")
    assert Store(by_hand.follow_instructions()).names() == names
    return run, by_hand


def test_object_of_a_branch_that_is_not_checked_out(
    repo: Path, store: Store, remote: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "switch", "-q", "-c", "other")
    store.commit("big.bin", b"\0unpushed")
    git(repo, "switch", "-q", "main")

    run, unpacked = check_round_trip(backups, repo, tmp_path, [b"\0unpushed"])

    name = checksum(b"\0unpushed")
    path = f"git/lfs/objects/{name[:2]}/{name[2:4]}/{name}"
    saved = {file["path"]: file for file in unpacked.manifest["git"]["files"]}
    assert (saved[path]["sha256"], saved[path]["size"]) == (name, 9)


def test_stashes_staged_content_and_detached_heads(
    repo: Path, store: Store, remote: Path, tmp_path: Path, backups: Backups
) -> None:
    for number in (1, 2):
        store.add("stashed.bin", b"\0stash %d" % number)
        git(repo, "stash", "push", "-q", "--staged")
    git(repo, "worktree", "add", "-q", "--detach", str(tmp_path / "linked"))
    linked = Store(tmp_path / "linked", repo / ".git" / "lfs")
    linked.commit("detached.bin", b"\0detached")
    linked.add("staged.bin", b"\0staged in a worktree")
    store.add("staged.bin", b"\0staged")

    wanted = [b"\0stash 1", b"\0stash 2", b"\0detached", b"\0staged"]
    wanted.append(b"\0staged in a worktree")
    check_round_trip(backups, repo, tmp_path, wanted)


def test_all_commits_without_a_remote(
    repo: Path, store: Store, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0old")
    store.commit("big.bin", b"\0new")

    check_round_trip(backups, repo, tmp_path, [b"\0old", b"\0new"])


@pytest.mark.parametrize("setting", ["moved/here", "absolute"])
def test_moved_store(
    setting: str, repo: Path, remote: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "config", "--rename-section", "filter.lfs", "filter.unused")
    if setting == "absolute":
        setting = str(tmp_path / "elsewhere")
    git(repo, "config", "lfs.storage", setting)
    store = Store(repo, repo / ".git" / setting)
    store.commit("big.bin", b"\0moved")

    check_round_trip(backups, repo, tmp_path, [b"\0moved"])


def test_store_of_a_repository_that_this_one_borrows_from(
    home: Path, repo: Path, store: Store, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0borrowed")
    clone = home / "other" / "repo"
    clone.parent.mkdir()
    git(home, "clone", "-q", "--shared", str(repo), str(clone))
    git(clone, "remote", "remove", "origin")
    git(clone, "config", "filter.unused.clean", "false")

    check_round_trip(backups, clone, tmp_path, [b"\0borrowed"])


def test_working_copy_is_not_saved_twice(
    repo: Path, store: Store, remote: Path, tmp_path: Path, backups: Backups
) -> None:
    store.commit("d/big one.bin", b"\0checked out")
    store.check_out("d/big one.bin", b"\0checked out")

    run, unpacked = check_round_trip(backups, repo, tmp_path, [b"\0checked out"])

    assert unpacked.files["main/d/big one.bin"]["layer"] == "small-private"
    assert not (unpacked.root / "git" / "lfs" / "objects").exists()

    history = backups.run(repo, "--through", "history").unpack(tmp_path / "history")
    assert Store(repo, history.root / "git" / "lfs").names() == {
        checksum(b"\0checked out")
    }


def test_objects_of_pushed_commits_are_left_out_with_a_note(
    repo: Path, store: Store, remote: Path, tmp_path: Path, backups: Backups
) -> None:
    for number in range(3):
        store.commit("big.bin", b"\0pushed %d" % number)
    store.check_out("big.bin", b"\0pushed 2")
    git(repo, "push", "-q")
    write(store.place(b"\0in no commit"), b"\0in no commit")
    store.commit("new.bin", b"\0new")

    run, unpacked = check_round_trip(backups, repo, tmp_path, [b"\0new"])

    assert unpacked.notes == [ON_REMOTE]
    for text in (run.out, unpacked.not_included):
        assert "2 Git LFS objects that only commits on a remote need" in text


def test_missing_object_is_a_problem(
    repo: Path, store: Store, remote: Path, tmp_path: Path, backups: Backups, preview
) -> None:
    store.commit("d/lost.bin", b"\0lost")
    store.commit("kept.bin", b"\0kept")
    store.place(b"\0lost").unlink()
    turn_filter_on(repo)

    assert "d/lost.bin" in preview(repo).section("Problems")
    run = backups.run(repo)

    assert run.code == 1
    assert "1 Git LFS object that commits on no remote" in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.problems == [NOT_SAVED]
    assert "d/lost.bin" in unpacked.not_included
    assert backups.restore(run.archive, tmp_path / "new").code == 1
    assert restored_store(tmp_path / "new").names() == {checksum(b"\0kept")}


def test_object_that_only_a_file_still_has(
    repo: Path, store: Store, remote: Path, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0only here")
    store.check_out("big.bin", b"\0only here")
    store.place(b"\0only here").unlink()

    check_round_trip(backups, repo, tmp_path, [b"\0only here"])

    # With this Cut-off, the Archive doesn't have the file.
    run = backups.run(repo, "--through", "history")
    assert run.code == 1
    assert run.unpack(tmp_path / "history").problems == [NOT_SAVED]


def test_missing_object_that_a_pushed_commit_has_as_well(
    repo: Path, store: Store, remote: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0pushed")
    git(repo, "push", "-q")
    git(repo, "rm", "-q", "big.bin")
    git(repo, "commit", "-q", "-m", "remove")
    store.commit("again.bin", b"\0pushed")
    store.place(b"\0pushed").unlink()

    assert backups.run(repo).code == 0


def test_missing_object_in_a_bare_clone_is_a_note(
    home: Path, repo: Path, store: Store, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0not fetched")
    clone = home / "clone.git"
    git(home, "clone", "-q", "--bare", str(repo), str(clone))
    git(clone, "config", "filter.lfs.clean", "false")

    run = backups.run(clone)

    assert run.code == 0
    assert "The remote may have it" in run.out
    assert run.unpack(tmp_path / "unpacked").notes == [NOT_SAVED]


@pytest.mark.parametrize("damage", ["content", "size", "unreadable"])
def test_damaged_object_is_a_problem(
    damage: str, repo: Path, store: Store, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0good")
    place = store.place(b"\0good")
    if damage == "unreadable":
        if os.geteuid() == 0:
            pytest.skip("root can read everything")
        place.chmod(0)
    else:
        place.write_bytes(b"\0evil" if damage == "content" else b"")

    run = backups.run(repo)

    assert run.code == 1
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.problems == [NOT_SAVED]
    assert "big.bin" in unpacked.not_included
    assert not (unpacked.root / "git" / "lfs").exists()


def test_large_objects_of_a_shallow_clone(
    home: Path, repo: Path, store: Store, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0pushed")
    clone = home / "shallow" / "repo"
    clone.parent.mkdir()
    git(home, "clone", "-q", "--depth=1", f"file://{repo}", str(clone))
    git(clone, "config", "filter.unused.clean", "false")
    own = random_bytes(300_000)
    Store(clone).commit("own.bin", own)
    set_old_times(clone)

    check_round_trip(backups, clone, tmp_path, [own])


def test_partial_clone(
    home: Path, repo: Path, store: Store, tmp_path: Path, backups: Backups
) -> None:
    store.commit("d/big.bin", b"\0pushed")
    git(repo, "config", "uploadpack.allowFilter", "true")
    clone = home / "partial" / "repo"
    clone.parent.mkdir()
    options = ("--filter=blob:none", "--no-checkout")
    git(home, "clone", "-q", *options, f"file://{repo}", str(clone))
    git(clone, "sparse-checkout", "set", "other")
    git(clone, "checkout", "-q")
    git(clone, "config", "filter.unused.clean", "false")
    store = Store(clone)
    store.commit("own.bin", b"\0own")
    store.add("staged.bin", b"\0staged")
    set_old_times(clone)

    check_round_trip(backups, clone, tmp_path, [b"\0own", b"\0staged"])


def test_sparse_index(
    repo: Path, store: Store, remote: Path, tmp_path: Path, backups: Backups
) -> None:
    store.commit("outside/big.bin", b"\0outside")
    git(repo, "push", "-q")
    write(repo / "inside" / "a.txt", "a")
    git(repo, "add", "inside")
    git(repo, "commit", "-q", "-m", "inside")
    git(repo, "sparse-checkout", "set", "--cone", "--sparse-index", "inside")
    store.add("inside/staged.bin", b"\0staged")
    assert "outside/\n" in git(repo, "ls-files", "--sparse")

    check_round_trip(backups, repo, tmp_path, [b"\0staged"])


def test_nothing_is_looked_for_without_git_lfs(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "config", "--remove-section", "filter.lfs")
    write(repo / "example.bin", pointer(b"in a document"))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a pointer as an example")

    assert backups.run(repo).code == 0


def test_sizes_in_a_preview_and_a_backup(
    repo: Path, store: Store, remote: Path, backups: Backups, preview, capsys
) -> None:
    old, new = random_bytes(200 * KB, seed=1), b"\0" * 100 * KB
    store.commit("big.bin", old)
    store.commit("big.bin", new)
    store.check_out("big.bin", new)
    turn_filter_on(repo)

    result = preview(repo)

    assert result.layer("everything-else") == ("1", "100.0 KB")
    assert "history includes 2 Git LFS objects (300.0 KB)." in result.out
    rows = result.rows
    sizes = [parse_size(rows[name][2]) for name in ("history", "everything-else")]
    # The Cut-off history needs the object that is a file in a later Layer.
    assert sizes == pytest.approx([300 * KB, 300 * KB], abs=5 * KB)
    archives = [parse_size(rows[name][3]) for name in ("history", "everything-else")]
    assert archives == pytest.approx([200 * KB, 200 * KB], abs=5 * KB)

    found = run_json(capsys, "preview", repo, "--json").preview
    assert found["git_lfs"] == {"objects": 2, "size": 300 * KB}
    assert found["cut_offs"][0]["size"] == 0

    for name in ("history", "extras"):
        run = backups.run(repo, "--through", name)
        assert run.code == 0
        size = re.search(r"\((.*) before compression\)", run.out)[1]
        assert parse_size(size) == pytest.approx(300 * KB, abs=5 * KB)
        assert backups.run(repo, "--through", name, "--max-size", "310KB").code == 0
        error = backups.fail(repo, "--through", name, "--max-size", "295KB")
        assert "of which the history takes" in error


def test_very_large_history_counts_objects(
    repo: Path, store: Store, remote: Path, backups: Backups, preview
) -> None:
    write_sparse(repo / "huge", 501)
    content = (repo / "huge").read_bytes()
    store.commit("big.bin", content)
    (repo / "huge").unlink()
    turn_filter_on(repo)

    assert "history is very large (~501.0 MB)" in preview(repo).section("Warnings")


def test_damaged_repository(
    repo: Path, store: Store, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0good")
    store.commit("other.bin", b"\0other")
    store.place(b"\0other").write_bytes(b"\0damaged")
    (repo / ".git" / "HEAD").unlink()

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (1, 1)
    assert restored_store(tmp_path / "new").names() == {checksum(b"\0good")}
    left = tmp_path / "new" / "repo-not-in-effect"
    assert any(path.name == checksum(b"\0other") for path in left.rglob("*"))


def test_content_that_does_not_match_its_checksum(
    repo: Path, store: Store, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0good")
    backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")
    forgery = Forgery(backups.run(repo).archive)
    name = checksum(b"\0good")
    forgery.replace(f"git/lfs/objects/{name[:2]}/{name[2:4]}/{name}", b"\0evil")
    forged = forgery.write(tmp_path / "forged.tar.gz")

    assert backups.verify(forged).code == 2
    assert backups.restore(forged, tmp_path / "new").code == 2


def test_compare_with_a_project_that_has_objects(
    repo: Path, store: Store, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0object")
    turn_filter_on(repo)
    run = backups.run(repo)

    outcome = backups.outcome(
        "compare", str(run.archive), str(repo), "--key", str(backups.key_file)
    )

    assert outcome.code == 0, outcome.out


def test_only_unpushed_commits(
    repo: Path, store: Store, remote: Path, tmp_path: Path, backups: Backups
) -> None:
    store.commit("big.bin", b"\0pushed")
    git(repo, "push", "-q")
    store.commit("new.bin", b"\0new")
    turn_filter_on(repo)
    backups.save_only_unpushed(str(repo))

    run = backups.run(repo)
    options = ("--key", str(backups.key_file), "--history-from", str(remote))
    outcome = backups.restore(run.archive, tmp_path / "new", *options)

    assert (run.code, outcome.code) == (0, 0), outcome.out + outcome.err
    assert restored_store(tmp_path / "new").names() == {checksum(b"\0new")}
