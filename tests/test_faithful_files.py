"""Tracked files that a checkout would write with other bytes or another mode than they
have in the Project."""

import os
import shutil
import stat
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from project_helpers import git, make_repo, stand_in_program, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

ATTRIBUTES = ".gitattributes"


def add(repo: Path, **files: bytes) -> None:
    for name, content in files.items():
        write(repo / f"{name}.txt", content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more")


def shape(root: Path) -> dict[str, tuple[str, bytes]]:
    """Mode and content of everything outside of git directories."""
    return {
        os.path.relpath(path, root): (stat.filemode(mode), content)
        for path, (mode, _, content) in tree_state(root).items()
        if ".git" not in Path(path).relative_to(root).parts
    }


@pytest.fixture
def repo(home: Path) -> Path:
    return make_repo(home / "code" / "api", {"plain.txt": "a\nb\n", "sub/b.txt": "b\n"})


@pytest.fixture
def round_trip(repo: Path, tmp_path: Path, backups: Backups):
    """Back up and restore, in both ways, and return the paths that have a copy."""

    def run() -> set[str]:
        before = tree_state(repo)
        backup = backups.run(repo)
        assert (backup.code, backup.err) == (0, "")
        assert tree_state(repo) == before
        assert backups.verify(backup.archive).code == 0
        outcome = backups.restore(backup.archive, tmp_path / "new")
        assert outcome.code == 0, outcome.out
        unpacked = backup.unpack(tmp_path / "unpacked")
        by_hand = unpacked.follow_instructions()
        # The commands leave git's config to the user.
        file_mode = git(repo, "config", "core.fileMode").strip()
        git(by_hand, "config", "core.fileMode", file_mode)
        for copy in (tmp_path / "new" / "api", by_hand):
            assert shape(copy) == shape(repo)
            assert git(copy, "status", "--porcelain") == ""
        return {path.removeprefix("main/") for path in unpacked.files}

    return run


# Content.


@pytest.mark.parametrize(
    ("attributes", "content"),
    [
        ("* text=auto", b"one\r\ntwo\r\n"),
        ("* text=auto", b"one\r\ntwo\n"),
        ("* text", b"one\r\ntwo\r\n"),
        ("* eol=lf", b"one\r\ntwo\r\n"),
        ("* ident", b"$Id: mine $\n"),
        ("* crlf=input", b"one\r\ntwo\r\n"),
    ],
)
def test_content_that_git_stores_in_another_form(
    attributes: str, content: bytes, repo: Path, round_trip
) -> None:
    write(repo / ATTRIBUTES, f"{attributes}\n")
    add(repo, other=content, same=b"one\ntwo\n")

    assert round_trip() == {"other.txt"}


@pytest.mark.parametrize("attributes", ["*.txt eol=crlf", "*.txt text eol=crlf"])
def test_content_that_a_checkout_writes_in_another_form(
    attributes: str, repo: Path, round_trip
) -> None:
    write(repo / ATTRIBUTES, f"{attributes}\n")
    add(
        repo,
        plain=b"a\r\nb\r\n",
        usual=b"one\r\ntwo\r\n",
        unix=b"one\ntwo\n",
        mixed=b"one\r\ntwo\n",
        one_line=b"one",
    )

    assert round_trip() == {"unix.txt", "mixed.txt", "sub/b.txt"}


def test_ident_and_other_encodings(repo: Path, round_trip) -> None:
    lines = ["ident.txt ident", "wide*.txt text working-tree-encoding=UTF-16LE"]
    write(repo / ATTRIBUTES, "\n".join(lines) + "\n")
    add(repo, ident=b"$Id$\n", wide="\u00e9a\n".encode("utf-16-le"))

    # A checkout puts the id of the blob into it.
    assert round_trip() == {"ident.txt"}


@pytest.mark.parametrize("setting", ["core.autocrlf=true", "core.eol=crlf"])
def test_settings_of_the_repository(setting: str, repo: Path, round_trip) -> None:
    git(repo, "config", *setting.split("="))
    write(repo / ATTRIBUTES, "* text=auto\n*.bin -text\n")
    write(repo / "a.bin", b"\n")
    add(repo, usual=b"one\r\ntwo\r\n", unix=b"one\ntwo\n")

    # A restore writes what git has, whatever these say.
    assert round_trip() == {"usual.txt"}


def test_settings_and_attributes_of_the_user(
    repo: Path, home: Path, round_trip, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = write(home / "settings", "[core]\n\tautocrlf = true\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(settings))
    add(repo, usual=b"one\r\ntwo\r\n", unix=b"one\ntwo\n")

    # A restore doesn't use the user's settings, so git writes "\n" there.
    assert round_trip() == {"usual.txt"}


def test_changed_attributes(repo: Path, tmp_path: Path, backups: Backups) -> None:
    write(repo / ATTRIBUTES, "*.txt eol=crlf\n")
    add(repo, usual=b"one\r\n")
    write(repo / ATTRIBUTES, "# none\n")

    archive = backups.run(repo).archive
    backups.restore(archive, tmp_path / "new")

    copy = tmp_path / "new" / "api"
    assert shape(copy) == shape(repo)


def test_worktrees_and_nested_repositories(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    linked = repo.parent / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    nested = make_repo(repo / "lib", {})
    write(repo / ".gitignore", "lib/\n")
    for place in (repo, linked, nested):
        write(place / ATTRIBUTES, "* text=auto\n")
        add(place, windows=b"one\r\n")

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 0)
    copied = run.unpack(tmp_path / "unpacked").files
    assert copied.keys() == {
        "main/windows.txt",
        "main/lib/windows.txt",
        "worktrees/linked/windows.txt",
    }
    for name in ("api", "linked"):
        assert shape(tmp_path / "new" / name) == shape(repo.parent / name)


def test_rules_built_in_ignores_and_reasons(repo: Path, explain) -> None:
    write(repo / ATTRIBUTES, "* text=auto\n")
    content = b"one\r\n"
    for name in ("build/a.txt", "never/a.txt", "moved.txt"):
        write(repo / name, content)
    write(repo / ".private-sync-rules", "never never/\nextras moved.txt\n")
    add(repo, large=b"one\r\n" * 400_000)

    def layer(name: str) -> str:
        return explain(repo / name).layer

    assert layer("build/a.txt") == "small-private"
    # The history has it in any case, if not with these bytes.
    assert layer("never/a.txt") == "history"
    assert layer("moved.txt") == "extras"
    assert layer("large.txt") == "everything-else"
    assert layer("plain.txt") == "history"
    reason = explain(repo / "build" / "a.txt").reason
    assert reason.startswith("tracked and unchanged, but a checkout would write")


def test_filters_are_not_run(repo: Path, tmp_path: Path, backups: Backups) -> None:
    trace = tmp_path / "trace"
    git(repo, "config", "filter.x.smudge", f"touch '{trace}'; cat")
    write(repo / ATTRIBUTES, "* filter=x eol=crlf\n")
    add(repo, unix=b"one\n")
    trace.unlink(missing_ok=True)

    assert backups.run(repo).code == 0
    assert not trace.exists()


# Modes.


@pytest.fixture
def forgery(repo: Path, backups: Backups) -> Forgery:
    backups.without_encryption()
    (repo / "plain.txt").chmod(0o600)
    return Forgery(backups.run(repo).archive)


def test_private_files_and_directories_stay_private(repo: Path, round_trip) -> None:
    add(repo, private=b"mine", read_only=b"r", shared=b"s")
    write(repo / "secrets" / "deeper" / "a.txt", "a")
    write(repo / "secrets" / "b.txt", "b")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "secrets")
    (repo / "private.txt").chmod(0o600)
    (repo / "read_only.txt").chmod(0o440)
    (repo / "shared.txt").chmod(0o666)
    (repo / "secrets").chmod(0o700)

    assert round_trip() == set()


def test_executable_files_that_git_does_not_know_of(repo: Path, round_trip) -> None:
    git(repo, "config", "core.fileMode", "false")
    (repo / "plain.txt").chmod(0o755)
    (repo / "sub" / "b.txt").chmod(0o700)

    assert round_trip() == set()


def test_project_in_a_private_directory(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    linked = home / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    for path in (repo, linked):
        path.chmod(0o700)

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")
    by_hand = run.unpack(tmp_path / "unpacked").follow_instructions()

    assert outcome.code == 0
    for copy in (tmp_path / "new" / "api", tmp_path / "new" / "linked", by_hand):
        assert stat.S_IMODE(copy.stat().st_mode) == 0o700


@pytest.mark.parametrize("exists", [True, False])
def test_nobody_can_look_in_before_a_restore_has_set_all_modes(
    exists: bool,
    repo: Path,
    tmp_path: Path,
    backups: Backups,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = backups.run(repo)
    new, modes = tmp_path / "new", tmp_path / "modes"
    if exists:
        new.mkdir(mode=0o755)
    stand_in_program(
        "git",
        f"""
        with open({str(modes)!r}, "a") as file:
            print(oct(os.stat({str(new)!r}).st_mode & 0o777), file=file)
        os.execv(REAL, sys.argv)
        """,
        tmp_path,
        monkeypatch,
    )

    assert backups.restore(run.archive, new).code == 0

    assert set(modes.read_text().split()) == {"0o700"}
    assert stat.S_IMODE(new.stat().st_mode) & 0o755 == 0o755


@pytest.mark.parametrize("umask", [0o077, 0o027, 0o002, 0o022])
def test_repository_made_with_another_umask(
    umask: int, home: Path, tmp_path: Path, backups: Backups
) -> None:
    usual = os.umask(umask)
    try:
        repo = make_repo(home / "api", {"a.txt": "a", "d/run.sh": "#!/bin/sh\n"})
        (repo / "d" / "run.sh").chmod(0o777 & ~umask)
        git(repo, "commit", "-qam", "executable")
        linked = home / "linked"
        git(repo, "worktree", "add", "-q", str(linked))
    finally:
        os.umask(usual)

    run = backups.run(repo)
    unpacked = run.unpack(tmp_path / "unpacked")
    # The usual modes for a repository aren't listed one by one.
    assert not list(unpacked.root.glob("git/**/modes"))

    backups.restore(run.archive, tmp_path / "new")
    by_hand = unpacked.follow_instructions()

    # Nobody gets more than before, or more than usual for the user.
    allowed = 0o777 & ~umask & ~usual
    restored = tmp_path / "new" / "api"
    for copy in (restored, tmp_path / "new" / "linked", by_hand):
        for path in ("a.txt", "d", "d/run.sh", ".git"):
            mode = (copy / path).stat().st_mode & 0o777
            assert mode & 0o077 & ~allowed == 0, (copy, path, oct(mode))
        assert (copy / "d" / "run.sh").stat().st_mode & stat.S_IXUSR
    assert os.umask(usual) == usual


@pytest.mark.parametrize(
    "content",
    [b"0600\0nowhere\0", b"0600\0", b"rwx\0plain.txt\0", b"7777777\0plain.txt\0"],
)
def test_forged_list_of_modes(
    content: bytes, forgery: Forgery, tmp_path: Path, backups: Backups
) -> None:
    forgery.add_git_file("git/main/modes", content)
    archive = forgery.write(tmp_path / "forged")

    assert backups.verify(archive).code == 2
    assert backups.restore(archive, tmp_path / "new").code == 2
    assert not (tmp_path / "new").exists()


def test_list_of_modes_cannot_let_a_file_act_as_the_user(
    forgery: Forgery, tmp_path: Path, backups: Backups
) -> None:
    forgery.add_git_file("git/main/modes", b"6755\0plain.txt\0")

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 0, outcome.err
    mode = (tmp_path / "new" / "api" / "plain.txt").stat().st_mode
    assert not mode & (stat.S_ISUID | stat.S_ISGID)
