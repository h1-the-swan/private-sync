import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import Explanation, Preview, stand_in_program

from private_sync.cli import main

# Acts for `age` while the Archive is written, but not when a key is only tried out. By
# then the pipe is full, and private-sync waits in the middle of the large file.
WHILE_COPYING = """
import fcntl, select, signal, struct, termios, time

def input_is_waiting():
    size, unchanged = 0, 0
    while unchanged < 10:
        time.sleep(0.01)
        before = size
        size = struct.unpack("i", fcntl.ioctl(0, termios.FIONREAD, b"    "))[0]
        unchanged = unchanged + 1 if size and size == before else 0
        if not size and select.select([0], [], [], 0)[0]:
            return False  # The input has ended.
    return True

if "--encrypt" in sys.argv and input_is_waiting():
    {action}
os.execv(REAL, sys.argv)
"""


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    # Keep the user's git config (signing, hooks, default branch) out of the tests.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.com")


@pytest.fixture(autouse=True)
def home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """A home directory that stands in for the user's, with their config and cache."""
    directory = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(directory))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    return directory


@pytest.fixture(scope="session")
def key_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A private key that only the tests use, with its public key in a comment."""
    if shutil.which("age") is None:
        pytest.skip("age not installed")
    path = tmp_path_factory.mktemp("key") / "key.txt"
    subprocess.run(["age-keygen", "-pq", "-o", path], check=True, capture_output=True)
    return path


@pytest.fixture
def backups(
    tmp_path: Path, home: Path, key_file: Path, capsys: pytest.CaptureFixture[str]
) -> Backups:
    """Runs `backup` with a config that has the Target `usb`."""
    return Backups(home, tmp_path / "target", key_file, capsys)


@pytest.fixture
def preview(capsys: pytest.CaptureFixture[str]) -> Callable[..., Preview]:
    def run(project: Path, *options: str) -> Preview:
        code = main(["preview", str(project), *options])
        captured = capsys.readouterr()
        assert captured.err == ""
        return Preview(code, captured.out)

    return run


@pytest.fixture
def explain(capsys: pytest.CaptureFixture[str]) -> Callable[..., Explanation]:
    def run(path: Path, *options: str) -> Explanation:
        code = main(["explain", str(path), *options])
        captured = capsys.readouterr()
        assert captured.err == ""
        return Explanation(code, captured.out)

    return run


@pytest.fixture
def while_copying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], None]:
    """Sets Python code that runs in the middle of writing an Archive.

    That is while the second of several MB of content is read.
    """

    def set_action(action: str) -> None:
        program = WHILE_COPYING.replace("{action}", action)
        stand_in_program("age", program, tmp_path, monkeypatch)

    return set_action
