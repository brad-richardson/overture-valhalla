"""Check the transform before replacing tiles and put its ID into Valhalla's build config."""

import glob
import hashlib
import json
import os
import sys
from pathlib import Path

PART_TABLES = ("ways", "waynodes", "points", "access", "speeds")
RESOLVED = ("restrictions", "signs")
REPORTS = {"way_map.parquet", "skipped.parquet"}


def verify(folder):
    path = folder / "manifest.json"
    if not path.is_file():
        raise SystemExit("Missing manifest.json. Run overture-valhalla build again.")
    data = json.loads(path.read_text())
    if data.get("format") != 2 or not isinstance(data.get("build_id"), int):
        raise SystemExit("Unsupported build manifest. Run overture-valhalla build again.")
    files = {
        p.name
        for p in folder.glob("*.parquet")
        if p.name in REPORTS
        or p.name == "admins.parquet"
        or (p.name.count(".") > 1 and p.name.split(".")[0] in PART_TABLES + RESOLVED)
    }
    parts = sum(name.startswith("ways.") for name in files)
    expected = REPORTS | {f"{name}.{i:04}.parquet" for i in range(parts) for name in PART_TABLES}
    expected.update(f"{name}.{parts:04}.parquet" for name in RESOLVED)
    if "admins.parquet" in files:
        expected.add("admins.parquet")
    legacy = any(
        path.name == "admins.tsv"
        or (path.name.count(".") > 1 and path.name.split(".")[0] in PART_TABLES + RESOLVED)
        for path in folder.glob("*.tsv")
    )
    if files != expected or files != set(data["files"]) or legacy:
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


def adapt(folder, target, files):
    """Project one verified part at a time into the private interface of writer.cc."""
    import duckdb

    target.mkdir()
    order = {
        "ways": "way_id",
        "waynodes": "way_id, shape_index",
        "points": "ALL",
        "access": "way_id, rule_index",
        "speeds": "way_id, rule_index",
        "signs": "way_id",
        "restrictions": "ALL",
    }
    with duckdb.connect(config={"threads": 1, "temp_directory": str(target / "spill")}) as con:
        for name in sorted(set(files) - REPORTS - {"admins.parquet"}):
            table = name.split(".")[0]
            columns = "* EXCLUDE (rule_index)" if table in ("access", "speeds") else "*"
            con.execute(
                f"""COPY (SELECT {columns} FROM read_parquet(?, hive_partitioning=false)
                          ORDER BY {order[table]})
                    TO ? (FORMAT csv, HEADER, DELIMITER '\t', QUOTE '', ESCAPE '')""",
                [glob.escape(str(folder / name)), str((target / name).with_suffix(".tsv"))],
            )


def record_rejections(rejected, manifest):
    """Keep native losses with the exact tiles, separate from the reusable transform."""
    data = json.loads(manifest.read_text())
    rows = []
    with rejected.open() as stream:
        for line in stream:
            table, way, during = line.rstrip("\n").split("\t")
            rows.append({"table": table, "way_id": int(way), "during": during})
    data["tiles"]["rejected_times"] = rows
    manifest.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1] == "--rejected":
        record_rejections(Path(sys.argv[2]), Path(sys.argv[3]))
        sys.exit(0)
    folder, config, output = map(Path, sys.argv[1:4])
    data = verify(folder)
    if len(sys.argv) == 5:
        adapt(folder, Path(sys.argv[4]), data["files"])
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
