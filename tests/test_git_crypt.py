"""The key of git-crypt, which is a made-up file here. Nothing runs git-crypt."""

import os
import shutil
import stat
from pathlib import Path

import pytest
from backup_helpers import Backups, Run
from project_helpers import make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

SECRET = b"\0GITCRYPTKEY https://me:hunter2@example.com/"
KEYS = {"git-crypt/keys/default", "git-crypt/keys/other_team-1"}
NOT_SAVED = ("git-crypt-key-not-saved", None, None)


@pytest.fixture
def repo(home: Path) -> Path:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    for name in KEYS:
        write(repo / ".git" / name, SECRET + name.encode())
    return repo


def without_encryption(backups: Backups) -> None:
    backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")


def damage(repo: Path) -> None:
    (repo / ".git" / "HEAD").unlink()


def check_keys(git_directory: Path) -> None:
    for name in KEYS:
        key = git_directory / name
        assert key.read_bytes() == SECRET + name.encode()
        assert stat.S_IMODE(key.stat().st_mode) == 0o600


def check_absence(run: Run, unpacked: Path) -> None:
    for path in unpacked.rglob("*"):
        if path.is_file():
            assert b"GITCRYPTKEY" not in path.read_bytes(), path
    assert "GITCRYPTKEY" not in run.out + run.err


def test_keys_are_saved_in_an_encrypted_archive(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    (repo / ".git/git-crypt/keys/default").chmod(0o644)
    before = tree_state(repo)

    run = backups.run(repo)

    assert (run.code, run.err, tree_state(repo)) == (0, "", before)
    assert "hunter2" not in run.out
    assert backups.verify(run.archive).code == 0
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert (outcome.code, "hunter2" in outcome.out) == (0, False)
    check_keys(tmp_path / "new" / "repo" / ".git")
    unpacked = run.unpack(tmp_path / "unpacked")
    assert (unpacked.notes, unpacked.problems) == ([], [])
    check_keys(unpacked.follow_instructions() / ".git")


def test_keys_are_left_out_of_an_archive_without_encryption(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    without_encryption(backups)

    run = backups.run(repo)

    assert run.code == 0
    unpacked = run.unpack(tmp_path / "unpacked")
    check_absence(run, unpacked.root)
    assert unpacked.notes == [NOT_SAVED]
    for text in (run.out, unpacked.not_included):
        assert "git-crypt" in text and "isn't encrypted" in text
    assert backups.verify(run.archive).code == 0


def test_damaged_repository_in_an_encrypted_archive(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    write(repo / ".git" / "modules" / "lib" / "git-crypt/keys/default", SECRET)
    damage(repo)

    run = backups.run(repo)

    assert run.code == 1
    unpacked = run.unpack(tmp_path / "unpacked")
    copy = unpacked.root / "git" / "directory"
    assert (copy / "modules/lib/git-crypt/keys/default").read_bytes() == SECRET
    assert "git-crypt" not in unpacked.not_included
    assert backups.restore(run.archive, tmp_path / "new").code == 1
    check_keys(tmp_path / "new" / "repo" / ".git")


def test_damaged_repository_in_an_archive_without_encryption(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    for place in ("modules/lib", "worktrees/linked"):
        write(repo / ".git" / place / "git-crypt/keys/default", SECRET)
    damage(repo)
    without_encryption(backups)

    run = backups.run(repo)

    assert run.code == 1
    unpacked = run.unpack(tmp_path / "unpacked")
    check_absence(run, unpacked.root)
    assert unpacked.notes == [NOT_SAVED]
    for name in ("git-crypt", "modules/lib/git-crypt", "worktrees/linked/git-crypt"):
        assert name in unpacked.not_included


def test_key_that_cannot_be_saved_is_a_problem(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    keys = repo / ".git" / "git-crypt" / "keys"
    os.symlink("default", keys / "link")
    write(keys / "odd name", SECRET)

    run = backups.run(repo)

    assert run.code == 1
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.problems == [("git-state-not-saved", None, None)] * 2
    assert "git-crypt/keys/link" in run.out and "git-crypt/keys/odd name" in run.out
    assert backups.restore(run.archive, tmp_path / "new").code == 1
    check_keys(tmp_path / "new" / "repo" / ".git")


def test_cut_off_without_history(repo: Path, tmp_path: Path, backups: Backups) -> None:
    run = backups.run(repo, "--through", "unsaved")

    unpacked = run.unpack(tmp_path / "unpacked")
    check_absence(run, unpacked.root)
    assert "git-crypt" in unpacked.not_included
