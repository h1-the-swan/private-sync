"""`backup --multi-project`: one Archive for each Project under a directory."""

import os
import re
import shutil
import signal
import subprocess
from pathlib import Path

import pytest
from backup_helpers import Backups, Run
from project_helpers import git, make_repo, stand_in_program, tree_state, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


@pytest.fixture
def code(home: Path) -> Path:
    directory = home / "code"
    for name in ("a", "b", "c"):
        make_repo(directory / name, {"a.txt": name})
    return directory


def summary(run: Run) -> dict[str, str]:
    """The state of each Project in the summary, by its path."""
    text = run.out.partition("Projects in ")[2]
    rows = re.findall(r"^  (\S+(?: \S+)?) +(\S+(?: [KMGT]?B)?)  (.*)$", text, re.M)
    return {path.partition(":")[0].partition(",")[0]: state for state, _, path in rows}


def folders(backups: Backups) -> list[str]:
    """The Repo Folders that hold an Archive, once for each, below the Machine."""
    return [
        "/".join(path.relative_to(backups.target).parts[1:-1])
        for path in backups.files()
    ]


def test_each_project_gets_an_archive(
    code: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    git(code / "b", "worktree", "add", "-q", str(code / "b-linked"))
    before = tree_state(code)

    run = backups.run(code, "--multi-project", "--through", "small-private")

    assert (run.code, run.err) == (0, "")
    assert folders(backups) == ["code/a", "code/b", "code/c"]
    assert summary(run) == {"a": "saved", "b": "saved", "c": "saved"}
    details, _, end = run.out.partition("Projects in ")
    assert re.findall("^Project: (.*) \\(", details, re.M) == [
        str(code / name) for name in ("a", "b", "c")
    ]
    assert end.startswith(f"{code}:\n")
    assert re.search(r"^Saved 3 Archives with [\d.]+ KB$", end, re.M)
    assert tree_state(code) == before
    assert backups.leftovers() == []


def test_failures_do_not_stop_the_others(
    code: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(code / "a" / ".private-sync-ignore", "*.env\n")
    write(code / "b" / "secret.txt", "x").chmod(0)
    write(code / "d" / ".git" / "HEAD", "junk")
    from private_sync import cli

    create_backup = cli.create_backup

    def fail_for_c(project, *args, **options):
        if project.root.name == "c":
            raise ZeroDivisionError("no luck with https://me:hunter2@example.com/a")
        return create_backup(project, *args, **options)

    monkeypatch.setattr(cli, "create_backup", fail_for_c)
    make_repo(code / "e", {"a.txt": "e"})

    run = backups.run(code, "--multi-project")

    assert run.code == 2
    assert folders(backups) == ["code/b", "code/d", "code/e"]
    assert summary(run) == {
        "a": "failed",
        "b": "incomplete",
        "c": "failed",
        "d": "incomplete",
        "e": "saved",
    }
    assert "  b: 1 problem\n" in run.out
    assert "c: unexpected ZeroDivisionError: no luck" in run.out
    assert "3 Archives with" in run.out and "2 of them incomplete" in run.out
    assert "Failed: 2" in run.out
    assert "  a: .private-sync-ignore is from an older version" in run.out
    # The whole message is there too, not only its first line.
    assert f"nothing was saved of {code / 'a'}: " in run.err
    assert "never *.env" in run.err
    assert "Traceback" in run.err
    assert "hunter2" not in run.out + run.err


def test_problem_in_one_project_gives_exit_code_1(code: Path, backups: Backups) -> None:
    write(code / "a" / "secret.txt", "x").chmod(0)

    assert backups.run(code, "--multi-project").code == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_directory_that_cannot_be_searched_is_a_note(
    code: Path, backups: Backups
) -> None:
    (code / "closed").mkdir(mode=0)

    run = backups.run(code, "--multi-project")

    assert run.code == 0
    assert "  closed: Permission denied\n" in run.out
    assert summary(run) == {"a": "saved", "b": "saved", "c": "saved"}


def test_maximum_size_is_for_each_project(code: Path, backups: Backups) -> None:
    for name, size in (("a", 60_000), ("b", 60_000), ("c", 200_000)):
        write(code / name / "new.txt", size)

    run = backups.run(code, "--multi-project", "--max-size", "100KB")

    assert run.code == 2
    assert summary(run) == {"a": "saved", "b": "saved", "c": "failed"}


def test_what_affects_every_project_is_reported_once(
    code: Path, tmp_path: Path, backups: Backups
) -> None:
    def fail(*options: str) -> str:
        error = backups.fail(code, "--multi-project", *options)
        assert error.count("private-sync: ") == 1
        return error

    assert "a/b" in fail("--machine", "a/b")
    backups.configure(f'path = "{tmp_path / "missing"}"')
    assert "check that the drive is mounted" in fail()
    backups.configure(f'path = "{backups.target}"', public_key="age1junk")
    assert "public_key" in fail()
    backups.config.unlink()
    assert "there is no config file" in fail()


def test_unusable_directory(code: Path, home: Path, backups: Backups) -> None:
    write(home / "notes" / "a.txt", "a")

    assert "without --multi-project" in backups.fail(code / "a", "--multi-project")
    assert "no git repository" in backups.fail(home / "notes", "--multi-project")


def test_old_archives_are_counted_per_project_and_mentioned(
    code: Path, backups: Backups
) -> None:
    backups.configure(f'path = "{backups.target}"\nkeep = 1')
    assert backups.run(code, "--multi-project").code == 0
    assert backups.run(code / "a").code == 0
    names = {path.name for path in backups.files()}

    run = backups.run(code, "--multi-project")

    assert run.code == 0
    assert folders(backups) == ["code/a", "code/b", "code/c"]
    assert not names & {path.name for path in backups.files()}
    assert re.search(
        r"^  saved +\S+ [KM]?B  a, deleted 1 older Archive$", run.out, re.M
    )
    assert set(summary(run)) == {"a", "b", "c"}


# Projects that would share a Repo Folder.


def test_names_that_differ_only_in_case(home: Path, backups: Backups) -> None:
    for name in ("Code/api", "code/api"):
        make_repo(home / name, {"a.txt": "a"})
    if len(list(home.glob("[Cc]ode"))) == 1:
        pytest.skip("the file system ignores case")

    run = backups.run(home, "--multi-project")

    assert run.code == 0
    assert folders(backups) == ["Code/api", "code/api"]


@pytest.mark.parametrize("first_fails", [False, True])
def test_target_that_ignores_case(
    first_fails: bool, home: Path, backups: Backups
) -> None:
    for name in ("Code/api", "code/api"):
        make_repo(home / name, {"a.txt": "a"})
    if len(list(home.glob("[Cc]ode"))) == 1:
        pytest.skip("the file system ignores case")
    if first_fails:
        write(home / "Code" / "api" / ".private-sync-ignore", "*.env\n")
    # Both names lead to one directory, as on a Target that ignores case.
    (backups.target / "m" / "Code").mkdir(parents=True)
    (backups.target / "m" / "code").symlink_to("Code")

    run = backups.run(home, "--multi-project", "--machine", "m")

    assert run.code == 2
    assert summary(run) == {
        "Code/api": "failed" if first_fails else "saved",
        "code/api": "failed",
    }
    assert f"same directory on the Target as those of {home / 'Code/api'}" in run.err
    assert len(backups.files()) == (0 if first_fails else 1)


def test_two_repositories_with_the_same_main_checkout(
    code: Path, backups: Backups
) -> None:
    git(code, "init", "-q", "--bare", "dotfiles.git")
    git(code / "dotfiles.git", "config", "core.bare", "false")
    git(code / "dotfiles.git", "config", "core.worktree", str(code / "a"))

    run = backups.run(code, "--multi-project")

    assert run.code == 2
    assert folders(backups) == ["code/a", "code/b", "code/c"]
    assert "same directory on the Target" in run.err


# Runs that are stopped.


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP", "SIGINT"])
def test_stopped_in_the_middle_of_a_project(
    name: str, code: Path, tmp_path: Path, backups: Backups, while_copying
) -> None:
    started = tmp_path / "started"
    while_copying(  # For the second Project.
        f"if os.path.exists({str(started)!r}):\n"
        f"        os.kill(os.getppid(), {int(signal.Signals[name])})\n"
        "        time.sleep(20)\n"
        f"    open({str(started)!r}, 'w').close()"
    )

    run = backups.finish(backups.start(code, "--multi-project"))

    assert run.code == 2
    assert folders(backups) == ["code/a"]
    assert summary(run) == {"a": "saved", "b": "stopped", "c": "not started"}
    assert "Saved 1 Archive with" in run.out
    assert "Not done: 2" in run.out
    reason = "Ctrl-C" if name == "SIGINT" else name
    assert f"The run was stopped by {reason}" in run.out
    assert "Traceback" not in run.err
    assert backups.leftovers() == []


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_stopped_when_an_archive_is_complete(
    number: int, code: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    rename = os.rename

    def rename_and_stop(source, destination) -> None:
        rename(source, destination)
        os.kill(os.getpid(), number)

    monkeypatch.setattr(os, "rename", rename_and_stop)

    run = backups.run(code, "--multi-project")

    assert run.code == 2
    assert folders(backups) == ["code/a"]
    assert summary(run) == {"a": "saved", "b": "not started", "c": "not started"}
    reason = "Ctrl-C" if number == signal.SIGINT else "SIGTERM"
    assert f"The run was stopped by {reason}" in run.out
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


def test_stopped_while_a_failure_is_dealt_with(
    code: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = """
        import signal
        if "bundle" in sys.argv:
            os.kill(os.getppid(), signal.SIGTERM)
        os.execv(REAL, sys.argv)
    """
    stand_in_program("git", program, tmp_path, monkeypatch)

    run = backups.run(code, "--multi-project")

    assert run.code == 2
    assert summary(run) == {"a": "stopped", "b": "not started", "c": "not started"}
    assert backups.files() == backups.leftovers() == []


# Other output.


def test_closed_output_does_not_stop_the_run(code: Path, backups: Backups) -> None:
    reader, writer = os.pipe()
    os.close(reader)

    run = backups.finish(backups.start(code, "--multi-project", stdout=writer))

    assert run.code == 0
    assert folders(backups) == ["code/a", "code/b", "code/c"]
    assert re.findall(r"^  saved .*  (\w)$", run.err, re.M) == ["a", "b", "c"]
    assert "Traceback" not in run.err


@pytest.mark.parametrize("command", ["explain", "verify", "restore", "keygen"])
def test_other_commands_do_not_have_the_option(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = {"restore": ["x", "y"], "keygen": ["--output", "x"]}.get(command, ["x"])
    with pytest.raises(SystemExit) as exc_info:
        main([command, *arguments, "--multi-project"])

    assert exc_info.value.code == 2
    assert "unrecognized arguments: --multi-project" in capsys.readouterr().err


def test_help_says_that_the_maximum_size_is_for_each_project() -> None:
    command = ["private_sync", "backup", "--help"]
    out = subprocess.run(
        [os.sys.executable, "-m", *command], capture_output=True, text=True, check=True
    ).stdout
    assert "the limit for each Project" in " ".join(out.split())
