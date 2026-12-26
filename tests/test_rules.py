import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from project_helpers import make_repo, write

from private_sync.rules import RulesError, parse_rules

# Matching is compared with what `git check-ignore` says about real files.

PATHS = [
    "foo",
    "foobar",
    "Foo",
    "bar/foo",
    "bar/baz/foo",
    "bar/baz/foo.txt",
    "bar.txt",
    "a/b",
    "a/c/b",
    "a/c/d/b",
    "a/c/d/e.log",
    "ab/c",
    "axb",
    "ax/yb",
    "foox/bar",
    "foox/y/bar",
    "data/raw/one.csv",
    "data/two.csv",
    "deep/data/raw/three.csv",
    "deep/build/out.o",
    "build/out.o",
    "build/sub/out.o",
    "doc/build",
    "#hash",
    "!bang",
    "back\\slash",
    "star*name",
    "question?name",
    "[x]",
    "x]",
    "brack[et",
    "a-b",
    "a^b",
    "a!b",
    "a]b",
    "a\\b",
    "a b",
    "trail ",
    "trail",
    "trail  ",
    "tab\t",
    "tab",
    " lead",
    "lead",
    ".hidden",
    ".env.local",
    "caf\u00e9",
    os.fsdecode(b"latin-\xe9"),
    "new\nline",
    "cr\r",
    "cr",
    "a1b",
    "aZb",
    "a_b",
    "link-to-directory",
]

PATTERNS = [
    # Names, at any depth.
    *("foo", "foo/", "b", "b/", "build", "build/", "bar.txt", "nothing", "Foo"),
    # Slashes.
    *("/foo", "/foo/", "bar/foo", "/bar/foo", "bar/foo/", "bar/baz", "bar/baz/"),
    *("baz/foo", "/", "//", "//foo", "foo//", "./foo", "a//b", "/build/", "a/c/d"),
    # Wildcards.
    *("*", "/*", "*/", "/*/", "*.txt", "*.log", "foo*", "*foo", "f*o", "fo?", "???"),
    *("a?b", "a*b", "bar/*", "bar/*/foo", "*/foo", "*/*/foo", "/*/foo", "bar/*.txt"),
    *("data/*.csv", "a/*/b", "*/b", "a*/b", "ax*b", "/ax*yb", "ax?yb", "/a*/yb"),
    # Double stars.
    *("**", "/**", "**/", "**/foo", "/**/foo", "**/bar/foo", "foo/**", "bar/**"),
    *("bar/**/foo", "a/**/b", "a/**/d/b", "**/data/**/*.csv", "**/raw/", "a/***/b"),
    *("**foo", "foo**", "foo**bar", "foo**/bar", "/foo**/bar", "a**b", "a/**b"),
    *("a/c**/b", "**.txt", "bar/**.txt", "**/**/foo", "a/**/**/b", "*/**", "**/*"),
    *("a/b**", "a/c**", "?oox/**/bar", "f?ox**/bar", "a/**\\/b", "bar\\/foo"),
    # Escapes and special first characters.
    *("\\#hash", "\\!bang", "\\foo", "f\\oo", "back\\\\slash", "back\\slash"),
    *("star\\*name", "star*name", "question\\?name", "foo\\", "\\", "\\*", "\\\\"),
    *("*\\", "bar\\", "b\\ar/foo", "bar/\\*"),
    # Character classes.
    *("a[1-9]b", "a[A-Z]b", "a[!a-z]b", "a[^a-z]b", "a[-x]b", "a[x-]b", "a[]]b"),
    *("a[]-]b", "a[!]]b", "a[\\]]b", "a[\\\\]b", "a[\\^]b", "a[x^]b", "a[!^]b"),
    *("a[^!]b", "[[]x]", "[]x]*", "\\[x\\]", "\\[x]", "[x]", "x]", "brack[et"),
    *("brack\\[et", "a[", "a[x", "a[]", "a[!]", "a[z-a]b", "a[1\\-9]b", "a[0-\\9]b"),
    *("a[[:digit:]]b", "a[[:upper:]]b", "a[![:alnum:]]b", "a[[:nope:]]b"),
    *("a[[:digit:]_]b", "a[[:digit]b", "a[[:digit:]", "a[[:]b", "a[[::]]b"),
    *("a[[.]1]b", "a[[:punct:]]b", "a[[:space:]]b", "a[/]b", "a[!x]b", "ax[/]yb"),
    *("ax[!q]yb", "a/[!x]", "[a-c]ar/foo", "a[1-[:alpha:]]b", "a[+--]b", "a[!-~]b"),
    # Spaces, tabs and carriage returns.
    *("trail ", "trail\\ ", "trail\\  ", "trail\\ \\ ", "trail \\ ", "tab\t"),
    *("tab\\\t", "a b", "a\\ b", "\\ lead", "* ", "trail?", "cr\r", "cr\\\r", "cr?"),
    # Names that aren't ASCII are matched byte by byte.
    *("caf\u00e9", "caf?", "caf??", "caf[\u00e9]", "caf*", "latin-*", "latin-?"),
    *(os.fsdecode(b"latin-\xe9"), os.fsdecode(b"latin-[\xe0-\xef]"), "latin-\u00e9"),
    *(".*", ".env*", "new?line", "new*", "?hidden", "link-to-directory/", "link*/"),
]

