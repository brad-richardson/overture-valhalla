#!/usr/bin/env python3
"""admins.tsv (from `overture-valhalla build`) -> the admin database Valhalla's tile build reads.

The same tables valhalla_build_admins makes from OSM. admin_access, Valhalla's per-country access
defaults, is left empty: access comes from the data.
"""

import csv
import sqlite3
import sys

csv.field_size_limit(sys.maxsize)
source, target = sys.argv[1:]
con = sqlite3.connect(target)
con.enable_load_extension(True)
con.load_extension("mod_spatialite")
con.execute("SELECT InitSpatialMetaData(1)")
con.execute(
    """CREATE TABLE admins (admin_level INTEGER NOT NULL, iso_code TEXT, parent_admin INTEGER,
       name TEXT NOT NULL, name_en TEXT, drive_on_right INTEGER NULL,
       allow_intersection_names INTEGER NULL, default_language TEXT, supported_languages TEXT)"""
)
con.execute("SELECT AddGeometryColumn('admins', 'geom', 4326, 'MULTIPOLYGON', 2)")
con.execute(
    """CREATE TABLE admin_access (admin_id INTEGER NOT NULL, iso_code TEXT,
       trunk INTEGER DEFAULT NULL, trunk_link INTEGER DEFAULT NULL, track INTEGER DEFAULT NULL,
       footway INTEGER DEFAULT NULL, pedestrian INTEGER DEFAULT NULL,
       bridleway INTEGER DEFAULT NULL, cycleway INTEGER DEFAULT NULL, path INTEGER DEFAULT NULL,
       motorroad INTEGER DEFAULT NULL)"""
)
rowid, parents = {}, {}
with open(source, newline="") as f:
    for row in csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
        cur = con.execute(
            """INSERT INTO admins (admin_level, iso_code, name, name_en, drive_on_right,
               allow_intersection_names, geom)
               VALUES (?, ?, ?, ?, ?, ?, CastToMultiPolygon(GeomFromText(?, 4326)))""",
            (int(row["admin_level"]), row["iso_code"] or None, row["name"] or row["iso_code"],
             row["name_en"] or None, int(row["drive_on_right"]),
             int(row["allow_intersection_names"]), row["wkt"]),
        )  # fmt: skip
        rowid[row["key"]] = cur.lastrowid
        if row["parent"]:
            parents[cur.lastrowid] = row["parent"]
for child, parent in parents.items():
    con.execute("UPDATE admins SET parent_admin = ? WHERE rowid = ?", (rowid.get(parent), child))
con.execute("SELECT CreateSpatialIndex('admins', 'geom')")
con.execute("CREATE INDEX IdxLevel ON admins ('admin_level')")
con.execute("CREATE INDEX IdxDriveOnRight ON admins ('drive_on_right')")
con.execute("CREATE INDEX IdxAllowIntersectionNames ON admins ('allow_intersection_names')")
con.commit()
print(f"admin database: {len(rowid)} areas", file=sys.stderr)
