"""Check Archives with `verify`, and see damaged ones fail there and in `restore`."""

import gzip
import json
import os
import resource
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from project_helpers import git, make_repo, stand_in_program, tree_state, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

MB = 1024 * 1024


@pytest.fixture
def repo(home: Path) -> Path:
    repo = make_repo(home / "api", {".gitignore": ".env\n", "a.txt": "a"})
    write(repo / "a.txt", "edited")
    write(repo / ".env", "TOKEN=1")
    (repo / "link").symlink_to("a.txt")
    git(repo, "worktree", "add", "-q", "--detach", str(home / "linked"))
    write(home / "linked" / "todo.txt", "later")
    return repo


@pytest.fixture
def unencrypted(repo: Path, backups: Backups) -> Path:
    backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")
    return backups.run(repo).archive


def fail(backups: Backups, archive: Path, tmp_path: Path) -> str:
    """See both commands refuse an Archive and leave nothing, and return the error."""
    verified = backups.verify(archive)
    assert verified.code == 2
    assert "not verified" in verified.err
    # One directory is there already, and `restore` creates the other.
    (tmp_path / "empty").mkdir(exist_ok=True)
    for directory in (tmp_path / "empty", tmp_path / "new"):
        restored = backups.restore(archive, directory)
        assert restored.code == 2
        assert "nothing was restored" in restored.err
    assert list((tmp_path / "empty").iterdir()) == []
    assert not (tmp_path / "new").exists()
    return verified.err


# Archives that are intact.


def test_intact_archive(repo: Path, home: Path, backups: Backups) -> None:
    archive = backups.run(repo).archive
    before = tree_state(home / "api"), archive.read_bytes()

    outcome = backups.verify(archive)

    assert outcome.code == 0
    assert outcome.out.startswith("Intact: ")
    assert f"Project: {repo}, saved 20" in outcome.out
    assert "Files: 4, " in outcome.out
    assert "It can't show who made it." in outcome.out
    assert (tree_state(home / "api"), archive.read_bytes()) == before


def test_intact_archives_without_some_parts(
    repo: Path, unencrypted: Path, home: Path, backups: Backups
) -> None:
    write(home / "notes" / "a.md", "text")
    make_repo(home / "new", {})
    archives = [
        unencrypted,
        backups.run(repo, "--through", "unsaved").archive,
        backups.run(repo, "--through", "history").archive,
        backups.run(repo, "--no-worktrees").archive,
        backups.run(home / "notes").archive,
        backups.run(home / "new").archive,
    ]
    for archive in archives:
        outcome = backups.verify(archive, "--key", "/no/such/file")
        assert outcome.code == 0
    assert "Left out: small-private" in backups.verify(archives[2]).out


def test_recorded_problems_are_mentioned(repo: Path, backups: Backups) -> None:
    git(repo, "worktree", "add", "-q", str(repo.parent / "gone"))
    shutil.rmtree(repo.parent / "gone")

    outcome = backups.verify(backups.run(repo).archive)

    assert outcome.code == 1
    assert outcome.out.startswith("Intact: ")
    [problem] = outcome.section("Problems from when it was saved")
    assert problem.startswith("missing worktree gone")


def test_history_with_objects_that_break_a_rule_is_intact(
    repo: Path, backups: Backups
) -> None:
    # Some old programs wrote commits like this one, without a space before the date.
    tree = git(repo, "rev-parse", "HEAD^{tree}").strip()
    text = f"tree {tree}\nauthor A <a@b>1 +0000\ncommitter A <a@b> 1 +0000\n\nold\n"
    command = ["hash-object", "-t", "commit", "-w", "--stdin", "--literally"]
    made = subprocess.run(
        ["git", "-C", repo, *command], input=text.encode(), capture_output=True
    )
    git(repo, "update-ref", "refs/heads/old", made.stdout.decode().strip())

    outcome = backups.verify(backups.run(repo).archive)

    assert (outcome.code, outcome.err) == (0, "")
    assert "missingSpaceBeforeDate" in outcome.section("Objects that are whole")[0]


# Keys and files that don't fit.


def test_key_that_does_not_fit(repo: Path, tmp_path: Path, backups: Backups) -> None:
    archive = backups.run(repo).archive
    other = tmp_path / "other.txt"
    subprocess.run(["age-keygen", "-pq", "-o", other], check=True, capture_output=True)
    public = write(tmp_path / "public.txt", backups.public_key)
    no_key = write(tmp_path / "notes.txt", "no key")
    secret = next(line for line in other.read_text().splitlines() if line[0] != "#")

    for key, message in (
        (other, "doesn't open this Archive"),
        (public, "holds a public key"),
        (no_key, "isn't a file with a private key"),
        (tmp_path / "missing.txt", "No such file"),
        (tmp_path, "Is a directory"),
    ):
        for outcome in (
            backups.verify(archive, "--key", str(key)),
            backups.restore(archive, tmp_path / "new", "--key", str(key)),
        ):
            assert outcome.code == 2
            assert message in outcome.err
            assert str(key) in outcome.err
            assert secret not in outcome.err
            assert backups.public_key not in outcome.err
        assert not (tmp_path / "new").exists()


