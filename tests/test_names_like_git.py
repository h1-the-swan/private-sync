"""Files whose names some file system takes for `.git`, and other odd names."""

import os
import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups, Outcome
from nested_helpers import commit
from project_helpers import git, make_repo, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

LIKE_GIT = [
    ".GIT",
    ".Git",
    ".git.",
    ".git ",
    ".git:old",
    ".g\u200cit",
    "git~1",
    "GIT~1",
]
# git refuses to track the others, whatever the settings are.
TRACKED = [".git.", ".git ", ".git:old", ".g\u200cit", "git~1", "a\\.git\\config"]
ODD = [
    " lead", "trail ", "new\nline", "\udcff\udcfe", "-dash", "back\\slash", "tab\t",
    "\x7f", 'quote"', "it's", "*", "?", "[a]", "a" * 255, "\u202e", "CON", "x.", "a:b",
    ".gitignore ", "gitmod~1", ".gitx", "HEAD", "objects", "\x1b[2J", "$(id)",
    "e\u0301", "\u00e9", ".private-sync", "manifest.json", "#", "~", "%s", "\r", "main",
]  # fmt: skip
UNPROTECTED = ("-c", "core.protectNTFS=false", "-c", "core.protectHFS=false")


def problems(outcome: Outcome) -> str:
    return "\n".join(outcome.section("Problems (?:that|while)"))


def shown(path: str) -> str:
    return path.replace("\u200c", "\\342\\200\\214")


@pytest.mark.parametrize("is_repository", [True, False])
@pytest.mark.parametrize("name", LIKE_GIT)
@pytest.mark.parametrize("inside", ["{}", "x/{}", "x/{}/deep/file"])
def test_files_on_disk(
    inside: str,
    name: str,
    is_repository: bool,
    home: Path,
    tmp_path: Path,
    backups: Backups,
    preview,
) -> None:
    project = home / "api"
    if is_repository:
        make_repo(project, {"a.txt": "a"})
    path = inside.format(name)
    write(project / path, "mine")
    write(project / "new.txt", "new")

    counted, run = preview(project), backups.run(project)
    verified = backups.verify(run.archive)
    outcome = backups.restore(run.archive, tmp_path / "new")

    # Without private-sync, everything is there.
    unpacked = run.unpack(tmp_path / "unpacked")
    assert (unpacked.root / "main" / path).read_text() == "mine"
    (problem,) = unpacked.problems
    assert problem[0] == "name-like-git"
    assert (counted.code, run.code, verified.code, outcome.code) == (1, 1, 1, 1)
    listed = shown(inside.format(name).partition("/deep")[0])
    for text in (counted.section("Problems"), run.out):
        assert listed in text
    for result in (verified, outcome):
        assert shown(path) in problems(result)
    restored = tmp_path / "new" / "api"
    assert (restored / "new.txt").read_text() == "new"
    assert not (restored / path).exists()


@pytest.mark.parametrize("cut_off", ["unsaved", "small-private"])
def test_text_is_true_whether_or_not_the_archive_has_the_file(
    cut_off: str, home: Path, tmp_path: Path, backups: Backups, preview
) -> None:
    repo = make_repo(home / "api", {"a.txt": "a", ".gitignore": "git~1\n"})
    write(repo / "git~1", "mine")

    counted, run = preview(repo), backups.run(repo, "--through", cut_off)

    unpacked = run.unpack(tmp_path / "unpacked")
    is_saved = cut_off == "small-private"
    assert (unpacked.root / "main" / "git~1").exists() is is_saved
    text = "git~1: `restore` leaves it out, even if the Archive has it, because "
    for output in (counted.out, run.out, unpacked.not_included):
        assert text in output


@pytest.mark.parametrize("name", TRACKED)
def test_tracked_files(name: str, home: Path, tmp_path: Path, backups: Backups) -> None:
    repo = make_repo(home / "api", {"a.txt": "a", "b.txt": "b"})
    write(repo / name, "mine")
    git(repo, *UNPROTECTED, "add", "-A")
    git(repo, *UNPROTECTED, "commit", "-q", "-m", "odd")
    git(repo, "update-index", "--skip-worktree", "b.txt", name)
    write(repo / "staged.txt", "staged")
    git(repo, "add", "staged.txt")

    run = backups.run(repo)
    verified = backups.verify(run.archive)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, verified.code, outcome.code) == (1, 1, 1), outcome.err
    for result in (verified, outcome):
        assert shown(name) in problems(result)
    restored = tmp_path / "new" / "api"
    assert sorted(os.listdir(restored)) == [".git", "a.txt", "b.txt", "staged.txt"]
    # The history has it, and git says that it isn't there.
    assert git(restored, "cat-file", "-p", f"HEAD:{name}") == "mine"
    status = git(restored, "status", "--porcelain", "-z").split("\0")
    assert sorted(filter(None, status)) == ["A  staged.txt", f"D  {name}"]


