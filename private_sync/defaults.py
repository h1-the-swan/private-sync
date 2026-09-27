from __future__ import annotations

DEFAULT_IGNORE_FILENAME = ".private-sync-ignore"

# These directory patterns are ignored by default during scanning.
DEFAULT_IGNORE_DIR_PATTERNS: tuple[str, ...] = (
    ".git",
    ".venv*",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".idea",
    ".vscode",
    "dist",
    "build",
)

# These file patterns are ignored by default during scanning.
DEFAULT_IGNORE_FILE_PATTERNS: tuple[str, ...] = (
    ".git",
    "*.pyc",
    "*.pyo",
    "*.pyd",
    "*.so",
    "*.dylib",
    ".DS_Store",
    "Thumbs.db",
    "*.swp",
    "*.swo",
)


def render_default_ignore_template() -> str:
    directory_lines = [f"dir:{pattern}" for pattern in DEFAULT_IGNORE_DIR_PATTERNS]
    file_lines = [f"file:{pattern}" for pattern in DEFAULT_IGNORE_FILE_PATTERNS]
    lines = [
        "# private-sync ignore rules",
        "#",
        "# This file replaces built-in defaults for the current repository.",
        "# Supported forms:",
        "#   dir:<pattern>",
        "#   file:<pattern>",
        "#   <pattern>/     (directory shorthand)",
        "#   <pattern>      (matches both files and directories)",
        "",
        "# Built-in directory defaults:",
        *directory_lines,
        "",
        "# Built-in file defaults:",
        *file_lines,
        "",
    ]
    return "\n".join(lines)
