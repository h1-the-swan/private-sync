"""The files of a plan that a backup copies, each with an estimate from a sample."""

from __future__ import annotations

import os
from bisect import bisect_left
from collections.abc import Collection
from dataclasses import dataclass

from private_sync.checkout import CheckoutScan, ScannedFile
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.sampling import Sample, sample_files


@dataclass(frozen=True, slots=True)
class Content:
    """A file to copy. `compressed_size` is an estimate in bytes."""

    file: ScannedFile
    sample: Sample

    @property
    def path(self) -> str:
        return self.file.path

    @property
    def layer(self) -> str:
        return self.file.assignment.layer

    @property
    def size(self) -> int:
        return self.file.facts.size

    @property
    def compressed_size(self) -> int:
        return self.sample.compressed_size


class CheckoutContents:
    """What a backup copies from one Checkout, sorted by path."""

    def __init__(self, scan: CheckoutScan, contents: list[Content]) -> None:
        self.scan = scan
        self.contents = contents
        self._paths = [content.path for content in contents]

    def matching(self, path: str) -> list[Content]:
        """What a Rule for exactly this path matches.

        A path that ends in "/" stands for a directory. One without can be a file, or a
        directory with everything in it.
        """
        found = self._in_directory(path if path.endswith("/") else f"{path}/")
        if not path.endswith("/"):
            index = bisect_left(self._paths, path)
            if self._paths[index : index + 1] == [path]:
                found.insert(0, self.contents[index])
        return found

    def _in_directory(self, path: str) -> list[Content]:
        after = path[:-1] + chr(ord("/") + 1)
        start, end = bisect_left(self._paths, path), bisect_left(self._paths, after)
        return self.contents[start:end]


def estimate_files_size(scans: list[CheckoutScan], layers: Collection[Layer]) -> int:
    """The estimated size in an Archive of the files to copy in some Layers."""
    return sum(
        content.compressed_size
        for checkout in sample_contents(scans, layers)
        for content in checkout.contents
    )


def sample_contents(
    scans: list[CheckoutScan], layers: Collection[Layer] = LAYERS
) -> list[CheckoutContents]:
    """Read parts of every file to copy in some Layers. Returns one entry for each scan,
    in order."""
    names = {layer.name for layer in layers} - {HISTORY.name}
    to_copy = [
        [file for file in scan.files if file.assignment.layer in names]
        for scan in scans
    ]
    samples = iter(
        sample_files(
            [
                (os.path.join(scan.root, file.path), file.facts.size)
                for scan, files in zip(scans, to_copy, strict=True)
                for file in files
            ]
        )
    )
    return [
        CheckoutContents(scan, [Content(file, next(samples)) for file in files])
        for scan, files in zip(scans, to_copy, strict=True)
    ]
