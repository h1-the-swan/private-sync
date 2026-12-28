"""Write sizes, numbers and dates for people, and read a size back."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal


def format_size(size: int) -> str:
    """Bytes in binary units, so 1 KB is 1,024 bytes."""
    if size < 1024:
        return f"{size} B"
    amount = float(size)
    for unit in ("KB", "MB", "GB"):
        amount /= 1024
        if amount < 1024:
            return f"{amount:.1f} {unit}"
    return f"{amount / 1024:.1f} TB"


def parse_size(text: str) -> int:
    """Bytes from a size as `format_size` writes it, such as "1.5 GB" or "500MB".

    The unit is required. Raises ValueError.
    """
    match = re.fullmatch(r"(\d+(?:\.\d+)?) ?([KMGT]?)B", text.strip(), re.I | re.A)
    if match is None:
        raise ValueError(f"{text!r} isn't a size with a unit, such as 500MB or 1.5GB")
    amount, unit = match.groups()
    return int(Decimal(amount) * 1024 ** " KMGT".index(unit.upper() or " "))


def count(number: int, noun: str) -> str:
    """The number with its noun, which gets an "s" unless there is one of it."""
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


def format_date(seconds: int) -> str:
    """The local date of a time in seconds since 1970."""
    return format_time(seconds, "%Y-%m-%d")


def format_time(seconds: int, form: str) -> str:
    try:
        return datetime.fromtimestamp(seconds).strftime(form)
    except (OSError, OverflowError, ValueError):
        return "unknown date"
