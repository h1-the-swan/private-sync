from pathlib import Path

from private_sync.compression_estimate import (
    ALREADY_COMPRESSED_RATIO,
    DEFAULT_COMPRESSION_RATIO,
    HIGHLY_COMPRESSIBLE_RATIO,
    compression_ratio_for,
    estimate_compressed_bytes,
)


def test_compression_ratio_for_already_compressed_extension() -> None:
    assert compression_ratio_for(Path("archive.jar")) == ALREADY_COMPRESSED_RATIO
    assert compression_ratio_for(Path("data.PARQUET")) == ALREADY_COMPRESSED_RATIO


def test_compression_ratio_for_highly_compressible_extension() -> None:
    assert compression_ratio_for(Path("notes.txt")) == HIGHLY_COMPRESSIBLE_RATIO
    assert compression_ratio_for(Path("data.CSV")) == HIGHLY_COMPRESSIBLE_RATIO


def test_compression_ratio_for_unknown_extension() -> None:
    assert compression_ratio_for(Path("blob.dat")) == DEFAULT_COMPRESSION_RATIO
    assert compression_ratio_for(Path("noextension")) == DEFAULT_COMPRESSION_RATIO


def test_estimate_compressed_bytes_sums_weighted_sizes() -> None:
    all_files = [
        (Path("data.txt"), 5 * 1024 * 1024),
        (Path("archive.jar"), 5 * 1024 * 1024),
    ]

    result = estimate_compressed_bytes(all_files)

    expected = int(
        5 * 1024 * 1024 * HIGHLY_COMPRESSIBLE_RATIO
        + 5 * 1024 * 1024 * ALREADY_COMPRESSED_RATIO
    )
    assert result == expected


def test_estimate_compressed_bytes_empty_list() -> None:
    assert estimate_compressed_bytes([]) == 0
