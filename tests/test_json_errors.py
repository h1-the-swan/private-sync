import io
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from json_helpers import JsonRun, run_json
from project_helpers import make_repo, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@pytest.mark.parametrize(
    ("argv", "code", "message"),
    [
        (["preview", "--json"], "usage", "project"),
        (["--json"], "usage", "COMMAND"),
        (["preview", ".", "--json", "--no-such-option"], "usage", "--no-such-option"),
        (["preview", ".", "--json", "--top", "many"], "usage", "whole number"),
        (["preview", ".", "--json", "--rules"], "usage", "--rules"),
        (["preview", ".", "--js", "--top"], "usage", "--top"),
        (["explain", "--json"], "usage", "path"),
        (["no-such-command", "--json"], "usage", "no-such-command"),
        (["keygen", "--output", "key", "--json"], "usage", "--json"),
        (["preview", "caf\udce9", "x\udcff", "--json"], "usage", "arguments"),
        (["preview", ".", "--json", "--max-file-mb=5"], "old-usage", "Rule"),
        (["./source", "./target", "--json"], "old-usage", "private-sync backup"),
    ],
)
def test_usage_error(
    argv: list[str], code: str, message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    result = run_json(capsys, *argv)

    assert result.code == 2
    assert result.error["code"] == code
    assert message in result.error["message"]


def test_argument_that_only_looks_like_the_option_is_not_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["explain", "--", "--json"]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--json: No such file" in captured.err


def test_path_that_cannot_be_used(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path / "repo", {"file": 1})
    write(tmp_path / "loose.txt", 1)
    locked = tmp_path / "locked"
    locked.mkdir(mode=0)
    nested = make_repo(repo / "nested", {"file": 1})
    (repo / "loop").symlink_to("loop")

    def code_of(*argv: str | Path) -> str:
        result = run_json(capsys, *argv, "--json")
        assert result.code == 2
        return result.error["code"]

    assert code_of("preview", tmp_path / "missing") == "path-not-found"
    assert code_of("preview", repo / "file") == "path-unreadable"
    assert code_of("preview", repo / "loop") == "path-unreadable"
    assert code_of("explain", repo / "missing") == "path-not-found"
    assert code_of("explain", tmp_path / "loose.txt") == "project-not-found"
    outside = ("explain", tmp_path / "loose.txt", "--project", repo)
    assert code_of(*outside) == "path-outside-project"
    in_git_data = ("explain", nested / ".git" / "HEAD", "--project", repo)
    assert code_of(*in_git_data) == "nested-git-data"
    if os.geteuid():
        assert code_of("preview", locked) == "path-unreadable"


def test_rules_that_cannot_be_used(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = make_repo(tmp_path / "repo", {"file": 1})
    rules = repo / ".private-sync-rules"

    def error_of(*argv: str | Path) -> dict:
        return run_json(capsys, *argv, "--json").error

    write(repo / ".private-sync-ignore", "*.env\n")
    for argv in (("preview", repo), ("explain", repo / "file")):
        error = error_of(*argv)
        assert error["code"] == "old-ignore-file"
        assert "never *.env" in error["message"]
    write(rules, "secrets a\nnever b\nhistory c\n")
    for argv in (("preview", repo), ("explain", repo / "file")):
        error = error_of(*argv)
        assert error["code"] == "rules-invalid"
        assert "line 1: secrets isn't a Layer" in error["message"]
        assert "line 3: " in error["message"]
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"never")))
    error = error_of("preview", repo, "--rules", "-")
    assert error["code"] == "rules-invalid"
    assert "standard input" in error["message"]
    missing = error_of("preview", repo, "--rules", tmp_path / "missing")
    assert missing["code"] == "rules-unreadable"
    rules.unlink()
    rules.mkdir()
    assert error_of("preview", repo)["code"] == "rules-unreadable"


def test_key_or_credentials_in_an_error_are_not_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = "AGE-SECRET-KEY-PQ-1" + "Q" * 58
    rules = write(tmp_path / "rules", f"{key}\nhttps://me:hunter2@example.com/a x\n")

    result = run_json(capsys, "preview", tmp_path, "--rules", rules, "--json")

    assert result.error["code"] == "rules-invalid"
    assert "QQQQ" not in result.out
    assert "hunter2" not in result.out
    assert "example.com/a" in result.out


def test_unexpected_exception(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object, **options: object) -> None:
        raise ValueError("no luck with https://me:hunter2@example.com/a")

    monkeypatch.setattr("private_sync.cli.plan_project", fail)

    assert main(["preview", str(tmp_path), "--json"]) == 2

    captured = capsys.readouterr()
    result = JsonRun(2, captured.out)
    assert result.error["code"] == "internal-error"
    assert "ValueError" in result.error["message"]
    assert "Traceback" in captured.err
    assert "hunter2" not in captured.out + captured.err
    with pytest.raises(ValueError):
        main(["preview", str(tmp_path)])


def test_interrupt(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "private_sync", "preview", "--json", "--rules"]
    pipe = subprocess.PIPE
    with subprocess.Popen(
        [*command, "-", str(tmp_path)], stdin=pipe, stdout=pipe, stderr=pipe
    ) as process:
        # It reads the Rules to the end, so it is waiting once it has taken these.
        process.stdin.write(b"# comment\n" * 20_000)
        process.stdin.flush()
        process.send_signal(signal.SIGINT)
        out, err = process.communicate(timeout=30)

    result = JsonRun(process.returncode, out.decode())
    assert result.error["code"] == "interrupted"
    assert err == b""
