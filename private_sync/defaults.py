from __future__ import annotations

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
