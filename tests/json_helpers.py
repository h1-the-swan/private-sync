"""Run commands with `--json`, and check what every document must satisfy."""

import json
import re
from pathlib import Path

import pytest
from json_schema import validate

from private_sync.cli import main

SCHEMA = json.loads(
    (Path(__file__).parents[1] / "schemas/private-sync-output.schema.json").read_text()
)


class JsonRun:
    """The exit code of a run, and the only thing it printed."""

    def __init__(self, code: int, out: str) -> None:
        self.code = code
        self.out = out
        # Fails if there is anything else before or after the document.
        self.document = json.loads(out)
        validate(self.document, SCHEMA)
        # A lone surrogate isn't text, and many JSON parsers reject or replace it.
        assert not re.search(
            "[\ud800-\udfff]", json.dumps(self.document, ensure_ascii=False)
        )
        if self.document["document"] == "previews":
            failed = any(entry["error"] for entry in self.previews["projects"])
            assert failed == (code == 2)
        else:
            assert (self.document["document"] == "error") == (code == 2)

    @property
    def preview(self) -> dict:
        return self.document["preview"]

    @property
    def previews(self) -> dict:
        return self.document["previews"]

    @property
    def explanation(self) -> dict:
        return self.document["explanation"]

    @property
    def error(self) -> dict:
        return self.document["error"]


def run_json(capsys: pytest.CaptureFixture[str], *argv: str | Path) -> JsonRun:
    """Run a command line, which must include `--json`, in this process."""
    capsys.readouterr()
    code = main([str(argument) for argument in argv])
    captured = capsys.readouterr()
    assert captured.err == ""
    return JsonRun(code, captured.out)
