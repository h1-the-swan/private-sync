"""The command that `compare` prints, the errors of `compare`, and hostile Archives."""

import os
import re
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups, Outcome
from project_helpers import (
    git,
    make_repo,
    stand_in_program,
    tree_state,
    wait_for,
    write,
)

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


@pytest.fixture
def there(home: Path) -> Path:
    return make_repo(home / "there" / "api", {".gitignore": ".env\n", "a.txt": "a"})


@pytest.fixture
def here(home: Path, there: Path) -> Path:
    place = home / "here" / "it's my api"
    place.parent.mkdir()
    git(there, "clone", "-q", str(there), str(place))
    return place


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lets a shell find `private-sync`."""
    path = tmp_path / "bin" / "private-sync"
    write(path, f'#!/bin/sh\nexec {sys.executable} -m private_sync "$@"\n')
    path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")


def compare(backups: Backups, archive: Path, project: Path, *options: str) -> Outcome:
    options = options or ("--key", str(backups.key_file))
    outcome = backups.outcome("compare", str(archive), str(project), *options)
    assert backups.leftovers() == []
    return outcome


def command(outcome: Outcome) -> str:
    match = re.search(
        r"^  private-sync restore .*(?:\n    --.*)*", outcome.out, re.MULTILINE
    )
    assert match, outcome.out
    return match.group(0)


def paste(command: str, directory: Path) -> str:
    result = subprocess.run(
        ["bash", "-c", command], cwd=directory, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


ODD_NAMES = [
    b"-rf", b"with space", b"it's", b'"quoted"', b"$(touch pwned)", b"`touch pwned`",
    b"new\nline", b"tab\t", b"back\\slash", b"\\n'\n", b"!history", b"~", b"#", b"*",
    b"a;b|c&d", b"esc\x1b[31m", b"latin-\xe9", "ümläut-日本".encode(), b" ", b"\r",
    "right\u202eleft".encode(), b"x\n123", b"--only", b"a: b", b"end ",
]  # fmt: skip


def test_the_command_can_be_pasted(
    there: Path, here: Path, tmp_path: Path, backups: Backups, program: None
) -> None:
    root = os.fsencode(there)
    for name in ODD_NAMES:
        with open(os.path.join(root, name), "wb") as file:
            file.write(name)
    write(there / "dir with space" / ".env", "TOKEN=1")
    git(there, "worktree", "add", "-q", "-b", "x", str(there.parent / "x y"))
    write(there.parent / "x y" / "new.txt", "new")
    before = tree_state(here)

    outcome = compare(backups, backups.run(there).archive, here)

    text = command(outcome)
    assert all(line.isprintable() for line in outcome.out.splitlines())
    empty = tmp_path / "elsewhere"
    empty.mkdir()
    paste(text, empty)
    assert list(empty.iterdir()) == []
    new = here.parent / "it's my api-from-archive"
    assert {name: open(os.path.join(os.fsencode(new), b"main", name), "rb").read()
            for name in ODD_NAMES} == {name: name for name in ODD_NAMES}  # fmt: skip
    assert (new / "main" / "dir with space" / ".env").read_text() == "TOKEN=1"
    assert (new / "worktrees" / "x-y" / "new.txt").read_text() == "new"
    count = sum(stat.S_ISREG(mode) for mode, _, _ in tree_state(new).values())
    assert count == len(ODD_NAMES) + 2
    assert tree_state(here) == before

    # That directory is taken now.
    again = command(compare(backups, backups.run(there).archive, here))
    assert "api-from-archive-2" in again


def test_a_directory_in_the_command(
    there: Path, here: Path, backups: Backups, program: None
) -> None:
    for number in range(200):
        write(there / "it's" / f"{number}.txt", str(number))

    outcome = compare(backups, backups.run(there).archive, here)
    paste(command(outcome), here)

    new = here.parent / "it's my api-from-archive"
    assert len(os.listdir(new / "main" / "it's")) == 200


def test_key_and_archive_in_the_command(
    there: Path, here: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(there / "a.txt", "edited")
    archive = backups.run(there).archive
    monkeypatch.chdir(archive.parent)

    outcome = compare(backups, Path(archive.name), here)
    assert f"restore {archive} " in command(outcome)
    assert f"--key {backups.key_file} " in command(outcome)

    # A key from a pipe is gone by then.
    reading, writing = os.pipe()
    os.write(writing, backups.key_file.read_bytes())
    os.close(writing)
    outcome = compare(backups, archive, here, "--key", f"/dev/fd/{reading}")
    os.close(reading)
    assert "--key KEY-FILE " in command(outcome)
    assert "Put your key file for KEY-FILE" in outcome.out

    backups.configure(f'path = "{backups.target}"\nencrypt = false')
    archive = backups.run(there).archive
    outcome = backups.outcome("compare", str(archive), str(here))
    assert "--key" not in command(outcome)


def test_errors(there: Path, here: Path, tmp_path: Path, backups: Backups) -> None:
    archive = backups.run(there).archive
    damaged = tmp_path / "damaged.age"
    damaged.write_bytes(archive.read_bytes()[:-50])
    before = tree_state(here)

    assert "--key FILE" in backups.outcome("compare", str(archive), str(here)).err
    assert compare(backups, damaged, here).code == 2
    outcome = compare(backups, archive, tmp_path / "nothing")
    assert outcome.code == 2
    assert outcome.err.startswith("private-sync: error: not compared: can't read ")
    write(here / ".git" / "refs" / "heads" / "broken", "x")
    outcome = compare(backups, archive, here)
    assert outcome.code == 2
    assert "the git history can't be compared" in outcome.err
    (here / ".git" / "refs" / "heads" / "broken").unlink()
    after = tree_state(here)
    changed = {path for path in before if before[path] != after[path]}
    assert changed <= {str(here / ".git" / "refs" / "heads" / ".")}


def test_a_problem_from_the_backup_gives_exit_code_1(
    there: Path, here: Path, backups: Backups
) -> None:
    git(there, "worktree", "add", "-q", str(there.parent / "gone"))
    shutil.rmtree(there.parent / "gone")

    outcome = compare(backups, backups.run(there).archive, here)

    assert outcome.code == 1
    assert outcome.section("Problems from when it was saved")


def test_the_cache_is_never_in_the_project(
    there: Path, here: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = backups.run(there).archive
    monkeypatch.setenv("XDG_CACHE_HOME", str(here / "cache"))

    outcome = compare(backups, archive, here)

    assert outcome.code == 2
    assert "nothing may be written" in outcome.err
    assert not (here / "cache").exists()


def test_stopping_leaves_nothing(
    there: Path,
    here: Path,
    tmp_path: Path,
    backups: Backups,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = backups.run(there).archive
    ready = tmp_path / "ready"
    stand_in_program(
        "git",
        f"""
        import time
        if "clone" in sys.argv:
            open({str(ready)!r}, "w").close()
            time.sleep(60)
        os.execv(REAL, sys.argv)
        """,
        tmp_path,
        monkeypatch,
    )
    words = ["compare", str(archive), str(here), "--key", str(backups.key_file)]
    process = subprocess.Popen(
        [sys.executable, "-m", "private_sync", *words],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    wait_for(ready.exists)
    process.send_signal(signal.SIGTERM)
    out, err = process.communicate(timeout=30)

    assert (process.returncode, out) == (2, "")
    assert err == "private-sync: error: not compared: stopped by SIGTERM\n"
    assert backups.leftovers() == []


def test_nothing_in_an_archive_runs_or_controls_the_terminal(
    there: Path, here: Path, tmp_path: Path, backups: Backups
) -> None:
    evil = tmp_path / "evil"
    program = write(tmp_path / "evil.sh", f"#!/bin/sh\ntouch '{evil}'\ncat\n")
    program.chmod(0o755)
    escape = "\x1b]0;title\x07"
    git(there, "commit", "-q", "--allow-empty", "-m", f"subject {escape}\r\n\nbody")
    write(there / "a.txt", "stashed")
    git(there, "stash", "push", "-q", "-m", f"stash {escape}")
    write(there / ".gitattributes", "* filter=evil diff=evil\n")
    write(there / "b.txt", "staged")
    git(there, "add", "-A")
    write(there / "b.txt", "edited")
    for key in ("filter.evil.clean", "diff.evil.textconv", "core.fsmonitor"):
        git(there, "config", key, str(program))
    write(there / ".git" / "hooks" / "post-checkout", f"#!/bin/sh\ntouch '{evil}'\n")
    git(there, "config", "log.showSignature", "true")
    git(there, "config", "gpg.program", str(program))
    archive = backups.run(there).archive
    evil.unlink(missing_ok=True)

    outcome = compare(backups, archive, here)

    assert outcome.code == 1  # From the filter, whose files `backup` reports.
    assert "subject \\033]0;title\\007" in outcome.out
    assert "stash \\033]0;title\\007" in outcome.out
    assert all(line.isprintable() for line in outcome.out.splitlines())
    assert not evil.exists()


def test_replaced_objects_and_foreign_paths(
    there: Path, here: Path, tmp_path: Path, backups: Backups
) -> None:
    # git would show the commit here in place of the new one.
    old = git(there, "rev-parse", "HEAD").strip()
    git(there, "commit", "-q", "--allow-empty", "-m", "hidden")
    git(there, "replace", "HEAD", old)
    write(here / "secret.txt", "secret")
    (here / "way").symlink_to("/etc")
    backups.configure(f'path = "{backups.target}"\nencrypt = false')
    forgery = Forgery(backups.run(there).archive)
    forgery.add_file("main/way/hostname", b"x")

    outcome = compare(backups, forgery.write(tmp_path / "forged.tar.gz"), here)

    assert outcome.code == 0
    assert any("hidden" in line for line in outcome.section("Commits that are"))
    lines = outcome.section("Unsaved edits")
    assert [line.partition(" (")[0] for line in lines] == ["main/way/hostname: missing"]