def test_encrypted_archive_without_a_key(
    repo: Path, backups: Backups, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = backups.run(repo).archive

    assert main(["verify", str(archive)]) == 2
    assert "--key FILE" in capsys.readouterr().err


def test_key_from_a_pipe(repo: Path, backups: Backups) -> None:
    archive = backups.run(repo).archive
    reader, writer = os.pipe()
    os.write(writer, backups.key_file.read_bytes())
    os.close(writer)

    outcome = backups.verify(archive, "--key", f"/dev/fd/{reader}")

    os.close(reader)
    assert outcome.code == 0


def test_files_that_are_no_archives(tmp_path: Path, backups: Backups) -> None:
    files = {
        "text": b"hello",
        "empty": b"",
        "gzip": gzip.compress(b"hello"),
        "age": b"age-encryption.org/v1\n",
        "zeros": gzip.compress(bytes(10240)),
    }
    for name, content in files.items():
        fail(backups, write(tmp_path / f"{name}.age", content), tmp_path)
    assert "isn't an Archive" in fail(backups, tmp_path / "text.age", tmp_path)
    assert "No such file" in fail(backups, tmp_path / "missing", tmp_path)
    assert "Is a directory" in fail(backups, tmp_path, tmp_path)


# Damage.


def test_damaged_encrypted_archive(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    write(repo / "large.bin", os.urandom(200_000))
    whole = backups.run(repo).archive.read_bytes()
    middle = len(whole) // 2
    damaged = {
        "last byte": whole[:-1] + bytes([whole[-1] ^ 1]),
        "one byte": whole[:middle] + bytes([whole[middle] ^ 1]) + whole[middle + 1 :],
        "cut by one": whole[:-1],
        "cut in the middle": whole[:middle],
        "header only": whole[:2500],
        "longer": whole + b"x",
    }
    for name, content in damaged.items():
        error = fail(backups, write(tmp_path / f"{name}.age", content), tmp_path)
        assert "is damaged" in error, name


def test_damaged_unencrypted_archive(
    unencrypted: Path, tmp_path: Path, backups: Backups
) -> None:
    whole = unencrypted.read_bytes()
    tar = gzip.decompress(whole)
    end = len(tar.rstrip(b"\0"))
    end += -end % 512
    second = tar.index(b"NOT-INCLUDED.md\0")
    damaged = {
        "checksum": whole[:-8] + bytes([whole[-8] ^ 1]) + whole[-7:],
        "size": whole[:-1] + b"\1",
        "no size": whole[:-4],
        "no trailer": whole[:-8],
        "cut": whole[: len(whole) // 2],
        "trailing": whole + b"garbage",
        "no end marker": gzip.compress(tar[:end]),
        "half an end marker": gzip.compress(tar[: end + 512]),
        "cut inside an entry": gzip.compress(tar[: end - 700]),
        "cut between entries": gzip.compress(tar[:second]),
        "damaged header": gzip.compress(tar[:second] + b"X" + tar[second + 1 :]),
        "more after the end": gzip.compress(tar + tar),
        "two in one": whole + whole,
    }
    for name, content in damaged.items():
        fail(backups, write(tmp_path / f"{name}.tar.gz", content), tmp_path)


def test_content_that_does_not_match_the_manifest(
    unencrypted: Path, tmp_path: Path, backups: Backups
) -> None:
    assert backups.verify(Forgery(unencrypted).write(tmp_path / "same")).code == 0

    def expect(message: str, change) -> None:
        forgery = Forgery(unencrypted)
        change(forgery)
        error = fail(backups, forgery.write(tmp_path / "forged"), tmp_path)
        assert message in error

    expect("missing: main/.env", lambda it: it.remove("main/.env"))
    expect("missing: git/history.bundle", lambda it: it.remove("git/history.bundle"))
    expect("missing: git/config", lambda it: it.remove("git/config"))
    expect("changed: git/config", lambda it: it.replace("git/config", b"[a]\n\tb\n"))
    expect("not in the manifest: git/x", lambda it: it.add("git/x"))
    expect("missing: RESTORE.md", lambda it: it.remove("RESTORE.md"))
    expect("no manifest.json", lambda it: it.remove("manifest.json"))
    expect("changed: main/.env", lambda it: it.replace("main/.env", b"TOKEN=2"))
    expect("not in the manifest: main/x", lambda it: it.add("main/x"))
    expect("not in the manifest: x", lambda it: it.add("x"))

    def lead_elsewhere(forgery: Forgery) -> None:
        for entry, _ in forgery.entries:
            if entry.issym():
                entry.linkname = "b.txt"

    expect("changed: main/link", lead_elsewhere)


def test_history_that_does_not_match_the_manifest(
    unencrypted: Path, repo: Path, tmp_path: Path, backups: Backups
) -> None:
    commit = git(repo, "rev-parse", "HEAD").strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").strip()

    def expect(message: str, change) -> None:
        forgery = Forgery(unencrypted)
        forgery.change_manifest(change)
        error = fail(backups, forgery.write(tmp_path / "forged"), tmp_path)
        assert message in error

    extra = {"name": "refs/heads/extra", "object": commit}
    expect("refs/heads/extra", lambda it: it["git"]["refs"].append(extra))
    expect("refs/heads/main", lambda it: it["git"]["refs"][0].update(object=tree))
    expect("refs/heads/main", lambda it: it["git"]["refs"].clear())
    expect("history lacks", lambda it: it["git"]["head"].update(commit="1" * 40))


def test_bundle_with_missing_objects(
    unencrypted: Path, repo: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "commit", "-q", "--allow-empty", "-m", "second")
    bundle = tmp_path / "thin.bundle"
    git(repo, "bundle", "create", "-q", str(bundle), "HEAD~1..main")
    forgery = Forgery(unencrypted)
    content = bundle.read_bytes()
    forgery.replace("git/history.bundle", content)
    forgery.change_manifest(
        lambda it: it["git"]["bundle"].update(
            size=len(content), sha256=sha256(content).hexdigest()
        )
    )

    error = fail(backups, forgery.write(tmp_path / "forged"), tmp_path)

    assert "the git" in error


def test_manifest_that_cannot_be_used(
    unencrypted: Path, tmp_path: Path, backups: Backups
) -> None:
    for content in (
        b"",
        b"[]",
        b"{}",
        b"null",
        b"[" * 100_000,
        b'{"schema_version":1}',
    ):
        forgery = Forgery(unencrypted)
        forgery.replace("manifest.json", content)
        error = fail(backups, forgery.write(tmp_path / "forged"), tmp_path)
        assert "manifest" in error
    forgery = Forgery(unencrypted)
    forgery.change_manifest(lambda it: it.update(schema_version="2.0"))
    error = fail(backups, forgery.write(tmp_path / "forged"), tmp_path)
    assert "Use a newer version" in error


# Failures while unpacking.


def test_too_little_space(
    repo: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(repo / "zeros.bin", b"\0" * 3 * MB)
    archive = backups.run(repo).archive

    # Too little for the Archive itself, and for the large file in it.
    for free in (1000, 2 * MB):
        usage = SimpleNamespace(total=10 * MB, used=0, free=free)
        monkeypatch.setattr(shutil, "disk_usage", lambda path, usage=usage: usage)
        error = fail(backups, archive, tmp_path)
        assert "isn't enough free space" in error
        assert "XDG_CACHE_HOME" in error


def test_failure_to_write_leaves_nothing(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    write(repo / "large.bin", os.urandom(2 * MB))
    archive = backups.run(repo).archive
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (MB, limits[1]))
    try:
        assert "File too large" in fail(backups, archive, tmp_path)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)


@pytest.mark.parametrize("program", ["age", "git"])
def test_interrupted_run_leaves_nothing(
    program: str,
    repo: Path,
    tmp_path: Path,
    backups: Backups,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write(repo / "large.bin", os.urandom(4 * MB))
    archive = backups.run(repo).archive
    marks = {"age": "--decrypt", "git": "clone"}
    stand_in_program(
        program,
        f"""
        import signal, subprocess, time
        if {marks[program]!r} in sys.argv:
            os.kill(os.getppid(), signal.SIGINT)
            time.sleep(5)
        os.execv(REAL, sys.argv)
        """,
        tmp_path,
        monkeypatch,
    )

    with pytest.raises(KeyboardInterrupt):
        backups.verify(archive)
    assert backups.leftovers() == []
    with pytest.raises(KeyboardInterrupt):
        backups.restore(archive, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_unfinished_restore_is_marked(
    repo: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What a killed run would leave, seen while git builds the main checkout.
    archive = backups.run(repo).archive
    seen = tmp_path / "seen"
    stand_in_program(
        "git",
        f"""
        if "read-tree" in sys.argv:
            import json
            with open({str(seen)!r}, "w") as file:
                json.dump(os.listdir({str(tmp_path / "new")!r}), file)
        os.execv(REAL, sys.argv)
        """,
        tmp_path,
        monkeypatch,
    )

    assert backups.restore(archive, tmp_path / "new").code == 0

    assert "restore-not-finished" in json.loads(seen.read_text())
    assert sorted(os.listdir(tmp_path / "new")) == ["api", "linked"]
