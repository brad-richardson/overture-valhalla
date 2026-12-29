"""Check the transform before replacing tiles and put its ID into Valhalla's build config."""

import glob
import hashlib
import json
import os
import sqlite3
import stat
import struct
import sys
from pathlib import Path

PART_TABLES = ("ways", "waynodes", "points", "access", "speeds")
RESOLVED = ("restrictions", "signs")
REPORTS = {"way_map.parquet", "skipped.parquet", "inferences.parquet"}


def verify(folder):
    path = folder / "manifest.json"
    if not path.is_file():
        raise SystemExit("Missing manifest.json. Run overture-valhalla build again.")
    data = json.loads(path.read_text())
    if (
        data.get("format") not in (2, 3, 4)
        or (data["format"] >= 3 and data.get("routing_rules") != 1)
        or not isinstance(data.get("build_id"), int)
    ):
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
    if data["format"] < 4:
        expected.remove("inferences.parquet")
    if data["format"] >= 3 and "way_map.parquet" not in files:
        expected.remove("way_map.parquet")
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


def way_nodes(relation, out):
    """Write bounded, sorted Arrow column buffers to the native writer, one part at a time."""
    import nanoarrow

    names = ["way_id", "shape_index", "node_id", "lon", "lat", "intersection"]
    if relation.columns != names or sys.byteorder != "little":
        raise ValueError("Unexpected waynodes columns or byte order")
    # The private pipe carries a batch length followed by six fixed-width columns.
    # Reuse DuckDB's buffers directly. A zero length closes this part, including empty parts.
    stream = nanoarrow.c_array_stream(relation)
    # Arrow C format codes for int64, int32, int64, double, double, int32.
    if [field.format for field in stream.get_schema().children] != list("lilggi"):
        raise ValueError("Unexpected waynodes types")
    out.write(b"waynodes-v1\n")
    for batch in stream:
        if not batch.length:
            continue
        if batch.null_count or batch.offset or batch.length > 1_048_576:
            raise ValueError("Invalid waynodes batch")
        out.write(struct.pack("<I", batch.length))
        for col in batch.children:
            if col.null_count or col.offset or col.length != batch.length:
                raise ValueError("Invalid or null waynodes column")
            out.write(memoryview(col.view().buffer(1)))
    out.write(struct.pack("<I", 0))
    out.flush()


def adapt(folder, spill, data):
    """Stream the verified parts in the order writer.cc consumes them."""
    import duckdb

    # COPY reopens stdout per part. A regular file would be overwritten each time.
    if not stat.S_ISFIFO(os.fstat(sys.stdout.fileno()).st_mode):
        raise SystemExit("Pipe --stream output directly to overture-valhalla-writer.")
    order = {
        "signs": "way_id",
        "points": "ALL",
        "ways": "way_id",
        "waynodes": "way_id, shape_index",
        "access": "way_id, rule_index",
        "speeds": "way_id, rule_index",
        "restrictions": "ALL",
    }
    # Leave headroom for the concurrent native writer. Larger sorts can spill.
    config = {"threads": 1, "memory_limit": "128MB", "temp_directory": str(spill)}
    with duckdb.connect(config=config) as con:
        # Long queries otherwise print a progress line into the data stream.
        con.execute("SET enable_progress_bar = false")
        for table, keys in order.items():
            names = sorted(
                (name for name in data["files"] if name.startswith(table + ".")),
                key=lambda name: int(name.split(".")[1]),
            )
            columns = "* EXCLUDE (rule_index)" if table in ("access", "speeds") else "*"
            if table == "ways" and data["format"] >= 3:
                # Attribution stays in Parquet. The native writer receives routing fields only.
                columns = "* EXCLUDE (segment_id, source, from_frac, to_frac)"
            print(len(names), flush=True)
            for name in names:
                source = glob.escape(str(folder / name))
                if table == "waynodes":
                    way_nodes(
                        con.sql(
                            f"FROM read_parquet(?, hive_partitioning=false) ORDER BY {keys}",
                            params=[source],
                        ),
                        sys.stdout.buffer,
                    )
                    continue
                con.execute(
                    f"""COPY (SELECT {columns} FROM read_parquet(?, hive_partitioning=false)
                              ORDER BY {keys})
                        TO '/dev/stdout' (FORMAT csv, HEADER, DELIMITER '\t', QUOTE '', ESCAPE '')""",
                    [source],
                )
                # End each part explicitly so a truncated stream cannot finish a table.
                print(flush=True)


