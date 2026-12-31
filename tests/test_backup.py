import hashlib
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

KB = 1024
BINARY = b"\0" * 20 * KB
STAMP = r"\d{4}-\d\d-\d\dT\d{6}Z"


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@pytest.fixture
def repo(home: Path) -> Path:
    """A repository with a file for every Layer and a linked worktree."""
    repo = make_repo(
        home / "code" / "api",
        {".gitignore": "*.bin\n.env\nnode_modules/\n", "a.txt": "committed\n"},
    )
    write(repo / "a.txt", "edited\n")
    write(repo / "new.txt", "new\n")
    write(repo / ".env", "TOKEN=1\n")
    write(repo / "large.bin", BINARY)
    write(repo / "node_modules" / "pkg" / "index.js", "x")
    git(repo, "worktree", "add", "-q", "-b", "feature", str(home / "code" / "linked"))
    write(home / "code" / "linked" / "large.bin", BINARY)
    write(home / "code" / "linked" / "todo.txt", "later\n")
    return repo


# Where an Archive goes, and what it holds.


def test_everything_is_saved_without_a_cut_off(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    run = backups.run(repo, "--machine", "laptop")

    assert (run.code, run.err) == (0, "")
    assert run.archive.parent == backups.target / "laptop" / "code" / "api"
    assert re.fullmatch(rf"api_{STAMP}_extras\.tar\.gz\.age", run.archive.name)
    assert backups.files() == [run.archive]
    assert stat.S_IMODE(run.archive.stat().st_mode) == 0o600
    assert run.archive.read_bytes().startswith(b"age-encryption.org/v1\n")

    unpacked = run.unpack(tmp_path / "unpacked")
    assert sorted(path.name for path in unpacked.root.iterdir()) == [
        "NOT-INCLUDED.md",
        "RESTORE.md",
        "git",
        "main",
        "manifest.json",
        "worktrees",
    ]
    assert {name: file["layer"] for name, file in unpacked.files.items()} == {
        "main/a.txt": "unsaved",
        "main/new.txt": "unsaved",
        "main/.env": "small-private",
        "main/large.bin": "everything-else",
        "worktrees/linked/todo.txt": "unsaved",
        "worktrees/linked/large.bin": "extras",
    }
    for name, file in unpacked.files.items():
        assert file["sha256"] == sha256((unpacked.root / name).read_bytes())
    assert (unpacked.root / "main" / "a.txt").read_text() == "edited\n"
    assert unpacked.files["main/large.bin"]["reason"] == "gitignored, not small"
    assert unpacked.manifest["cut_off"] == "extras"
    assert unpacked.manifest["machine"] == "laptop"
    assert unpacked.manifest["project"] == {
        "name": "api",
        "path": str(repo),
        "kind": "repository",
        "git_directory": str(repo / ".git"),
        "umask": f"{~(repo / '.git').stat().st_mode & 0o077:03o}",
    }
    assert "main/node_modules/  (built-in ignore: node_modules)" in (
        unpacked.not_included
    )


def test_cut_off_leaves_out_later_layers(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    write(repo / "models" / "deep" / "one.bin", BINARY)
    write(repo / "models" / "two.bin", BINARY)
    write(repo / "mixed" / "three.bin", BINARY)
    write(repo / "mixed" / "notes.txt", 1)

    run = backups.run(repo, "--through", "small-private")

    assert run.code == 0
    assert run.archive.name.endswith("_small-private.tar.gz.age")
    assert "Left out: everything-else (4 files, 80.0 KB)" in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert set(unpacked.files) == {
        "main/a.txt",
        "main/new.txt",
        "main/.env",
        "main/mixed/notes.txt",
        "worktrees/linked/todo.txt",
    }
    _, everything_else, extras = unpacked.not_included.split("## Layer left out: ")
    assert everything_else.startswith("everything-else\n")
    assert "    main/large.bin  (20.0 KB)\n" in everything_else
    assert "    main/models/  (files: 2, 40.0 KB)\n" in everything_else
    assert "    main/mixed/three.bin  (20.0 KB)\n" in everything_else
    assert "    worktrees/linked/large.bin  (20.0 KB)\n" in extras


def test_cut_off_before_history_has_no_bundle(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    run = backups.run(repo, "--through", "unsaved")

    unpacked = run.unpack(tmp_path / "unpacked")
    assert run.code == 0
    assert not (unpacked.root / "git").exists()
    assert unpacked.manifest["git"]["bundle"] is None
    assert "## Layer left out: history" in unpacked.not_included
    assert "the git history, with all branches and tags" in unpacked.not_included
    commit = git(repo, "rev-parse", "HEAD").strip()
    assert f"- main/: branch main, at commit {commit}" in unpacked.restore


def test_no_worktrees_is_marked_in_the_name(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    run = backups.run(repo, "--no-worktrees", "--through", "small-private")

    assert re.fullmatch(
        rf"api_{STAMP}_small-private_no-worktrees\.tar\.gz\.age", run.archive.name
    )
    unpacked = run.unpack(tmp_path / "unpacked")
    assert not (unpacked.root / "worktrees").exists()
    assert not unpacked.manifest["includes_worktrees"]
    assert [item["state"] for item in unpacked.manifest["checkouts"]] == [
        "included",
        "left-out",
    ]
    assert "## Linked worktrees left out by `--no-worktrees`" in unpacked.not_included


def test_run_from_a_linked_worktree_saves_the_same_project(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    run = backups.run(home / "code" / "linked", "--machine", "laptop")

    assert run.archive.parent == backups.target / "laptop" / "code" / "api"
    assert "main/new.txt" in run.unpack(tmp_path / "unpacked").files


def test_rules_are_applied_and_recorded(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    rules = "never new.txt\nsmall-private large.bin\n"
    write(repo / ".private-sync-rules", rules)

    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")

    assert unpacked.manifest["rules"] == rules
    file = unpacked.files["main/large.bin"]
    assert (file["layer"], file["rule"], file["rule_line"]) == (
        "small-private",
        "large.bin",
        2,
    )
    assert "main/new.txt" not in unpacked.files
    assert (
        "main/new.txt  (line 1 of .private-sync-rules: never new.txt)"
        in unpacked.not_included
    )


def test_plain_directory(tmp_path: Path, home: Path, backups: Backups) -> None:
    directory = home / "notes"
    write(directory / "a.md", "text")
    write(directory / "large.bin", BINARY)

    run = backups.run(directory)

    unpacked = run.unpack(tmp_path / "unpacked")
    assert run.code == 0
    assert unpacked.manifest["git"] is None
    assert "Git state" not in unpacked.not_included
    assert unpacked.files["main/a.md"]["layer"] == "small-private"
    restored = unpacked.follow_instructions()
    assert (restored / "a.md").read_text() == "text"


def test_project_outside_the_home_directory(tmp_path: Path, backups: Backups) -> None:
    write(tmp_path / "data" / "a.md", "text")

    run = backups.run(tmp_path / "data", "--machine", "laptop")

    place = backups.target / "laptop" / "_root" / tmp_path.relative_to("/") / "data"
    assert run.archive.parent == place


def test_bare_repository_beside_its_worktrees(
    tmp_path: Path, home: Path, repo: Path, backups: Backups
) -> None:
    project = home / "all"
    git(home, "clone", "-q", "--bare", str(repo), str(project / ".bare"))
    write(project / ".git", "gitdir: ./.bare\n")
    write(project / "loose.txt", 1)
    git(project, "worktree", "add", "-q", str(project / "trunk"), "main")
    write(project / "trunk" / "new.txt", "new")

    run = backups.run(project / "trunk", "--machine", "laptop")

    assert run.code == 0
    assert run.archive.parent == backups.target / "laptop" / "all"
    assert run.archive.name.startswith("all_")
    assert "in no Checkout, so not counted: loose.txt" in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert set(unpacked.files) == {"worktrees/trunk/new.txt"}
    assert not (unpacked.root / "main").exists()
    assert unpacked.manifest["project"]["kind"] == "bare-repository"
    assert ("outside-checkouts", None, None) in unpacked.notes
    unpacked.follow_instructions()
    trunk = unpacked.root / "restored-worktrees" / "trunk"
    assert (trunk / "new.txt").read_text() == "new"
    assert (trunk / "a.txt").read_text() == "committed\n"


def test_loose_files_in_a_bare_repository_are_named(
    tmp_path: Path, home: Path, repo: Path, backups: Backups
) -> None:
    bare = home / "all"
    git(home, "clone", "-q", "--bare", str(repo), str(bare))
    write(bare / ".env", "TOKEN=1")

    run = backups.run(bare)

    assert run.code == 0
    assert "in no Checkout, so not counted: .env" in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert ("outside-checkouts", None, None) in unpacked.notes
    assert "in no Checkout, so not counted: .env" in unpacked.not_included


# How files are stored.


def test_modes_times_and_symlinks_are_kept(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    directory = home / "files"
    script = write(directory / "private" / "run.sh", "#!/bin/sh\n")
    script.chmod(0o750)
    os.utime(script, ns=(0, 1_700_000_000_123_456_789))
    old = write(directory / "old.txt", "old")
    os.utime(old, ns=(0, -1_500_000_000))
    (directory / "link").symlink_to("private/run.sh")
    (directory / "broken").symlink_to("/no/such/file")
    (directory / "outside").symlink_to(tmp_path)
    (directory / "private").chmod(0o500)

    try:
        unpacked = backups.run(directory).unpack(tmp_path / "unpacked")
    finally:
        (directory / "private").chmod(0o700)

    main = unpacked.root / "main"
    info = (main / "private" / "run.sh").stat()
    assert stat.S_IMODE(info.st_mode) == 0o750
    assert info.st_mtime_ns == 1_700_000_000_123_456_789
    assert (main / "old.txt").stat().st_mtime_ns == -1_500_000_000
    assert stat.S_IMODE((main / "private").stat().st_mode) == 0o700
    assert os.readlink(main / "link") == "private/run.sh"
    assert os.readlink(main / "broken") == "/no/such/file"
    assert os.readlink(main / "outside") == str(tmp_path)
    assert unpacked.files["main/link"]["link_target"] == "private/run.sh"
    assert unpacked.files["main/link"]["sha256"] is None


def test_file_names_can_hold_any_byte(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    names = [
        b"caf\xc3\xa9",
        b"not-utf8-\xff\xfe",
        b"line\nbreak",
        b"back\\slash",
        b"-dash",
        b"d" * 200 + b"/" + b"f" * 200,
        b"\xff" * 120 + b"/" + b"long",
    ]
    directory = home / "files"
    for name in names:
        write(directory / os.fsdecode(name), name)

    unpacked = backups.run(directory).unpack(tmp_path / "unpacked")

    for name in names:
        path = f"main/{os.fsdecode(name)}"
        assert (unpacked.root / path).read_bytes() == name
        assert unpacked.files[path]["sha256"] == sha256(name)


def test_entries_say_nothing_about_the_user(repo: Path, backups: Backups) -> None:
    run = backups.run(repo)

    listing = subprocess.run(
        f'age -d -i "{backups.key_file}" "{run.archive}" | tar -tzvf -',
        shell=True,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert {line.split()[1] for line in listing.splitlines()} == {"0/0"}


# Names and secrets on the Target.


def test_instructions_beside_the_archive(repo: Path, backups: Backups) -> None:
    run = backups.run(repo)

    instructions = (run.archive.parent / "HOW-TO-RESTORE.txt").read_text()
    assert "version 1.3.0 or later" in instructions
    assert "age --decrypt -i PRIVATE-KEY-FILE" in instructions
    assert "tar -xzpf -" in instructions
    for name in ("api", "linked", "a.txt", ".env", "main", str(repo)):
        assert name not in instructions.split()


def test_public_key_stays_off_the_target(
    repo: Path, tmp_path: Path, backups: Backups, caplog: pytest.LogCaptureFixture
) -> None:
    run = backups.run(repo)

    unpacked = run.unpack(tmp_path / "unpacked")
    key = backups.public_key[:40]
    assert key not in run.out + run.err + caplog.text
    for root in (backups.target, unpacked.root):
        for path in root.rglob("*"):
            assert path.is_dir() or key.encode() not in path.read_bytes()


def test_credentials_in_remote_urls_are_removed(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    urls = {
        "web": ("https://me:s3cret@example.com/a.git", "https://example.com/a.git"),
        "token": ("https://s3cret@example.com/a@b", "https://example.com/a@b"),
        "query": ("https://example.com/a?key=s3cret", "https://example.com/a"),
        "slash": ("https://me:s3/cret@example.com/a", "https://example.com/a"),
        "port": ("http://me:s3cret@example.com:80/a", "http://example.com:80/a"),
        "ssh": ("ssh://git:s3cret@example.com/a", "ssh://git@example.com/a"),
        "scp": ("git@example.com:me/a.git", "git@example.com:me/a.git"),
        "disk": ("../other", "../other"),
    }
    for name, (url, _) in urls.items():
        git(repo, "remote", "add", name, url)

    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")

    saved = {item["name"]: item["url"] for item in unpacked.manifest["git"]["remotes"]}
    assert saved == {name: clean for name, (_, clean) in urls.items()}
    for name in ("manifest.json", "RESTORE.md", "NOT-INCLUDED.md"):
        assert "s3" not in (unpacked.root / name).read_text()
    restored = unpacked.follow_instructions()
    for name, (_, clean) in urls.items():
        assert git(restored, "config", f"remote.{name}.url").strip() == clean


def test_names_are_never_reused(repo: Path, backups: Backups) -> None:
    first = backups.run(repo, "--through", "unsaved").archive
    kept = first.read_bytes()

    others = [backups.run(repo, "--through", "unsaved").archive for _ in range(2)]

    assert len({first, *others}) == 3
    assert first.read_bytes() == kept
    assert backups.files() == sorted([first, *others])


def test_unencrypted_only_when_the_config_says_so(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    backups.without_encryption()

    run = backups.run(repo)

    assert run.code == 0
    assert re.fullmatch(rf"api_{STAMP}_extras\.tar\.gz", run.archive.name)
    assert stat.S_IMODE(run.archive.stat().st_mode) == 0o600
    assert "main/.env" in run.unpack(tmp_path / "unpacked").files


# The Project and temporary files.


def test_source_is_unchanged_and_temporary_files_are_removed(
    repo: Path, home: Path, backups: Backups
) -> None:
    before = tree_state(home / "code")

    run = backups.run(repo)

    assert run.code == 0
    assert tree_state(home / "code") == before
    assert backups.leftovers() == []
    assert stat.S_IMODE(backups.cache.stat().st_mode) == 0o700


@pytest.mark.parametrize("place", ["target", "cache"])
def test_nothing_is_written_inside_the_project(
    place: str, repo: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside = repo / "inside"
    inside.mkdir()
    if place == "target":
        backups.configure(f'path = "{inside}"')
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", str(inside))

    error = backups.fail(repo)

    assert "nothing may be written" in error
    assert list(inside.iterdir()) == []
