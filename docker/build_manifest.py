"""Check the transform before replacing tiles and put its ID into Valhalla's build config."""

import hashlib
import json
import os
import sys
from pathlib import Path


def verify(folder):
    path = folder / "manifest.json"
    if not path.is_file():
        raise SystemExit("Missing manifest.json. Run overture-valhalla build again.")
    data = json.loads(path.read_text())
    if data.get("format") != 1 or not isinstance(data.get("build_id"), int):
        raise SystemExit("Unsupported build manifest. Run overture-valhalla build again.")
    files = {p.name for p in folder.glob("*.tsv")} | {"way_map.parquet", "skipped.parquet"}
    if files != set(data["files"]):
        raise SystemExit(
            "Build files differ from manifest.json. Run overture-valhalla build again."
        )
    for name in sorted(files):
        digest = hashlib.sha256()
        with (folder / name).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != data["files"][name]:
            raise SystemExit(
                f"{name} differs from manifest.json. Run overture-valhalla build again."
            )
    return data


if __name__ == "__main__":
    folder, config, output = map(Path, sys.argv[1:])
    data = verify(folder)
    settings = json.loads(config.read_text())
    settings["mjolnir"]["dataset_id"] = data["build_id"]
    config.write_text(json.dumps(settings))
    data["versions"]["valhalla"] = os.environ["VALHALLA_VERSION"]
    data["tiles"] = {
        "timezones": bool(settings["mjolnir"]["timezone"]),
        "signs": os.environ.get("SIGNS", "0") == "1",
        "threads": settings["mjolnir"]["concurrency"],
    }
    output.write_text(json.dumps(data, indent=2) + "\n")
