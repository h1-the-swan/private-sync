"""What a command does if something fails that nobody expected."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import write

from private_sync import cli

pytestmark = pytest.mark.skipif(shutil.which("age") is None, reason="age not installed")


@pytest.fixture
def commands(home: Path, tmp_path: Path, backups: Backups) -> dict[str, list[str]]:
    """A command line for each command, all of which would succeed."""
    project = write(home / "api" / "a.txt", "a").parent
    archive = str(backups.run(project).archive)
    key = ["--key", str(backups.key_file)]
    new = str(tmp_path / "new")
    return {
        "preview": ["preview", str(project)],
        "preview --multi-project": ["preview", str(home), "--multi-project"],
        "explain": ["explain", str(project / "a.txt"), "--project", str(project)],
        "keygen": ["keygen", "--output", str(tmp_path / "key")],
        "backup": ["backup", str(project), "--to", "usb"],
        "backup --multi-project": ["backup", str(home), "--to", "usb"]
        + ["--multi-project"],
        "verify": ["verify", archive, *key],
        "restore": ["restore", archive, new, *key],
        "restore --only": ["restore", archive, new, *key, "--only", "main/a.txt"],
        "compare": ["compare", archive, str(project), *key],
    }


@pytest.mark.parametrize(
    ("command", "function", "prefix"),
    [
        ("preview", "plan_project", "error: "),
        ("preview --multi-project", "find_projects", "error: "),
        ("explain", "explain_path", "error: "),
        ("keygen", "create_key_file", "error: "),
        ("backup", "create_backup", "error: nothing was saved: "),
        ("backup --multi-project", "find_projects", "error: nothing was saved: "),
        ("verify", "verify_archive", "error: not verified: "),
        ("restore", "restore_archive", "error: nothing was restored: "),
        ("restore --only", "restore_files", "error: nothing was restored: "),
        ("compare", "compare_archive", "error: not compared: "),
        # Once the work is done, a message mustn't say that it isn't.
        ("preview", "render_preview", "error: "),
        ("explain", "render_explanation", "error: "),
        ("keygen", "render_key_pair", "error: can't describe the result: "),
        ("backup", "render_backup", "error: can't describe the result: "),
        ("verify", "render_verification", "error: can't describe the result: "),
        ("restore", "render_restoration", "error: can't describe the result: "),
        ("restore --only", "render_restored_files", "error: can't describe the result"),
        ("compare", "render_comparison", "error: can't describe the result: "),
    ],
)
def test_crash_is_not_taken_for_a_problem(
    command: str,
    function: str,
    prefix: str,
    commands: dict[str, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def crash(*args: object, **options: object) -> None:
        raise OSError("disk\x1b[2J on fire")

    monkeypatch.setattr(cli, function, crash)

    assert cli.main(commands[command]) == 2

    captured = capsys.readouterr()
    last = captured.err.splitlines()[-1]
    assert last.startswith(f"private-sync: {prefix}")
    assert "unexpected OSError: disk" in last
    assert "Traceback" in captured.err
    assert "\x1b" not in captured.err
    assert captured.out == ""


def test_crash_before_a_command_starts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def crash() -> None:
        raise OSError("no name")

    monkeypatch.setattr(cli, "default_machine", crash)

    assert cli.main(["preview", "."]) == 2
    assert "unexpected OSError: no name" in capsys.readouterr().err


@pytest.mark.parametrize(
    "command", ["preview", "explain", "verify", "restore", "compare", "backup"]
)
def test_output_that_goes_nowhere_does_not_change_the_exit_code(
    command: str, commands: dict[str, list[str]]
) -> None:
    for options in ([], ["--json"] if command in ("preview", "explain") else []):
        reading, writing = os.pipe()
        os.close(reading)
        process = subprocess.run(
            [sys.executable, "-m", "private_sync", *commands[command], *options],
            stdout=writing,
            stderr=writing,
        )
        os.close(writing)
        shutil.rmtree(commands["restore"][2], ignore_errors=True)

        assert process.returncode == 0
