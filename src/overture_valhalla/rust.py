"""Optional native conversion of a prepared part. Python owns publication and retries."""

import json
import subprocess
import sys
from collections import Counter
from functools import cache
from importlib.metadata import version
from pathlib import Path
from typing import NamedTuple

from . import manifest, records
from .graph import Batch

VERSION = "0.1.0"


@cache
def _digits() -> dict:
    # Route numbers use both isdigit and int. Match this interpreter's Unicode
    # tables even when the prebuilt binary targets several Python releases.
    digits = "".join(filter(str.isdigit, map(chr, range(sys.maxunicode + 1))))
    return {
        "decimal": "".join(filter(str.isdecimal, digits)),
        "other": "".join(c for c in digits if not c.isdecimal()),
    }


class Rust(NamedTuple):
    path: Path
    producer: dict

    @classmethod
    def installed(cls):
        from ov_worker import executable

        if version("ov-worker") != VERSION:
            raise ValueError(f"expected ov-worker {VERSION}")
        path = executable()
        return cls(path, {"name": "rust", "version": f"{VERSION}+{manifest.digest(path)}"})

    def __call__(self, source, out, part, first_way, first_node, options) -> Batch:
        contract = {
            "protocol": 1,
            "format": records.FORMAT,
            "routing_rules": records.ROUTING_RULES,
            "part": part,
        }
        request = {
            **contract,
            "first_way": first_way,
            "first_node": first_node,
            "options": options._asdict(),
            **_digits(),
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
