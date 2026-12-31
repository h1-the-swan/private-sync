import tomllib
from pathlib import Path

import pytest

from private_sync import __version__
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


def test_old_form_names_the_config_file_in_use(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))

    error = _usage_error([str(tmp_path), "target"], capsys)

    assert str(tmp_path / "settings" / "private-sync" / "config.toml") in error


def test_version_is_the_one_of_the_package() -> None:
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text())["project"]

    assert project["version"] == __version__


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


def test_help_lists_the_commands(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    words = capsys.readouterr().out.split()
    commands = "preview explain keygen backup verify restore compare".split()
    assert set(commands) <= set(words)


def test_help_of_compare_says_what_a_problem_can_do(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["compare", "--help"])

    text = " ".join(capsys.readouterr().out.split())
    assert "the list may lack something or have too much" in text


@pytest.mark.parametrize(
    "argv",
    [
        ["verify", "a.tar.gz.age", "{key}"],
        ["{key}"],
        ["backup", ".", "--to", "usb", "--through", "{key}"],
        ["verify", "a.tar.gz.age", "--no-such-option={key}"],
    ],
)
def test_key_in_a_usage_error_is_not_shown(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    key = "AGE-SECRET-KEY-PQ-1" + "Q" * 58

    with pytest.raises(SystemExit) as stopped:
        main([argument.replace("{key}", key) for argument in argv])

    assert stopped.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "[key]" in captured.err
    assert "QQQQ" not in captured.err