def record_rejections(rejected, manifest, folder):
    """Keep one row per native rejection and identify its original segment."""
    import duckdb

    data = json.loads(manifest.read_text())
    rows = []
    with rejected.open() as stream:
        for line in stream:
            table, way, during = line.rstrip("\n").split("\t")
            rows.append({"table": table, "way_id": int(way), "during": during})
    if rows:
        wanted = {row["way_id"] for row in rows}
        with duckdb.connect(config={"threads": 1}) as con:
            # Use the verified input directory, including when the optional export was omitted.
            current = json.loads((folder / "manifest.json").read_text())
            if current["build_id"] != data["build_id"] or current["files"] != data["files"]:
                raise SystemExit("Build folder does not match the tile build.")
            if data["format"] >= 3:
                count = sum(k.startswith("ways.") for k in data["files"])
                path = [glob.escape(str(folder / f"ways.{i:04}.parquet")) for i in range(count)]
            else:
                path = glob.escape(str(folder / "way_map.parquet"))
                ids = con.execute(
                    "SELECT value FROM parquet_kv_metadata(?) WHERE key = 'ov_build_id'", [path]
                ).fetchall()
                if len(ids) != 1 or int(ids[0][0]) != data["build_id"]:
                    raise SystemExit("Way map does not match the tile build.")
            matches = con.execute(
                """SELECT way_id, source, segment_id FROM read_parquet(?, hive_partitioning=false)
                   WHERE way_id IN (SELECT unnest(?::BIGINT[]))""",
                [path, sorted(wanted)],
            ).fetchall()
        by_way = {way: (source, segment) for way, source, segment in matches}
        if len(matches) != len(wanted) or by_way.keys() != wanted:
            raise SystemExit("Expected one segment per rejected way in the way map.")
        for row in rows:
            row["source"], row["segment_id"] = by_way[row["way_id"]]
    data["tiles"]["rejected_times"] = rows
    manifest.write_text(json.dumps(data, indent=2) + "\n")


def timezone_digest(path):
    """Reject an empty or unrelated database before replacing any tiles."""
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    try:
        db = sqlite3.connect(uri, uri=True)
        try:
            if not db.execute(
                "SELECT 1 FROM tz_world WHERE TZID IS NOT NULL AND geom IS NOT NULL LIMIT 1"
            ).fetchone():
                raise SystemExit("Empty time zone database")
        finally:
            db.close()
    except sqlite3.Error as exc:
        raise SystemExit(f"Cannot read time zone database: {exc}") from exc
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


if __name__ == "__main__":
    if sys.argv[1] == "--coverage":
        manifest, report = map(Path, sys.argv[2:])
        data = json.loads(manifest.read_text())
        data["tiles"]["coverage"] = json.loads(report.read_text())
        manifest.write_text(json.dumps(data, indent=2) + "\n")
        sys.exit(0)
    if sys.argv[1] == "--rejected":
        record_rejections(*map(Path, sys.argv[2:]))
        sys.exit(0)
    folder, config, output = map(Path, sys.argv[1:4])
    data = verify(folder)
    settings = json.loads(config.read_text())
    timezone = settings["mjolnir"]["timezone"]
    if timezone:
        digest = timezone_digest(Path(timezone))
    if sys.argv[4:] == ["--stream"]:
        adapt(folder, output.parent / "spill", data)
    elif sys.argv[4:]:
        raise SystemExit("Expected --stream.")
    settings["mjolnir"]["dataset_id"] = data["build_id"]
    config.write_text(json.dumps(settings))
    data["versions"]["valhalla"] = os.environ["VALHALLA_VERSION"]
    data["tiles"] = {
        "timezones": bool(settings["mjolnir"]["timezone"]),
        "signs": os.environ.get("SIGNS", "0") == "1",
        "threads": settings["mjolnir"]["concurrency"],
    }
    if timezone:
        data["tiles"]["timezone_sha256"] = digest
    output.write_text(json.dumps(data, indent=2) + "\n")