@pytest.mark.parametrize("name", TRACKED)
def test_staged_and_deleted_files(
    name: str, home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "api", {"a.txt": "a"})
    write(repo / "old" / name, "old")
    git(repo, *UNPROTECTED, "add", "-A")
    git(repo, *UNPROTECTED, "commit", "-q", "-m", "odd")
    git(repo, "rm", "-q", "--cached", f"old/{name}")
    shutil.rmtree(repo / "old")

    # Nothing with such a name is left but in the history.
    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert (run.code, outcome.code) == (0, 0), run.out + outcome.out + outcome.err

    write(repo / name, "staged")
    git(repo, *UNPROTECTED, "add", "-A")
    (repo / name).unlink()
    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "again")

    assert (run.code, outcome.code) == (1, 1)
    assert shown(name) in problems(outcome)
    unpacked = run.unpack(tmp_path / "unpacked")
    copy = tmp_path / "copy.git"
    bundle = unpacked.root / "git" / "history.bundle"
    git(tmp_path, "clone", "-q", "--mirror", str(bundle), str(copy))
    assert "staged" in [
        git(copy, "cat-file", "-p", line.split()[2])
        for ref in git(copy, "for-each-ref", "--format=%(refname)").split()
        for line in git(copy, "ls-tree", "-r", ref).splitlines()
    ]


def test_nested_repository(home: Path, tmp_path: Path, backups: Backups) -> None:
    repo = make_repo(home / "api", {"a.txt": "a"})
    nested = make_repo(repo / "x" / ".Git", {"code.py": "a"})
    commit(nested, "b.txt", "b")
    write(nested / "new.txt", "new")

    run = backups.run(repo)
    verified = backups.verify(run.archive)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, verified.code, outcome.code) == (1, 1, 1), outcome.err
    assert "main/x/.Git/new.txt" in problems(outcome)
    beside = tmp_path / "new" / "repository"
    assert git(beside, "log", "--format=%s") == git(nested, "log", "--format=%s")


def test_restoring_only_such_files(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    write(home / "stuff" / "x" / ".Git" / "f", "mine")
    write(home / "stuff" / "x" / "b.txt", "b")
    archive = backups.run(home / "stuff").archive

    both = backups.restore(
        archive, tmp_path / "new", "--key", str(backups.key_file), "--only", "main/x"
    )
    only = backups.restore(
        archive, tmp_path / "y", "--key", str(backups.key_file), "--only", "main/x/.Git"
    )

    assert both.code == 1
    assert "main/x/.Git/f" in problems(both)
    assert os.listdir(tmp_path / "new" / "main" / "x") == ["b.txt"]
    assert only.code == 2
    assert "main/x/.Git" in only.err


def test_keep_deletes_nothing_for_such_a_backup(home: Path, backups: Backups) -> None:
    backups.configure(f'path = "{backups.target}"\nkeep = 1')
    repo = make_repo(home / "api", {"a.txt": "a"})
    first = backups.run(repo).archive
    write(repo / "git~1", "x")

    assert backups.run(repo).code == 1

    assert first.exists()


@pytest.mark.parametrize("state", ["untracked", "committed", "staged", "changed"])
@pytest.mark.parametrize("as_directory", [False, True])
def test_a_complete_archive_can_be_restored(
    state: str, as_directory: bool, home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "api", {"b.txt": "b"})
    paths = [f"{name}/in/{name}" if as_directory else name for name in ODD]
    for path in paths:
        write(repo / path, f"first {path}".encode(errors="surrogateescape"))
    if state != "untracked":
        git(repo, "add", "-A")
    if state in ("committed", "changed"):
        git(repo, "commit", "-q", "-m", "odd names")
    if state == "changed":
        for path in paths:
            write(repo / path, f"then {path}".encode(errors="surrogateescape"))

    run = backups.run(repo)
    verified = backups.verify(run.archive)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, verified.code) == (0, 0), run.out + verified.out + verified.err
    # A directory with `HEAD` and `objects` in it isn't yet a repository.
    assert outcome.code == 0, outcome.out + outcome.err
    restored = tmp_path / "new" / "api"
    for path in paths:
        assert (restored / path).read_bytes() == (repo / path).read_bytes()
    assert git(restored, "status", "--porcelain", "-z") == git(
        repo, "status", "--porcelain", "-z"
    )
