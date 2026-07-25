from __future__ import annotations

from pathlib import Path

# Heuristic gzip compression ratios (estimated compressed / original) by file
# extension category. Actual gzip ratios vary by content; these are rough
# planning estimates, not guarantees.
ALREADY_COMPRESSED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".gz",
        ".tgz",
        ".zip",
        ".7z",
        ".bz2",
        ".xz",
        ".zst",
        ".jar",
        ".parquet",
        ".whl",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".mp3",
        ".mp4",
        ".mov",
        ".avi",
        ".mkv",
        ".pdf",
        ".docx",
        ".xlsx",
        ".pptx",
        ".so",
        ".dylib",
        ".dll",
        ".exe",
        ".woff",
        ".woff2",
    }
)
HIGHLY_COMPRESSIBLE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".txt",
        ".csv",
        ".tsv",
        ".json",
        ".log",
        ".md",
        ".rst",
        ".py",
        ".js",
        ".ts",
        ".html",
        ".htm",
        ".xml",
        ".yaml",
        ".yml",
        ".sql",
        ".ipynb",
        ".css",
        ".c",
        ".cpp",
        ".h",
        ".java",
        ".rb",
        ".go",
        ".rs",
        ".sh",
        ".cfg",
        ".ini",
        ".toml",
    }
)
ALREADY_COMPRESSED_RATIO = 0.98
HIGHLY_COMPRESSIBLE_RATIO = 0.3
DEFAULT_COMPRESSION_RATIO = 0.6


def compression_ratio_for(file_path: Path) -> float:
    suffix = file_path.suffix.lower()
    if suffix in ALREADY_COMPRESSED_EXTENSIONS:
        return ALREADY_COMPRESSED_RATIO
    if suffix in HIGHLY_COMPRESSIBLE_EXTENSIONS:
        return HIGHLY_COMPRESSIBLE_RATIO
    return DEFAULT_COMPRESSION_RATIO


def estimate_compressed_bytes(all_files: list[tuple[Path, int]]) -> int:
    return int(
        sum(size * compression_ratio_for(file_path) for file_path, size in all_files)
    )
