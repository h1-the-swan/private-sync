"""Repositories that git can't use, whose git directory is copied as it is."""

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from project_helpers import git, make_repo, random_bytes, tree_state, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

SMALL, LARGE = "small-private", "everything-else"


@pytest.fixture
def repo(home: Path) -> Path:
    repo = make_repo(
        home / "repo", {"a.txt": "a\n", "d/large.bin": random_bytes(40_000)}
    )
    git(repo, "branch", "other")
    write(repo / "a.txt", "second\n")
    git(repo, "commit", "-q", "-a", "-m", "second")
    write(repo / "new.txt", "new")
    write(repo / "node_modules" / "x.js", "made again")
    return repo


def _object_file(repo: Path, name: str) -> Path:
    object_id = git(repo, "rev-parse", name).strip()
    return repo / ".git" / "objects" / object_id[:2] / object_id[2:]


def _damage(path: Path, at: int) -> None:
    path.chmod(0o644)
    content = bytearray(path.read_bytes())
    content[at : at + 4] = b"XXXX"
    path.write_bytes(content)


def broken_ref(repo: Path) -> None:
    write(repo / ".git" / "refs" / "heads" / "broken", "garbage\n")


def ref_to_nothing(repo: Path) -> None:
    write(repo / ".git" / "refs" / "heads" / "broken", "1" * 40 + "\n")


def missing_object(repo: Path) -> None:
    _object_file(repo, "HEAD~1:a.txt").unlink()


def missing_commit(repo: Path) -> None:
    _object_file(repo, "HEAD").unlink()


def unreadable_config(repo: Path) -> None:
    write(repo / ".git" / "config", "[broken\n")


def missing_head(repo: Path) -> None:
    (repo / ".git" / "HEAD").unlink()


def another_owner(repo: Path) -> None:
    os.environ["GIT_TEST_ASSUME_DIFFERENT_OWNER"] = "1"


DAMAGES = {
    "broken ref": (broken_ref, "broken"),
    "ref to nothing": (ref_to_nothing, "broken"),
    "missing object": (missing_object, "missing"),
    "missing commit": (missing_commit, "bad object"),
    "unreadable config": (unreadable_config, "bad config line 1"),
    "missing HEAD": (missing_head, "not a git repository"),
    "another owner": (another_owner, "dubious ownership"),
}


def layers(rows: dict) -> dict[str, tuple[str, str]]:
    names = "unsaved", SMALL, LARGE, "extras"
    return {name: tuple(rows[name][:2]) for name in names}


@pytest.mark.parametrize("damage, reason", DAMAGES.values(), ids=DAMAGES)
def test_damaged_repository_round_trip(
    damage: Callable[[Path], None],
    reason: str,
    repo: Path,
    tmp_path: Path,
    backups: Backups,
    preview,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "0")
    damage(repo)
    before = tree_state(repo)

    counted = preview(repo)
    if damage not in (ref_to_nothing, missing_object):  # `explain` doesn't look for it.
        assert main(["explain", str(repo / "new.txt")]) == 1
        explained = capsys.readouterr().out
        assert SMALL in explained and reason in explained
    run = backups.run(repo)

    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "0")
    assert tree_state(repo) == before
    assert (counted.code, run.code, run.err) == (1, 1, "")
    for output in (counted.section("Problems"), run.out):
        assert output.count("git failed") == 1
        assert reason in output
    assert layers(counted.rows) == {
        "unsaved": ("0", "0 B"), SMALL: ("2", "10 B"), LARGE: ("1", "39.1 KB"),
        "extras": ("0", "0 B"),
    }  # fmt: skip
    unpacked = run.unpack(tmp_path / "unpacked")
    assert {path: file["layer"] for path, file in unpacked.files.items()} == {
        "main/a.txt": SMALL, "main/new.txt": SMALL, "main/d/large.bin": LARGE
    }  # fmt: skip
    copy = unpacked.root / "git" / "directory"
    for name in ("index", "refs/heads/other", "logs/HEAD", "config"):
        assert (copy / name).read_bytes() == (repo / ".git" / name).read_bytes()

    verified = backups.verify(run.archive)
    assert verified.code == 1
    assert "git couldn't use the repository when it was saved" in verified.out
    assert reason in verified.out
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 1
    assert "git couldn't use the repository when it was saved" in outcome.out
    restored = tmp_path / "new" / "repo"
    for name in ("a.txt", "new.txt", "d/large.bin"):
        assert (restored / name).read_bytes() == (repo / name).read_bytes()
    other = (repo / ".git" / "refs" / "heads" / "other").read_text()
    assert git(restored, "rev-parse", "other") == other
    by_hand = unpacked.follow_instructions()
    assert git(by_hand, "rev-parse", "other") == other
    assert (by_hand / "new.txt").read_text() == "new"
    if damage in (another_owner, broken_ref, unreadable_config):
        assert git(restored, "log", "--format=%s", "HEAD") == "second\ninitial\n"
        changes = git(restored, "status", "--porcelain")
        assert changes == "?? new.txt\n"


