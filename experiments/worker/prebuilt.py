"""Use an installed experimental binary without a Rust toolchain."""

import shutil
import subprocess
from pathlib import Path


def executable() -> Path:
    worker = shutil.which("ov-worker")
    if not worker:
        raise FileNotFoundError("Install the ov-worker wheel into the active environment first")
    return Path(worker)


def convert_part(plan: Path, part: int, cache: Path) -> None:
    """Convert one prepared partition into a fresh cache entry."""
    subprocess.run([executable(), plan, str(part), cache], check=True)
