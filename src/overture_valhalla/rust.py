"""Native conversion of a prepared part. Python owns publication and retries."""

import json
import subprocess
import sys
from collections import Counter
from functools import cache
from importlib.metadata import distribution
from pathlib import Path
from typing import NamedTuple

from . import manifest, records
from .graph import Batch

VERSION = "0.1.0"


@cache
def _number_classes() -> dict:
    # Match the interpreter's digit, decimal and alphanumeric classes, including
    # exit suffixes. Send compact ranges once per part instead of a Unicode table.
    decimal, other, alnum = [], [], []
    start = None
    for code in range(sys.maxunicode + 1):
        c = chr(code)
        if c.isdigit():
            (decimal if c.isdecimal() else other).append(c)
        if c.isalnum():
            if start is None:
                start = c
        elif start is not None:
            alnum.append(f"{start}-{chr(code - 1)}")
            start = None
    return {"decimal": "".join(decimal), "other": "".join(other), "alnum": "".join(alnum)}


def executable() -> Path:
    """Locate our own worker via its install record, independent of PATH."""
    package = distribution("overture-valhalla")
    for entry in package.files or ():
        if entry.name == "_ov-worker":
            return Path(package.locate_file(entry)).resolve(strict=True)
    raise FileNotFoundError("Missing Rust converter. Reinstall overture-valhalla.")


class Rust(NamedTuple):
    path: Path
    producer: dict

    @classmethod
    def installed(cls):
        path = executable()
        _number_classes()  # Initialize once before parallel part conversion.
        return cls(path, {"name": "rust", "version": f"{VERSION}+{manifest.digest(path)}"})

    def __call__(self, source, out, part, first_way, first_node, options) -> Batch:
        contract = {
            "protocol": 2,
            "format": records.FORMAT,
            "routing_rules": records.ROUTING_RULES,
            "part": part,
        }
        request = {
            **contract,
            "first_way": first_way,
            "first_node": first_node,
            "options": options._asdict(),
            **_number_classes(),
        }
        result = subprocess.run(
            [self.path, source, out],
            input=json.dumps(request).encode(),
            capture_output=True,
            check=False,
        )
        if result.returncode:
            detail = result.stderr[-512:].decode(errors="replace").strip()
            raise ValueError(f"ov-worker exited {result.returncode} on part {part}: {detail}")
        meta = json.loads(result.stdout)
        expected = {**contract, "version": VERSION}
        if not isinstance(meta, dict) or any(
            type(meta.get(k)) is not type(v) or meta[k] != v for k, v in expected.items()
        ):
            raise ValueError(f"incompatible ov-worker response for part {part}")
        counts, sources = meta.get("counts"), meta.get("sources")
        if (
            not isinstance(counts, dict)
            or set(counts) != {"ways", "size and time limits"}
            or not isinstance(sources, dict)
            or any(type(v) is not int or v < 0 for d in (counts, sources) for v in d.values())
        ):
            raise ValueError(f"invalid ov-worker statistics for part {part}")
        return Batch(counts, Counter(sources))