@pytest.mark.parametrize("damage", [broken_ref, missing_object])
@pytest.mark.parametrize("place", ["repo", "repo/own"])
def test_tracked_files_in_a_directory_with_a_built_in_ignore(
    place: str,
    damage: Callable[[Path], None],
    repo: Path,
    home: Path,
    tmp_path: Path,
    backups: Backups,
    explain,
) -> None:
    """git can still list them, though it can't use the repository."""
    damaged = home / place
    if damaged != repo:
        make_repo(damaged, {"a.txt": "a\n"})
        write(damaged / "a.txt", "second\n")
        git(damaged, "commit", "-q", "-a", "-m", "second")
    write(damaged / "build" / "deep" / "tool.py", "committed")
    git(damaged, "add", "-f", "build")
    git(damaged, "commit", "-q", "-m", "tool")
    write(damaged / "build" / "deep" / "tool.py", "edited")
    write(damaged / "build" / "deep" / "made.o", "made again")
    write(damaged / "build" / "other" / "made.o", "made again")
    damage(damaged)
    before = tree_state(repo)

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (1, 1)
    restored = tmp_path / "new" / place / "build"
    assert [path for path in restored.rglob("*") if path.is_file()] == [
        restored / "deep" / "tool.py"
    ]
    assert (restored / "deep" / "tool.py").read_text() == "edited"
    if damage is broken_ref:
        assert explain(damaged / "build/deep/tool.py").layer == "small-private"
    assert tree_state(repo) == before


