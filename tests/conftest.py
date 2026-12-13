import csv
import subprocess
from pathlib import Path

import duckdb
import pytest

# About 111 m per 0.001 degrees at the equator, which keeps test geometry easy to read.
WHEN = {"during": None, "heading": None, "using": None, "recognized": None, "mode": None,
        "vehicle": None}  # fmt: skip


def when(**kw):
    return {**WHEN, **kw}


def deny(between=None, **kw):
    return {"access_type": "denied", "when": when(**kw) if kw else None, "between": between}


def road(id, coords, connectors, **kw):
    """A road with only the required columns, plus whatever is passed in."""
    return {"id": id, "class": kw.pop("cls", "residential"), "coords": coords,
            "connectors": [{"connector_id": c, "at": a} for c, a in connectors], **kw}  # fmt: skip


def point(kind, at, **tags):
    """An infrastructure point. Write `:` in a tag as `__`."""
    return {"kind": kind, "at": at, "tags": {k.replace("__", ":"): v for k, v in tags.items()}}


@pytest.fixture(scope="session")
def image():
    """The tile builder, for the Valhalla version in VALHALLA_VERSION."""
    from overture_valhalla.compare import BUILDER, VERSION

    subprocess.run(
        ["docker", "build", "-q", "-t", BUILDER, "--build-arg", f"VALHALLA_VERSION={VERSION}",
         Path(__file__).parent.parent / "docker"],
        check=True,
    )  # fmt: skip
    return BUILDER


@pytest.fixture
def project(tmp_path):
    """Write rows as GeoParquet sources and a config. Returns (config path, output path)."""
    from overture_valhalla.schema import columns as schema_columns

    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    types = schema_columns()

    def make(side="right", options="", **sources):
        text = f'driving_side = "{side}"\n{options}\n'
        for name, rows in sources.items():
            if rows and "kind" in rows[0]:  # infrastructure points
                con.execute("""CREATE OR REPLACE TABLE t (class VARCHAR, source_tags
                               MAP(VARCHAR, VARCHAR), geometry GEOMETRY)""")
                for r in rows:
                    con.execute(
                        "INSERT INTO t VALUES (?, MAP(?, ?), ST_Point(?, ?))",
                        [r["kind"], [*r["tags"]], [*r["tags"].values()], *r["at"]],
                    )
                con.execute(f"COPY t TO '{tmp_path / name}.parquet'")
                text += f'[[source]]\nname = "{name}"\ntype = "infrastructure"\n'
                text += f'path = "{name}.parquet"\n'
                continue
            cols = [c for c in types if any(c in r for r in rows)]
            if "coords" not in rows[0]:
                columns = ", ".join(f'"{c}" {types[c]}' for c in cols)
                con.execute(f"CREATE OR REPLACE TABLE t ({columns})")
                for r in rows:
                    marks = ", ".join("?" for _ in cols)
                    con.execute(f"INSERT INTO t VALUES ({marks})", [r.get(c) for c in cols])
                con.execute(f"COPY t TO '{tmp_path / name}.parquet'")
                text += f'[[source]]\nname = "{name}"\ntype = "overlay"\n'
                text += f'path = "{name}.parquet"\n'
                continue
            columns = ", ".join(f'"{c}" {types[c]}' for c in cols)
            con.execute(f"CREATE OR REPLACE TABLE t ({columns}, geometry GEOMETRY)")
            for r in rows:
                wkt = "LINESTRING(" + ", ".join(f"{x} {y}" for x, y in r["coords"]) + ")"
                con.execute(
                    f"INSERT INTO t VALUES ({', '.join('?' for _ in cols)}, ST_GeomFromText(?))",
                    [*(r.get(c) for c in cols), wkt],
                )
            con.execute(f"COPY t TO '{tmp_path / name}.parquet'")
            text += f'[[source]]\nname = "{name}"\ntype = "segment"\npath = "{name}.parquet"\n'
        path = tmp_path / "config.toml"
        path.write_text(text)
        return path, tmp_path / "out"

    return make


def tsv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))


def parquet(path):
    cur = duckdb.execute("FROM read_parquet(?)", [str(path)])
    keys = [d[0] for d in cur.description]
    return [dict(zip(keys, r)) for r in cur.fetchall()]