GIT_NEEDED = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    repo = make_repo(tmp_path_factory.mktemp("matching") / "repo", {})
    for path in PATHS[:-1]:
        write(repo / path, 1)
    write(repo / "foo.d" / "foo" / "inside", 1)
    (repo / "link-to-directory").symlink_to("bar")
    return repo


def _all_paths(repo: Path) -> dict[str, bool]:
    """Every path in a repository, and whether it is a directory."""
    found: dict[str, bool] = {}
    for dirpath, dirnames, filenames in os.walk(repo):
        if ".git" in dirnames:
            dirnames.remove(".git")
        for name in [*dirnames, *filenames]:
            path = Path(dirpath) / name
            is_directory = path.is_dir() and not path.is_symlink()
            found[str(path.relative_to(repo))] = is_directory
    return found


def _ignored_by_git(repo: Path, content: bytes) -> set[str]:
    (repo / ".git" / "info" / "exclude").write_bytes(content)
    proc = subprocess.run(
        ["git", "-C", repo, "check-ignore", "--no-index", "--stdin", "-z"],
        input=b"\0".join(map(os.fsencode, _all_paths(repo))),
        capture_output=True,
    )
    assert proc.returncode in (0, 1), proc.stderr
    return {os.fsdecode(path) for path in proc.stdout.split(b"\0") if path}


def _matched(repo: Path, content: bytes) -> set[str]:
    rules = parse_rules(content)
    return {
        path
        for path, is_directory in _all_paths(repo).items()
        if rules.match(path, is_directory=is_directory) is not None
    }


@pytest.mark.parametrize("pattern", PATTERNS)
def test_pattern_matches_what_git_matches(pattern: str, repo: Path) -> None:
    line = os.fsencode(pattern)

    assert _matched(repo, b"never " + line) == _ignored_by_git(repo, line)


def test_the_paths_tell_patterns_apart(repo: Path) -> None:
    for pattern in ("foo**/bar", "bar/**/foo", "a[[:digit:]]b", "trail\\ ", "foo/"):
        matched = _ignored_by_git(repo, os.fsencode(pattern))
        assert 0 < len(matched) < len(_all_paths(repo)) / 2, pattern


@GIT_NEEDED
@pytest.mark.parametrize(
    "name",
    [
        *("alnum", "alpha", "blank", "cntrl", "digit", "graph", "lower", "print"),
        *("punct", "space", "upper", "xdigit"),
    ],
)
def test_named_character_classes_hold_the_bytes_git_uses(
    name: str, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "repo", {})
    for byte in set(range(1, 256)) - set(b"/"):
        write(repo / os.fsdecode(b"x%c" % byte), 1)
    line = f"x[[:{name}:]]".encode()

    assert _matched(repo, b"never " + line) == _ignored_by_git(repo, line)


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
@pytest.mark.parametrize("last_ending", [True, False])
@pytest.mark.parametrize("start", [b"", b"\xef\xbb\xbf"])
def test_file_is_read_the_way_git_reads_it(
    ending: bytes, last_ending: bool, start: bytes, repo: Path
) -> None:
    lines = [b"foo", b"", b"# *", b"   ", b"build/", b"trail\\ "]
    rules = [
        line if line.strip(b" ")[:1] in (b"", b"#") else b"never " + line
        for line in lines
    ]
    end = ending if last_ending else b""

    matched = _matched(repo, start + ending.join(rules) + end)

    assert matched == _ignored_by_git(repo, start + ending.join(lines) + end)
    assert {"foo", "build", "trail "} <= matched


# Which Rule decides.


