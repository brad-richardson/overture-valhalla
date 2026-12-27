"""Provenance for a transform. Paths, SQL and connection details stay in the original config."""

import hashlib
import json
import platform
from importlib.metadata import version
from pathlib import Path

from . import records
from .graph import Options


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def runtime() -> dict:
    packages = ("overture-valhalla", "duckdb", "overture-schema-theme-transportation")
    code = hashlib.sha256()
    for module in sorted(Path(__file__).parent.glob("*.py")):
        code.update(module.name.encode())
        code.update(module.read_bytes())
    return {
        "versions": {"python": platform.python_version(), **{p: version(p) for p in packages}},
        "python_source_sha256": code.hexdigest(),
    }


def provenance(config: Path, sources: list[dict], options: Options) -> dict:
    inputs = []
    for source in sources:
        item = {"name": source["name"], "type": source.get("type", "segment")}
        # Queries, URLs and globs may refer to mutable data. Keep the hash of the config
        # and the actual transform outputs in those cases, without claiming a snapshot.
        if "path" in source and "://" not in source["path"]:
            path = config.parent / source["path"]
            if path.is_file():
                item["sha256"] = digest(path)
        inputs.append(item)

    return {
        **runtime(),
        "config_sha256": digest(config),
        "options": options._asdict(),
        "sources": inputs,
    }


def producer(origin: dict) -> dict:
    return {"name": "python", "version": origin["python_source_sha256"]}


def write(out: Path, build_id: int, origin: dict, coverage: dict, verified: dict, workers: list):
    outputs = sorted(out.glob("*.parquet"))
    data = {
        "format": records.FORMAT,
        "routing_rules": records.ROUTING_RULES,
        "workers": workers,
        "build_id": build_id,
        **origin,
        "coverage": coverage,
        "files": {p.name: verified.get(p.name) or digest(p) for p in outputs},
    }
    temp = out / "manifest.json.tmp"
    temp.write_text(json.dumps(data, indent=2) + "\n")
    temp.replace(out / "manifest.json")
