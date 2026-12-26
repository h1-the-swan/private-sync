from pathlib import Path

import pytest

from private_sync.cli import main


def _usage_error(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    """Run a command line that must be refused, and return what it printed."""
    with pytest.raises(SystemExit) as exc_info:
        main(argv)
    assert exc_info.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


def test_old_form_names_its_replacement_and_copies_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "notes.txt").write_text("private")

    error = _usage_error([str(source), str(target)], capsys)

    assert "private-sync backup <project> --to <target>" in error
    assert "private-sync preview <project>" in error
    assert list(target.iterdir()) == []


@pytest.mark.parametrize(
    "argv",
    [
        ["source", "target"],
        ["."],
        ["../missing", "target"],
        ["-v", "source", "target"],
        ["--machine", "laptop", "source", "target"],
        ["source", "target", "--machine=laptop"],
    ],
)
def test_old_form_is_recognised_however_it_is_written(
    argv: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "source").mkdir()
    monkeypatch.chdir(tmp_path)

    assert "private-sync backup <project> --to <target>" in _usage_error(argv, capsys)


@pytest.mark.parametrize(
    ("option", "replacements"),
    [
        (["--multi-repo"], ["backup --multi-project"]),
        (["--max-total-mb", "50"], ["backup --through", "--max-size"]),
        (["--max-total-mb=50"], ["backup --through", "--max-size"]),
        (["--max-file-mb", "5"], [".private-sync-rules"]),
        (["--no-size-exclusions"], ["backup --max-size"]),
        (["--print-rsync-command"], ["preview"]),
        (["--human-readable"], ["preview"]),
        (["--summary-json"], ["preview --json", "manifest.json"]),
        (["--init-ignore"], [".private-sync-rules", "preview"]),
    ],
)
def test_removed_option_names_its_replacement(
    option: list[str], replacements: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    error = _usage_error(option, capsys)

    name = option[0].partition("=")[0]
    line = next(line for line in error.splitlines() if line.strip().startswith(name))
    for replacement in replacements:
        assert replacement in line


def test_old_form_with_several_removed_options_explains_each_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    error = _usage_error(
        [str(tmp_path), "/target", "--multi-repo", "--summary-json", "--multi-repo"],
        capsys,
    )

    assert "private-sync backup <project> --to <target>" in error
    assert error.count("--multi-repo ") == 1
    assert error.count("--summary-json ") == 1


def test_unknown_command_is_not_mistaken_for_the_old_form(
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = _usage_error(["no-such-command", "/some/project"], capsys)

    assert "no-such-command" in error
    assert "--to <target>" not in error


def test_no_arguments_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert "COMMAND" in _usage_error([], capsys)


def test_help_lists_only_commands_that_exist(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    words = capsys.readouterr().out.split()
    assert "preview" in words
    for command in (
        "explain",
        "keygen",
        "backup",
        "verify",
        "restore",
        "compare",
    ):
        assert command not in words
