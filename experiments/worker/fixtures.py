"""Run existing small conversion fixtures through both implementations."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from benchmark import WORKER, check

from overture_valhalla import checkpoint, loader, manifest

python_worker = loader._flatten_part


def both(part, parts, work, out, options):
    batch = python_worker(part, parts, work, out, options)
    with TemporaryDirectory() as tmp:
        plan, cache, expected = (Path(tmp) / key for key in ("plan", "cache", "expected"))
        plan.mkdir()
        expected.mkdir()
        name = checkpoint.shard(part)
        (plan / name).symlink_to((work / name).resolve())
        checkpoint._seal(
            plan,
            {
                "format": 2,
                "parts": parts,
                "origin": {**manifest.runtime(), "options": options._asdict()},
                "files": {name: manifest.digest(plan / name)},
            },
        )
        # A normal local build does not keep a part receipt. Recreate it in isolation.
        meta = checkpoint._open(plan)
        for path in out.glob(f"*.{part:04}.parquet"):
            (expected / path.name).symlink_to(path.resolve())
        checkpoint.save_part(expected, meta, part, batch)
        subprocess.run([WORKER, plan, str(part), cache], check=True)
        actual = cache / f"{part:04}"
        checkpoint.read_part(actual, meta, part)
        check(expected, actual)
    return batch


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parents[2])
    loader._flatten_part = both
    # Keep the patched function in this interpreter for multipart cases.
    loader._run = lambda job, pending: [job(part) for part in pending]
    sys.exit(pytest.main(["-m", "not docker", *sys.argv[1:]]))
