"""`verify` and `restore` that are killed or told to stop."""

import gc
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import make_repo, stand_in_program, wait_for, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


@pytest.fixture
def archive(home: Path, backups: Backups) -> Path:
    return backups.run(make_repo(home / "code" / "api", {"a.txt": "a"})).archive


class Waiting:
    """Starts commands that wait in the middle, with everything unpacked."""

    def __init__(self, directory: Path, backups: Backups) -> None:
        self.ready = directory / "ready"
        self.hold = directory / "hold"
        self._backups = backups
        self.processes: list[subprocess.Popen] = []

    def start(self, command: str, *arguments: Path) -> subprocess.Popen:
        self.ready.unlink(missing_ok=True)
        self.hold.touch()
        words = [command, *map(str, arguments), "--key", str(self._backups.key_file)]
        process = subprocess.Popen(
            [sys.executable, "-m", "private_sync", *words],
            env={**os.environ, "HOLD": str(self.hold)},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.processes.append(process)
        wait_for(self.ready.exists)
        return process


@pytest.fixture
def waiting(
    tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Waiting]:
    waiting = Waiting(tmp_path, backups)
    stand_in_program(
        "git",
        f"""
        import time
        if "clone" in sys.argv and "HOLD" in os.environ:
            open({str(waiting.ready)!r}, "w").close()
            while os.path.exists(os.environ["HOLD"]):
                time.sleep(0.01)
        os.execv(REAL, sys.argv)
        """,
        tmp_path,
        monkeypatch,
    )
    yield waiting
    waiting.hold.unlink(missing_ok=True)
    for process in waiting.processes:
        process.kill()
        process.communicate()


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_told_to_stop(
    name: str, archive: Path, tmp_path: Path, backups: Backups, waiting: Waiting
) -> None:
    for words, message in [
        (("verify", archive), "not verified"),
        (("restore", archive, tmp_path / "new"), "nothing was restored"),
    ]:
        process = waiting.start(*words)
        process.send_signal(signal.Signals[name])
        out, err = process.communicate(timeout=30)

        assert (process.returncode, out) == (2, "")
        assert err == f"private-sync: error: {message}: stopped by {name}\n"
        assert backups.leftovers() == []
        assert not (tmp_path / "new").exists()


def test_signal_once_everything_is_restored(
    archive: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    remove = shutil.rmtree

    def remove_and_stop(path, *args, **kwargs) -> None:
        if Path(path).name == "restore-not-finished":
            os.kill(os.getpid(), signal.SIGTERM)
        remove(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", remove_and_stop)

    assert backups.restore(archive, tmp_path / "new").code == 0
    assert os.listdir(tmp_path / "new") == ["api"]
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


@pytest.mark.parametrize("command", ["verify", "backup"])
def test_what_a_killed_check_left_is_removed(
    command: str, archive: Path, home: Path, backups: Backups, waiting: Waiting
) -> None:
    process = waiting.start("verify", archive)
    process.send_signal(signal.SIGKILL)
    process.wait()
    unpacked = list(backups.cache.rglob("RESTORE.md"))
    assert unpacked
    # One without a lock, and files of someone else.
    write(backups.cache / "run-0123456789abcdef-x" / "a.txt", "a")
    others = ["notes.txt", "run-box", "run-box-2", "run-0123456789abcdef", "running"]
    write(backups.cache / others[0], "mine")
    for name in others[1:]:
        write(backups.cache / name / "a.txt", "mine")

    if command == "verify":
        assert backups.outcome("verify", str(archive), "--key", str(backups.key_file))
    else:
        assert backups.run(home / "code" / "api").code == 0

    left = sorted(path.name for path in backups.cache.iterdir())
    assert left == sorted(others)


def test_files_of_a_running_check_are_left_alone(
    archive: Path, home: Path, backups: Backups, waiting: Waiting
) -> None:
    process = waiting.start("verify", archive)
    before = backups.leftovers()
    assert before

    assert backups.run(home / "code" / "api").code == 0
    outcome = backups.outcome("verify", str(archive), "--key", str(backups.key_file))
    assert outcome.code == 0
    assert sorted(backups.leftovers()) == sorted(before)

    waiting.hold.unlink()
    out, err = process.communicate(timeout=30)
    assert (process.returncode, err) == (0, "")
    assert out == outcome.out
    assert backups.leftovers() == []


def test_garbage_from_before_cannot_swallow_a_signal(
    archive: Path, backups: Backups
) -> None:
    # What a signal handler raises while Python finalizes an object is lost.
    handlers = []

    class Garbage:
        def __init__(self) -> None:
            self.itself = self

        def __del__(self) -> None:
            handlers.append(signal.getsignal(signal.SIGTERM))

    gc.collect()
    gc.disable()
    try:
        Garbage()
        assert backups.verify(archive).code == 0
    finally:
        gc.enable()
    assert handlers == [signal.SIG_DFL]