def _decided_by(content: str, path: str) -> int | None:
    rule = parse_rules(content.encode()).match(path)
    return rule.line if rule else None


@pytest.mark.parametrize(
    ("content", "path", "line"),
    [
        ("never *.log\nextras a.log\n", "a.log", 2),
        ("extras a.log\nnever *.log\n", "a.log", 2),
        ("never *.log\nextras b.log\n", "a.log", 1),
        ("never *.log\n", "a.txt", None),
        # git would not look below an excluded directory. Rules do.
        ("never data/\nextras data/keep/\n", "data/keep/a", 2),
        ("never data/\nextras data/keep/\n", "data/other/a", 1),
        ("never data/\nextras *.csv\n", "data/x/a.csv", 2),
        ("never data/\nextras data/keep/\nnever *.log\n", "data/keep/a.log", 3),
        # A later Rule for a directory also covers what is below it.
        ("extras data/keep/\nnever data/\n", "data/keep/a", 2),
        ("extras a.csv\nnever data/\n", "data/x/a.csv", 2),
    ],
)
def test_last_matching_rule_wins(content: str, path: str, line: int | None) -> None:
    assert _decided_by(content, path) == line


def test_rule_keeps_its_line_layer_and_pattern() -> None:
    text = "# comment\r\n\r\n  small-private \t my certs/  \r\nnever *.tmp"

    rules = parse_rules(text.encode(), "some source")

    assert [(rule.line, rule.layer, rule.pattern) for rule in rules.rules] == [
        (3, "small-private", "my certs/"),
        (4, None, "*.tmp"),
    ]
    assert rules.text == text
    assert rules.source == "some source"


# A scan skips an Ignored directory only if no Rule can match below it.


@pytest.mark.parametrize(
    ("pattern", "directory", "expected"),
    [
        ("*.pem", "node_modules", True),
        ("certs/", "node_modules/a", True),
        ("/node_modules/a/key.pem", "node_modules", True),
        ("/node_modules/a/key.pem", "node_modules/a", True),
        ("/node_modules/a/key.pem", "node_modules/b", False),
        ("/node_modules/a/key.pem", "node_modules/a/b", False),
        ("/node_modules", "node_modules", False),
        ("/other", "node_modules", False),
        ("other/*.pem", "node_modules", False),
        ("node_*/*/key.pem", "node_modules/any", True),
        ("node_*/*/key.pem", "node_modules/any/more", False),
        ("node_modules/**/key.pem", "node_modules/any/more", True),
        ("node_modules/**/key.pem", "other", False),
        ("node_modules/**", "node_modules/any/more", True),
        ("**/a/key.pem", "node_modules", True),
        ("node_modules\\/key.pem", "node_modules", True),
        ("node_modules/a[", "node_modules", False),
    ],
)
def test_whether_a_rule_may_match_below_a_directory(
    pattern: str, directory: str, expected: bool
) -> None:
    included = parse_rules(f"small-private {pattern}".encode())
    left_out = parse_rules(f"never {pattern}".encode())

    assert included.may_include_below(directory, None) is expected
    assert left_out.may_include_below(directory, None) is False


def test_earlier_rule_cannot_match_below_a_directory_a_later_one_decides() -> None:
    rules = parse_rules(b"never data/\nsmall-private *.pem\nnever node_modules/\n")
    data, _pem, node_modules = rules.rules

    assert rules.may_include_below("data", data)
    assert not rules.may_include_below("node_modules", node_modules)


# Mistakes.


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("history src/", "`history` can't be a destination"),
        ("secrets *.pem", "secrets isn't a Layer"),
        ("*.pem", "*.pem isn't a Layer"),
        ("Never *.pem", "Never isn't a Layer"),
        ("never", "no pattern after `never`"),
        ("extras   ", "no pattern after `extras`"),
        ("never !keep.pem", "`small-private keep.pem`"),
    ],
)
def test_mistake_is_an_error_that_names_the_line(line: str, expected: str) -> None:
    with pytest.raises(RulesError) as caught:
        parse_rules(f"# comment\nnever *.log\n{line}\n".encode())

    assert "line 3: " in str(caught.value)
    assert expected in str(caught.value)


def test_every_mistake_is_named() -> None:
    with pytest.raises(RulesError) as caught:
        parse_rules(b"nope a\nnever b\nhistory c\n\x1b[31m d\n")

    message = str(caught.value)
    assert re.findall(r"line (\d+)", message) == ["1", "3", "4"]
    assert "\x1b" not in message
