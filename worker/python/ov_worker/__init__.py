"""Locate the native converter installed by this distribution."""

from importlib.metadata import distribution
from pathlib import Path


def executable() -> Path:
    """Use the wheel's recorded script path, including in user installations."""
    wheel = distribution("ov-worker")
    for entry in wheel.files or ():
        if entry.name == "ov-worker":
            return Path(wheel.locate_file(entry)).resolve(strict=True)
    raise FileNotFoundError("No ov-worker executable in the installed wheel")
