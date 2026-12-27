"""What Git LFS and git-crypt keep for repositories inside a Project."""

import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups
from json_helpers import run_json
from lfs_helpers import Store, checksum, turn_filter_on
from nested_helpers import add_submodule, clone, commit, make_library
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

SECRET = b"\0GITCRYPTKEY\0secret"


@pytest.fixture
def library(tmp_path: Path) -> Path:
    library = make_library(tmp_path / "library")
    write(library / ".gitattributes", "*.bin filter=lfs -text\n")
    git(library, "add", ".gitattributes")
    git(library, "commit", "-q", "-m", "use Git LFS")
    return library


@pytest.fixture
def repo(home: Path) -> Path:
    return make_repo(home / "repo", {"a.txt": "a"})


def key_of(git_directory: Path) -> Path:
    return git_directory / "git-crypt" / "keys" / "default"


def without_encryption(backups: Backups) -> None:
    backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")


@pytest.mark.parametrize("is_submodule", [False, True])
def test_objects_of_unpushed_commits(
    is_submodule: bool, repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    make = add_submodule if is_submodule else lambda *args: clone(library, repo / "lib")
    nested = make(repo, library, "lib")
    directory = git(nested, "rev-parse", "--absolute-git-dir").strip()
    git(nested, "config", "filter.unused.clean", "false")
    store = Store(nested, Path(directory) / "lfs")
    git(nested, "switch", "-q", "-c", "other")
    store.commit("elsewhere.bin", b"\0elsewhere")
    git(nested, "switch", "-q", "main")
    store.commit("here.bin", b"\0here")
    store.check_out("here.bin", b"\0here")
    turn_filter_on(nested)
    before = tree_state(repo)

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 1), run.out + outcome.err
    assert tree_state(repo) == before
    assert backups.verify(run.archive).code == 0
    wanted = {checksum(b"\0elsewhere"), checksum(b"\0here")}
    restored = tmp_path / "new" / "repo" / "lib"
    assert Store(restored).names() == wanted
    assert (restored / "here.bin").read_bytes() == b"\0here"
    unpacked = run.unpack(tmp_path / "unpacked")
    # The one that is a file of the Checkout is there only once.
    objects = [
        file["path"].rpartition("/")[2]
        for file in unpacked.manifest["nested_repositories"][0]["git"]["files"]
        if "/lfs/objects/" in file["path"]
    ]
    assert objects == [checksum(b"\0elsewhere")]
    assert Store(unpacked.follow_instructions() / "lib").names() == wanted


def test_git_reads_attributes_that_are_on_the_remote(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = clone(library, repo / "lib")
    commit(nested, "new.bin", "new")

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    restored = tmp_path / "new" / "repo" / "lib"
    assert (outcome.code, (restored / ".gitattributes").exists()) == (1, True)
    status = git(restored, "status", "--porcelain").splitlines()
    assert status and all(line.startswith(" D ") for line in status)
    assert "filter: lfs" in git(restored, "check-attr", "filter", "new.bin")


def test_objects_count_in_the_preview(
    repo: Path, library: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    nested = clone(library, repo / "lib")
    git(nested, "config", "filter.unused.clean", "false")
    git(nested, "switch", "-q", "-c", "other")
    Store(nested).commit("big.bin", b"\0" * 5000)
    git(nested, "switch", "-q", "main")
    turn_filter_on(nested)

    run = run_json(capsys, "preview", "--json", repo)

    assert run.code == 0
    assert run.preview["git_lfs"] == {"objects": 1, "size": 5000}


def test_object_that_is_gone_is_a_problem(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    nested = clone(library, repo / "lib")
    git(nested, "config", "filter.unused.clean", "false")
    store = Store(nested)
    store.commit("big.bin", b"\0gone")
    store.place(b"\0gone").unlink()
    turn_filter_on(nested)

    run = backups.run(repo)

    assert run.code == 1
    unpacked = run.unpack(tmp_path / "unpacked")
    assert ("lfs-object-not-saved", None, "lib") in [
        (code, None, path) for code, _, path in unpacked.problems
    ]


def test_key_of_git_crypt(
    repo: Path, library: Path, tmp_path: Path, backups: Backups
) -> None:
    write(key_of(clone(library, repo / "lib") / ".git"), SECRET)

    run = backups.run(repo)
    backups.restore(run.archive, tmp_path / "new")
    assert run.code == 0
    restored = key_of(tmp_path / "new" / "repo" / "lib" / ".git")
    assert restored.read_bytes() == SECRET
    assert restored.stat().st_mode & 0o777 == 0o600
    by_hand = run.unpack(tmp_path / "unpacked").follow_instructions()
    assert key_of(by_hand / "lib" / ".git").read_bytes() == SECRET

    without_encryption(backups)
    run = backups.run(repo)
    unpacked = run.unpack(tmp_path / "plain")
    assert run.code == 0
    assert "lib: the key of git-crypt isn't saved" in run.out
    files = [path for path in unpacked.root.rglob("*") if path.is_file()]
    assert not any(SECRET in path.read_bytes() for path in files)


def test_key_that_only_a_linked_worktree_has(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "worktree", "add", "-q", str(home / "linked"))
    write(key_of(repo / ".git" / "worktrees" / "linked"), SECRET)

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 0)
    assert backups.verify(run.archive).code == 0
    place = Path("worktrees/linked/git-crypt/keys/default")
    restored = tmp_path / "new" / "repo" / ".git" / place
    assert restored.read_bytes() == SECRET
    assert restored.stat().st_mode & 0o777 == 0o600
    by_hand = run.unpack(tmp_path / "unpacked").follow_instructions()
    names = {it.read_bytes() for it in (by_hand / ".git").rglob("keys/default")}
    assert names == {SECRET}

    left_out = backups.run(repo, "--no-worktrees")
    assert left_out.code == 0
    assert "the key of git-crypt that only the worktree linked has" in left_out.out

    without_encryption(backups)
    assert "the key of git-crypt isn't saved" in backups.run(repo).out


def test_key_of_a_linked_worktree_of_a_damaged_repository(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "worktree", "add", "-q", str(home / "linked"))
    write(key_of(repo / ".git" / "worktrees" / "linked"), SECRET)
    (repo / ".git" / "refs" / "heads" / "main").write_text("0" * 7)

    backups.restore(backups.run(repo).archive, tmp_path / "new")

    place = tmp_path / "new" / "repo" / ".git" / "worktrees" / "linked"
    assert key_of(place).read_bytes() == SECRET
