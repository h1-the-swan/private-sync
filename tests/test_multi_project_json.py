"""`preview --multi-project --json`: one document for several Projects."""

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from json_helpers import JsonRun, run_json
from project_helpers import git, make_repo, tree_state, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@pytest.fixture
def code(tmp_path: Path) -> Path:
    directory = tmp_path / "code"
    for name in ("b", "a", "deep/c"):
        make_repo(directory / name, {".gitignore": "*.bin\n", "a.txt": "a"})
    return directory


def run_all(capsys: pytest.CaptureFixture[str], directory: Path, *options) -> JsonRun:
    return run_json(capsys, "preview", directory, "--multi-project", "--json", *options)


def test_document_has_the_preview_of_each_project(
    code: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(code / "b", "worktree", "add", "-q", str(code / "0-linked"))
    write(code / "a" / "new.txt", 1000)
    write(code / "b" / "new.txt", 200)
    before = tree_state(code)

    result = run_all(capsys, code)

    assert result.code == 0
    previews = result.previews
    assert previews["directory"] == str(code)
    paths = [str(code / name) for name in ("a", "b", "deep/c")]
    assert [entry["path"] for entry in previews["projects"]] == paths
    for path, entry in zip(paths, previews["projects"], strict=True):
        assert entry["error"] is None
        assert entry["preview"] == run_json(capsys, "preview", path, "--json").preview
    total = previews["total"]
    assert (total["projects"], total["failed"]) == (3, 0)
    assert [entry["cut_off"] for entry in total["cut_offs"]][0] == "unsaved"
    assert total["cut_offs"][0]["size"] == 1200
    assert previews["has_problems"] is False
    assert run_all(capsys, code).out == result.out
    assert tree_state(code) == before


def test_project_that_fails_is_in_the_list(
    code: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(code / "a" / ".private-sync-rules", "nonsense a\n")
    write(code / "b" / ".private-sync-ignore", "*.env\n")

    result = run_all(capsys, code)

    assert result.code == 2
    projects = result.previews["projects"]
    assert [entry["error"] and entry["error"]["code"] for entry in projects] == [
        "rules-invalid",
        "old-ignore-file",
        None,
    ]
    assert [entry["preview"] is None for entry in projects] == [True, True, False]
    assert "never *.env" in projects[1]["error"]["message"]
    assert result.previews["total"]["failed"] == 2


def test_problem_gives_exit_code_1(
    code: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(code / "a" / "nested" / ".git", "gitdir: nowhere")

    result = run_all(capsys, code)

    assert result.code == 1
    assert result.previews["has_problems"] is True


def test_what_is_outside_of_projects(
    code: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for number in range(25):
        write(code / "notes" / f"{number}.txt", 1)
        write(code / "deep" / f"{number:02}.txt", 1)
    write(code / "build" / "a.txt", 1)
    if os.geteuid():
        (code / "closed").mkdir(mode=0)

    result = run_all(capsys, code)

    assert (result.code, result.previews["has_problems"]) == (0, False)
    notes = result.previews["notes"]
    places = [(note["code"], note["path"]) for note in notes["items"]]
    hiding = [("unreadable", "closed")] if os.geteuid() else []
    hiding.append(("not-searched", "build/"))
    # Those come first, so that a long list doesn't hide them.
    assert places[: len(hiding) + 1] == [*hiding, ("outside-projects", "deep/00.txt")]
    assert (len(places), notes["omitted"]["count"]) == (10, 16 + len(hiding))
    more = run_all(capsys, code, "--top", "30").previews["notes"]
    assert more["items"][-1]["path"] == "notes/"


def test_unexpected_exception_in_one_project(
    code: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from private_sync import cli

    plan_project = cli.plan_project

    def fail_for_b(project, **options):
        if project.root.name == "b":
            raise ValueError("no luck with https://me:hunter2@example.com/a")
        return plan_project(project, **options)

    monkeypatch.setattr(cli, "plan_project", fail_for_b)

    assert main(["preview", str(code), "--multi-project", "--json"]) == 2

    captured = capsys.readouterr()
    result = JsonRun(2, captured.out)
    errors = [entry["error"] for entry in result.previews["projects"]]
    assert errors[0] is errors[2] is None
    assert errors[1]["code"] == "internal-error"
    assert "Traceback" in captured.err
    assert "hunter2" not in captured.out + captured.err


def test_error_that_affects_everything(
    code: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch
) -> None:
    (tmp_path / "empty").mkdir()

    def code_of(directory: Path, *options: str) -> str:
        result = run_all(capsys, directory, *options)
        assert result.code == 2
        return result.error["code"]

    assert code_of(tmp_path / "missing") == "path-not-found"
    assert code_of(code / "a" / "a.txt") == "path-unreadable"
    assert code_of(tmp_path / "empty") == "no-projects"
    assert code_of(code / "a") == "directory-is-project"
    assert code_of(code, "--rules", "-") == "usage"
    monkeypatch.setenv("PATH", "")
    assert code_of(code) == "git-not-found"


def test_rules_are_for_a_single_project(
    code: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["preview", str(code), "--multi-project", "--rules", "-"])

    assert exc_info.value.code == 2
    assert "--rules is for one Project" in capsys.readouterr().err


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize("json", [False, True])
def test_stopped(number: int, json: bool, code: Path, tmp_path: Path) -> None:
    # git waits for good in the second Project.
    real, reached = shutil.which("git"), tmp_path / "reached"
    script = (
        f'#!/bin/sh\ncase "$*" in\n*"{code}/b"*rev-list*) '
        f'touch "{reached}"; exec sleep 30;;\nesac\nexec "{real}" "$@"\n'
    )
    program = write(tmp_path / "bin" / "git", script)
    program.chmod(0o755)
    path = f"{program.parent}{os.pathsep}{os.environ['PATH']}"
    command = [sys.executable, "-m", "private_sync", "preview", str(code)]
    pipe = subprocess.PIPE
    with subprocess.Popen(
        [*command, "--multi-project", *(["--json"] if json else [])],
        stdout=pipe,
        stderr=pipe,
        text=True,
        env={**os.environ, "PATH": path},
    ) as process:
        while not reached.exists():
            assert process.poll() is None
        process.send_signal(number)
        out, err = process.communicate(timeout=30)

    assert (process.returncode, err) == (2, "")
    if json:
        assert JsonRun(2, out).error["code"] == "interrupted"
    else:
        assert out.count("Project: ") == 1
        assert "  b: stopped\n" in out
        assert "  deep/c: not started\n" in out
        assert "total of 1 Project\n" in out
        assert "The preview was stopped by" in out
