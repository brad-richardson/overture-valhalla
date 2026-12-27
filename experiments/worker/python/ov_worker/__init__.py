"""Use the installed experimental binary without a Rust toolchain."""

import subprocess
import sysconfig
from pathlib import Path


def executable() -> Path:
    return Path(sysconfig.get_path("scripts")) / "ov-worker"


def convert_part(plan: Path, part: int, cache: Path) -> None:
    """Convert one prepared partition into a fresh cache entry."""
    subprocess.run([executable(), plan, str(part), cache], check=True)