def test_pack_with_a_wrong_byte(repo: Path, tmp_path: Path, backups: Backups) -> None:
    """git makes a bundle of it without an error, and can't read that bundle."""
    write(repo / "noise.bin", random_bytes(50_000))
    git(repo, "add", "noise.bin")
    git(repo, "commit", "-q", "-m", "noise")
    git(repo, "repack", "-a", "-d", "-q")
    (pack,) = (repo / ".git" / "objects" / "pack").glob("*.pack")
    _damage(pack, pack.stat().st_size // 2)

    run = backups.run(repo)

    assert run.code == 1
    assert run.out.count("git failed") == 1
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 1
    restored = tmp_path / "new" / "repo"
    assert (restored / "noise.bin").read_bytes() == (repo / "noise.bin").read_bytes()
    log = git(restored, "log", "--format=%s")
    assert log == "noise\nsecond\ninitial\n"


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_dot_git_that_leads_nowhere(
    kind: str, home: Path, tmp_path: Path, backups: Backups, preview
) -> None:
    repo = home / "repo"
    write(repo / "a.txt", "a")
    if kind == "file":
        write(repo / ".git", "gitdir: ../gone\n")
    else:
        (repo / ".git").symlink_to("../gone")

    counted = preview(repo)
    run = backups.run(repo)

    assert (counted.code, run.code) == (1, 1)
    assert counted.layer(SMALL) == ("1", "1 B")
    unpacked = run.unpack(tmp_path / "unpacked")
    saved = unpacked.root / "git" / "directory" / "dot-git"
    if kind == "file":
        assert saved.read_text() == "gitdir: ../gone\n"
    else:
        assert os.readlink(saved) == "../gone"
    assert backups.verify(run.archive).code == 1
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 1
    assert "git couldn't use the repository when it was saved" in outcome.out
    restored = tmp_path / "new" / "repo"
    assert [path.name for path in restored.iterdir()] == ["a.txt"]
    aside = tmp_path / "new" / "repo-not-in-effect" / "git-directory" / "dot-git"
    assert os.path.lexists(aside)
    assert (unpacked.follow_instructions() / "a.txt").read_text() == "a"


def test_without_git_only_plain_directories_work(
    repo: Path, home: Path, tmp_path: Path, backups: Backups, monkeypatch
) -> None:
    plain = home / "plain"
    write(plain / "a.txt", "a")
    programs = tmp_path / "programs"
    programs.mkdir()
    for name in ("age", "age-keygen"):
        (programs / name).symlink_to(shutil.which(name))
    monkeypatch.setenv("PATH", str(programs))

    assert backups.run(plain).code == 0
    assert "git isn't installed" in backups.fail(repo)


def test_untouched_parts_of_a_damaged_git_directory(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    """What makes the rest of the state: worktrees, stashes, staged content, a merge."""
    shutil.rmtree(repo / "node_modules")
    write(repo / "a.txt", "stashed\n")
    git(repo, "stash", "push", "-q", "-m", "stashed")
    worktree = home / "elsewhere"
    git(repo, "worktree", "add", "-q", "-b", "side", str(worktree))
    write(worktree / "a.txt", "side\n")
    git(worktree, "commit", "-q", "-a", "-m", "side")
    write(worktree / "staged.txt", "staged")
    git(worktree, "add", "staged.txt")
    write(repo / "a.txt", "main\n")
    git(repo, "commit", "-q", "-a", "-m", "main")
    assert "CONFLICT" in _merge(repo, "side")
    write(repo / ".git" / "refs" / "heads" / "broken", "garbage\n")
    state = [git(path, "status", "--porcelain") for path in (repo, worktree)]

    from_repo, from_worktree = backups.run(repo), backups.run(worktree)

    assert (from_repo.code, from_worktree.code) == (1, 1)
    assert from_repo.archive.parent == from_worktree.archive.parent
    outcome = backups.restore(from_worktree.archive, tmp_path / "new")
    assert outcome.code == 1
    assert "merge" in "".join(outcome.section("In progress"))
    assert "refs/heads/broken" in "".join(outcome.section("Problems while"))
    restored = [tmp_path / "new" / name for name in ("repo", "elsewhere")]
    assert [git(path, "status", "--porcelain") for path in restored] == state
    assert git(restored[0], "stash", "list") == git(repo, "stash", "list")
    assert git(restored[0], "log", "-g", "--format=%gs", "main") == git(
        repo, "log", "-g", "--format=%gs", "main"
    )
    git(restored[0], "fsck", "--full")


def _merge(repo: Path, branch: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "merge", branch], capture_output=True, text=True
    )
    return result.stdout


def test_damaged_stash_list_in_a_copy(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    for text in ("one", "two", "three"):
        write(repo / "a.txt", text)
        git(repo, "stash", "push", "-q", "-m", text)
    log = repo / ".git" / "logs" / "refs" / "stash"
    lines = log.read_bytes().split(b"\n")
    lines[1] = b"garbage"
    write(log, b"\n".join(lines))
    broken_ref(repo)
    archive = backups.run(repo).archive

    verified = backups.verify(archive)
    outcome = backups.restore(archive, tmp_path / "new")

    for problems in (
        verified.section("Problems that a restore"),
        outcome.section("Problems while"),
    ):
        text = "some stashes aren't restored"
        assert text in "".join(problems)
        assert "missing: 1 of 3" in "".join(problems)
    listed = git(tmp_path / "new" / "repo", "stash", "list", "--format=%gs")
    assert listed == "On main: three\nOn main: one\n"


def test_loose_files_in_a_damaged_bare_repository_are_saved(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    bare = home / "bare.git"
    git(home, "clone", "-q", "--bare", "--no-hardlinks", str(repo), str(bare))
    write(bare / "notes.md", "loose")
    object_id = git(bare, "rev-parse", "HEAD~1:a.txt").strip()
    (bare / "objects" / object_id[:2] / object_id[2:]).unlink()

    run = backups.run(bare)

    assert run.code == 1
    assert "in no Checkout" not in run.out
    copy = run.unpack(tmp_path / "unpacked").root / "git" / "directory"
    assert (copy / "notes.md").read_text() == "loose"


def test_credentials_and_caches_are_left_out(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    secret = "hunter2"
    git(repo, "remote", "add", "origin", f"https://me:{secret}@example.com/r.git")
    git(repo, "config", "http.extraHeader", f"Authorization: Basic {secret}")
    dot_git = repo / ".git"
    line = f"{'0' * 40} {'0' * 40} A <a@b> 1 +0000\tclone: from "
    write(dot_git / "logs" / "HEAD", f"{line}https://me:{secret}@example.com/r.git\n")
    module = f'[remote "origin"]\n\turl = https://me:{secret}@example.com/m.git\n'
    write(dot_git / "modules" / "lib" / "config", module)
    write(dot_git / "modules" / "lib" / "HEAD", "ref: refs/heads/main\n")
    write(dot_git / "worktrees" / "gone" / "config.worktree", f"[bro{module}")
    for name in ("index.lock", "gc.pid", "FETCH_HEAD", "objects/pack/tmp_pack_abc"):
        write(dot_git / name, "x")
    missing_head(repo)

    run = backups.run(repo)

    unpacked = run.unpack(tmp_path / "unpacked")
    names = set()
    for path in unpacked.root.rglob("*"):
        if path.is_file():
            assert secret.encode() not in path.read_bytes(), path
            names.add(path.name)
    assert names.isdisjoint({"index.lock", "gc.pid", "FETCH_HEAD", "tmp_pack_abc"})
    copy = unpacked.root / "git" / "directory"
    assert "https://example.com/r.git" in (copy / "config").read_text()
    assert "https://example.com/m.git" in (copy / "modules/lib/config").read_text()
    assert "https://example.com/r.git" in (copy / "logs/HEAD").read_text()
    for name in ("config", "logs/HEAD", "modules/lib/config"):
        assert name in unpacked.not_included


def test_shared_clone_with_damage(home: Path, tmp_path: Path, backups: Backups) -> None:
    source = make_repo(tmp_path / "source", {"a.txt": "a"})
    repo = home / "repo"
    git(tmp_path, "clone", "-q", "--shared", str(source), str(repo))
    broken_ref(repo)

    run = backups.run(repo)
    shutil.rmtree(source)

    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 1
    restored = tmp_path / "new" / "repo"
    assert git(restored, "log", "--format=%s") == "initial\n"
    assert not (restored / ".git" / "objects" / "info" / "alternates").exists()


def test_git_directory_that_changes_while_it_is_copied(
    repo: Path, tmp_path: Path, backups: Backups, while_copying
) -> None:
    broken_ref(repo)
    large = repo / ".git" / "a-large-file"
    large.write_bytes(os.urandom(3_000_000))
    loose = _object_file(repo, "HEAD")
    packed = repo / ".git" / "objects" / "pack" / f"pack-{'a' * 40}.pack"
    # As if by `git gc`, whose new pack comes before the loose objects are deleted.
    while_copying(
        f"os.utime({str(large)!r}); os.makedirs({str(packed.parent)!r}, exist_ok=True);"
        f" open({str(packed)!r}, 'w').write('x'); os.unlink({str(loose)!r})"
    )

    run = backups.run(repo)

    assert run.code == 1
    unpacked = run.unpack(tmp_path / "unpacked")
    codes = [code for code, _, _ in unpacked.problems]
    assert codes == ["git-failed", "git-directory-changed"]
    assert "a-large-file may mix old and new content" in unpacked.not_included
    copy = unpacked.root / "git" / "directory"
    assert (copy / packed.relative_to(repo / ".git")).exists()


def test_compare_a_damaged_repository(repo: Path, home: Path, backups: Backups) -> None:
    key = ("--key", str(backups.key_file))
    here = home / "here"
    git(home, "clone", "-q", str(repo), str(here))
    git(repo, "commit", "-q", "--allow-empty", "-m", "only there")
    write(repo / "a.txt", "stashed\n")
    git(repo, "stash", "push", "-q", "-m", "work")
    broken_ref(repo)
    before = tree_state(here)

    archive = str(backups.run(repo).archive)
    outcome = backups.outcome("compare", archive, str(here), *key)

    assert outcome.code == 1
    assert "git couldn't use the repository when it was saved" in outcome.out
    missing = outcome.section("Commits that are missing")
    assert missing[0] == "main: 1 commit" and missing[1].endswith(" only there")
    assert "work" in "".join(outcome.section("Stashes"))
    assert "main/new.txt: missing" in "".join(outcome.section("Private files"))
    assert tree_state(here) == before

    # The Project here fills the gap in the history.
    missing_commit_before_head(repo)
    archive = str(backups.run(repo).archive)
    outcome = backups.outcome("compare", archive, str(here), *key)
    assert outcome.section("Commits that are missing")[0] == "main: 1 commit"

    empty = make_repo(home / "empty", {"other.txt": "other"})
    outcome = backups.outcome("compare", archive, str(empty), *key)
    assert outcome.code == 1
    assert "Commits can't be compared" in outcome.out


def missing_commit_before_head(repo: Path) -> None:
    _object_file(repo, "main~1").unlink()


def _with_git_path(index: Path) -> None:
    """Change the path of a file in an index so that it would be a hook."""
    content = index.read_bytes()[:-20].replace(b"xgit/hooks/", b".git/hooks/")
    index.write_bytes(content + hashlib.sha1(content).digest())


def test_nothing_in_a_damaged_copy_runs_or_leads_elsewhere(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    evil, outside = tmp_path / "evil", tmp_path / "outside"
    write(outside / "keep", "keep")
    program = write(tmp_path / "evil.sh", f"#!/bin/sh\ntouch '{evil}'\ncat\n")
    program.chmod(0o755)
    dot_git = repo / ".git"
    write(repo / "xgit" / "hooks" / "post-checkout", "#!/bin/sh\n")
    git(repo, "add", "xgit")
    _with_git_path(dot_git / "index")
    module = tmp_path / "module.git"
    git(tmp_path, "init", "-q", "--bare", str(module))
    settings = "".join(
        f"[{section}]\n\t{name} = {program}\n"
        for section, name in (
            ("core", "fsmonitor"),
            ("core", "sshCommand"),
            ('filter "evil"', "smudge"),
            ('filter "evil"', "clean"),
            ("include", "path"),
        )
    )
    for config in (dot_git / "config", module / "config"):
        config.write_text(config.read_text() + settings)
    write(dot_git / "info" / "attributes", "* filter=evil\n")
    write(dot_git / "hooks" / "post-checkout", f"#!/bin/sh\ntouch '{evil}'\n")
    write(dot_git / "refs" / "heads" / "bad..name", "0" * 40 + "\n")
    write(dot_git / "refs" / "heads" / "elsewhere", "ref: ../../outside\n")
    broken_ref(repo)
    backups.without_encryption()
    forgery = Forgery(backups.run(repo).archive)
    copy = "git/directory"
    for name, content in (
        ("commondir", str(outside)),
        ("gitdir", str(outside)),
        ("objects/info/alternates", str(outside)),
        ("objects/info/http-alternates", "http://example.com"),
        ("worktrees/x/commondir", str(outside)),
        ("worktrees/x/gitdir", str(outside / ".git")),
        ("config.worktree", settings),
        ("modules/lib/HEAD", (module / "HEAD").read_text()),
        ("modules/lib/config", (module / "config").read_text()),
    ):
        _add_to_copy(forgery, f"{copy}/{name}", content.encode())
    for name in ("refs/notes", "rebase-merge", "MERGE_MSG", "logs/refs/stash"):
        _add_to_copy(forgery, f"{copy}/{name}", b"", target=str(outside))
    archive = forgery.write(tmp_path / "forged.tar.gz")
    evil.unlink(missing_ok=True)
    before = tree_state(outside)

    assert backups.verify(archive).code == 1
    outcome = backups.restore(archive, tmp_path / "new")

    assert outcome.code == 1
    assert not evil.exists()
    assert tree_state(outside) == before
    restored = tmp_path / "new" / "repo"
    files = {str(p.relative_to(restored / ".git")) for p in restored.rglob(".git/**/*")}
    assert "refs/heads" in files
    assert files.isdisjoint(
        {"commondir", "gitdir", "objects/info/alternates", "worktrees/x", "modules"}
        | {"hooks/post-checkout", "info/attributes", "rebase-merge", "MERGE_MSG"}
    )
    assert not any(path.is_symlink() for path in (restored / ".git").rglob("*"))
    git(restored, "status")
    git(restored, "log", "--all")
    git(restored, "checkout", "-q", "--", "a.txt")
    assert not evil.exists()
    assert "core.fsmonitor" not in git(restored, "config", "--local", "--list")
    for text in ("git setting core.fsmonitor", "hook post-checkout"):
        assert text in outcome.out
    aside = tmp_path / "new" / "repo-not-in-effect"
    assert (aside / "hooks" / "post-checkout").exists()
    module = aside / "git-directory" / "modules" / "lib"
    assert (module / "config").exists()
    found = subprocess.run(["git", "status"], cwd=module, capture_output=True)
    assert b"not a git repository" in found.stderr
    assert not evil.exists()


@pytest.mark.parametrize(
    "link",
    [
        "git-crypt", "info", "lfs", "lfs/objects", "logs", "logs/refs", "objects",
        "refs", "refs/heads", "rebase-merge", "worktrees", "worktrees/wt",
    ],
)  # fmt: skip
def test_symlink_in_the_copy_leads_to_another_repository(
    link: str, repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "worktree", "add", "-q", str(home / "wt"), "other")
    missing_head(repo)
    backups.without_encryption()
    forgery = Forgery(backups.run(repo).archive)
    mine = make_repo(tmp_path / "mine", {"a.txt": "a"})
    write(mine / "staged.txt", "staged")
    git(mine, "add", "staged.txt")
    object_name = hashlib.sha256(b"large").hexdigest()
    for name, content in (
        ("MERGE_MSG", "message"),
        ("git-crypt/keys/default", "key"),
        ("info/sparse-checkout", "/*\n"),
        ("rebase-merge/done", "done"),
        (f"lfs/objects/{object_name[:2]}/{object_name[2:4]}/{object_name}", "large"),
    ):
        write(mine / ".git" / name, content)
    # Everything in it is there once more under the name of a worktree.
    shutil.copytree(mine / ".git", tmp_path / "worktrees" / "wt", symlinks=True)
    target = mine / ".git" / link
    if link.startswith("worktrees"):
        target = tmp_path / link
    for entry, _ in forgery.entries:
        if entry.name.startswith(f"git/directory/{link}/"):
            _remove_from_copy(forgery, entry.name)
    _add_to_copy(forgery, f"git/directory/{link}", b"", target=str(target))
    archive = forgery.write(tmp_path / "forged.tar.gz")
    places = mine, tmp_path / "worktrees"
    before = [tree_state(place) for place in places]

    assert backups.verify(archive).code == 1
    outcome = backups.restore(archive, tmp_path / "new")
    compared = backups.outcome("compare", str(archive), str(repo))

    assert (outcome.code, compared.code) == (1, 1)
    assert [tree_state(place) for place in places] == before
    aside = tmp_path / "new" / "repo-not-in-effect" / "git-directory" / link
    assert os.readlink(aside) == str(target)


def _remove_from_copy(forgery: Forgery, path: str) -> None:
    forgery.remove(path)
    copy = forgery.manifest["git_directory_copy"]
    copy["files"] = [item for item in copy["files"] if item["path"] != path]
    forgery.change_manifest(lambda manifest: manifest.update(git_directory_copy=copy))


def _add_to_copy(
    forgery: Forgery, path: str, content: bytes, target: str | None = None
) -> None:
    forgery.remove(path)
    entry = {"path": path, "size": len(target or content), "link_target": target}
    if target is None:
        forgery.add(path, content)
        entry["sha256"] = hashlib.sha256(content).hexdigest()
    else:
        forgery.add(path, type=tarfile.SYMTYPE, linkname=target)
        entry["sha256"] = None
    copy = forgery.manifest["git_directory_copy"]
    copy["files"] = [item for item in copy["files"] if item["path"] != path] + [entry]
    forgery.change_manifest(lambda manifest: manifest.update(git_directory_copy=copy))


@pytest.mark.parametrize("damage", [broken_ref, missing_object, missing_head])
def test_preview_has_the_size_of_the_copy(
    damage: Callable[[Path], None],
    repo: Path,
    tmp_path: Path,
    backups: Backups,
    preview,
) -> None:
    damage(repo)
    document = json.loads(preview(repo, "--json").out)["preview"]

    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")

    copied = unpacked.manifest["git_directory_copy"]["files"]
    (history,) = (layer for layer in document["layers"] if layer["layer"] == "history")
    assert history["size"] == sum(file["size"] for file in copied)
    assert document["history_form"] == "git-directory"


@pytest.mark.parametrize("kind", ["bare", "kept as .bare", "shallow", "sha256"])
def test_other_kinds_of_damaged_repository(
    kind: str, home: Path, tmp_path: Path, backups: Backups, preview
) -> None:
    options = ["--object-format=sha256"] if kind == "sha256" else []
    source = tmp_path / "source"
    git(tmp_path, "init", "-q", *options, str(source))
    write(source / "a.txt", "a")
    git(source, "add", "a.txt")
    for number in range(3):
        git(source, "commit", "-q", "--allow-empty", "-m", str(number))
    repo = home / "repo"
    git_directory = repo / ".git"
    if kind == "bare":
        git_directory = repo
    elif kind == "kept as .bare":
        repo.mkdir()
        git_directory = repo / ".bare"
        write(repo / ".git", "gitdir: ./.bare\n")
    if git_directory == repo / ".git":
        shallow = ["--depth=2"] if kind == "shallow" else []
        git(tmp_path, "clone", "-q", *shallow, source.as_uri(), str(repo))
        checkouts = [repo]
    else:
        git(tmp_path, "clone", "-q", "--bare", str(source), str(git_directory))
        worktree = home / "repo" / "main"
        git(git_directory, "worktree", "add", "-q", str(worktree))
        checkouts = [worktree]
    before = [git(path, "status", "--porcelain=v2", "--branch") for path in checkouts]
    log = git(git_directory, "log", "--format=%s", "HEAD")
    write(git_directory / "refs" / "heads" / "broken", "garbage\n")

    counted, run = preview(repo), backups.run(repo)

    assert (counted.code, run.code) == (1, 1)
    assert backups.verify(run.archive).code == 1
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 1, outcome.err
    new = tmp_path / "new" / "repo"
    restored = [new / path.relative_to(repo) for path in checkouts]
    after = [git(path, "status", "--porcelain=v2", "--branch") for path in restored]
    assert after == before
    assert git(new / git_directory.relative_to(repo), "log", "--format=%s") == log
