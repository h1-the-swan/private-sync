from collections.abc import Callable
from pathlib import Path

import pytest
from project_helpers import Preview

from private_sync.cli import main


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    # Keep the user's git config (signing, hooks, default branch) out of the tests.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.com")


@pytest.fixture
def preview(capsys: pytest.CaptureFixture[str]) -> Callable[..., Preview]:
    def run(project: Path, *options: str) -> Preview:
        code = main(["preview", str(project), *options])
        captured = capsys.readouterr()
        assert captured.err == ""
        return Preview(code, captured.out)

    return run
