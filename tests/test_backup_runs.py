"""Runs that overlap, are killed or are told to stop."""

import os
import shutil
import signal
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, stand_in_program, wait_for, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

MB = 1024 * 1024


@pytest.fixture
def project(home: Path) -> Path:
    repo = make_repo(home / "code" / "api", {"a.txt": "a"})
    write(repo / "large.bin", os.urandom(4 * MB))
    git(repo, "worktree", "add", "-q", str(home / "code" / "linked"))
    return repo


class Paused:
    """Starts backups that wait in the middle of writing until they are released."""

    def __init__(self, directory: Path, backups: Backups) -> None:
        self._ready = directory / "ready"
        self._hold = directory / "hold"
        self._backups = backups
        self._processes: list[subprocess.Popen] = []

    @property
    def action(self) -> str:
        return (
            f"if 'HOLD' in os.environ: open({str(self._ready)!r}, 'w').close()\n"
            "    while os.path.exists(os.environ.get('HOLD', '')): time.sleep(0.01)"
        )

    def start(self, project: Path, *options: str, **popen) -> subprocess.Popen:
        """Returns once the backup waits. Later ones, started otherwise, don't wait."""
        self._ready.unlink(missing_ok=True)
        self._hold.touch()
        environment = {**os.environ, "HOLD": str(self._hold)}
        process = self._backups.start(project, *options, **popen, env=environment)
        self._processes.append(process)
        wait_for(self._ready.exists)
        return process

    def release(self) -> None:
        self._hold.unlink(missing_ok=True)

    def close(self) -> None:
        self.release()
        for process in self._processes:
            process.kill()
            process.communicate()


@pytest.fixture
def paused(tmp_path: Path, while_copying, backups: Backups) -> Iterator[Paused]:
    paused = Paused(tmp_path, backups)
    while_copying(paused.action)
    yield paused
    paused.close()


def kill(process: subprocess.Popen) -> None:
    process.send_signal(signal.SIGKILL)
    process.wait()


def partials(backups: Backups) -> list[Path]:
    return [path for path in backups.files() if path.name.endswith(".partial")]


# Two runs at once.


def test_second_run_on_a_project_is_refused(
    project: Path, home: Path, tmp_path: Path, backups: Backups, paused
) -> None:
    first = paused.start(project)
    (tmp_path / "other").mkdir()
    before = [*backups.files(), *backups.leftovers()]
    settings = f'path = "{backups.target}"\n[targets.other]\n'
    backups.configure(settings + f'path = "{tmp_path / "other"}"')

    for start, *options in [
        (project,),
        (home / "code" / "linked",),
        (project, "--machine", "another"),
        (project, "--to", "other", "--through", "unsaved"),
    ]:
        second = backups.run(start, *options)
        assert second.code == 2
        assert "nothing was saved: another backup of this Project" in second.err
        assert f"kill {first.pid}" in second.err

    assert [*backups.files(), *backups.leftovers()] == before
    paused.release()
    run = backups.finish(first)
    assert (run.code, run.err) == (0, "")
    assert backups.files() == [run.archive]
    assert backups.leftovers() == []
    assert backups.run(project).code == 0


def test_different_projects_can_run_at_once(
    project: Path, home: Path, backups: Backups, paused
) -> None:
    first = paused.start(project)
    inner = write(project / "sub" / "a.txt", "a").parent

    assert backups.run(write(home / "notes" / "a.txt", "a").parent).code == 0
    assert backups.run(inner).code == 0

    paused.release()
    assert backups.finish(first).code == 0


# Runs that were killed.


def test_next_run_cleans_up_after_a_killed_one(
    project: Path, home: Path, tmp_path: Path, backups: Backups, paused
) -> None:
    kill(paused.start(project, "--through", "everything-else"))
    [partial] = partials(backups)
    assert any(path.is_dir() for path in backups.leftovers())
    # None of these are from that run.
    folder = partial.parent
    others = [
        write(folder / f"2-{partial.name}", "not named by private-sync"),
        write(folder / partial.name.replace("api_2", "api_1"), "another user's"),
        write(folder / "sub" / partial.name, "another Project's"),
        write(folder.parents[1] / "desktop" / partial.name, "another Machine's"),
        write(backups.cache / "backup-0123456789abcdef-x" / "file", "another run's"),
        write(backups.cache / "notes.txt", "the user's"),
    ]

    run = backups.run(home / "code" / "linked", "--through", "unsaved")

    assert run.code == 0
    assert not partial.exists()
    assert all(path.exists() for path in others)
    assert len(backups.leftovers()) == 2


