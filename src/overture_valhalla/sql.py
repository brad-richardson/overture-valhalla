"""File arguments for DuckDB."""

import glob
from pathlib import Path


def literal(path: Path) -> str:
    """DuckDB expands globs even in bound file arguments. Escape only literal reads."""
    return glob.escape(str(path))


def quote(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"