@pytest.mark.parametrize("inside", ["cache", "target"])
def test_temporary_files_and_archives_in_one_place(
    inside: str,
    project: Path,
    tmp_path: Path,
    backups: Backups,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = tmp_path / "drive"
    target = cache / "private-sync" / "target"
    if inside == "target":
        target, cache = tmp_path / "drive", tmp_path / "drive" / "cache"
    target.mkdir(parents=True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    backups.configure(f'path = "{target}"')

    run = backups.run(project)

    assert run.code == 2
    assert "XDG_CACHE_HOME" in run.err
    assert not [path for path in target.rglob("*") if path.is_file()]


def test_run_that_fails_early_cleans_up_as_well(
    project: Path, backups: Backups, paused
) -> None:
    kill(paused.start(project))
    assert partials(backups)

    assert backups.run(project, "--max-size", "1B").code == 2

    assert backups.files() == []
    assert backups.leftovers() == []


def test_leftover_on_a_target_that_is_not_mounted_is_kept_in_mind(
    project: Path, tmp_path: Path, backups: Backups, paused
) -> None:
    kill(paused.start(project))
    unmounted = tmp_path / "unmounted"
    backups.target.rename(unmounted)
    backups.target = tmp_path / "other"
    backups.target.mkdir()
    backups.configure(f'path = "{backups.target}"')

    assert backups.run(project).code == 0
    [note] = backups.leftovers()  # Only where to look, without any content.
    assert note.is_file()

    unmounted.rename(tmp_path / "target")
    assert backups.run(project).code == 0
    assert list((tmp_path / "target").rglob("*.partial")) == []
    assert backups.leftovers() == []


def test_target_that_goes_away_during_a_run(
    project: Path, tmp_path: Path, backups: Backups, while_copying
) -> None:
    gone, once = tmp_path / "gone", tmp_path / "once"
    while_copying(
        f"if not os.path.exists({str(once)!r}):\n"
        f"        open({str(once)!r}, 'w').close()\n"
        f"        os.rename({str(backups.target)!r}, {str(gone)!r})"
    )

    run = backups.run(project)

    assert (run.code, run.out) == (2, "")
    gone.rename(backups.target)
    assert [path.suffix for path in backups.files()] == [".partial"]
    run = backups.run(project)
    assert backups.files() == [run.archive]
    assert backups.leftovers() == []


def test_target_that_goes_away_before_writing_is_not_made_again(
    project: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = f"""
        if "bundle" in sys.argv and "create" in sys.argv:
            os.rmdir({str(backups.target)!r})
        os.execv(REAL, sys.argv)
    """
    stand_in_program("git", program, tmp_path, monkeypatch)

    assert "check that the drive is mounted" in backups.fail(project)
    assert not backups.target.exists()


# Signals.


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_run_that_is_told_to_stop_cleans_up(
    name: str, project: Path, backups: Backups, paused
) -> None:
    process = paused.start(project)

    process.send_signal(signal.Signals[name])
    run = backups.finish(process)

    assert (run.code, run.out) == (2, "")
    assert f"nothing was saved: stopped by {name}" in run.err
    assert "Traceback" not in run.err
    assert backups.files() == []
    assert backups.leftovers() == []


def test_signal_during_git_or_planning(
    project: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = """
        import signal
        if "bundle" in sys.argv:
            os.kill(os.getppid(), signal.SIGTERM)
        os.execv(REAL, sys.argv)
    """
    stand_in_program("git", program, tmp_path, monkeypatch)

    assert "stopped by SIGTERM" in backups.fail(project)
    # The handlers are only there during a backup.
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


def test_nohup_is_respected(project: Path, backups: Backups, paused) -> None:
    def ignore() -> None:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)

    process = paused.start(project, preexec_fn=ignore)
    process.send_signal(signal.SIGHUP)
    paused.release()

    assert backups.finish(process).code == 0


def test_signal_once_the_archive_is_complete(
    project: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    rename = os.rename

    def rename_and_stop(source, destination) -> None:
        rename(source, destination)
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(os, "rename", rename_and_stop)

    run = backups.run(project)

    assert run.code == 0
    assert backups.files() == [run.archive]
    assert backups.leftovers() == []
