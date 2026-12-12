# overture-valhalla (prototype)

Build routing tiles for an **unmodified** [Valhalla](https://github.com/valhalla/valhalla) from data
that follows the [Overture schema](https://docs.overturemaps.org/schema/). There is no OSM file or
OSM-format conversion involved, and routes can be traced back to Overture segment ids.

**Car routing only.** See [what is missing](docs/findings.md#not-handled-yet).

## Try it

Needs Docker, [uv](https://docs.astral.sh/uv/) and the [DuckDB CLI](https://duckdb.org/docs/installation/).

```bash
mkdir -p data
duckdb < examples/fetch_boston.sql                       # public Overture roads, 60 MB
uv run overture-valhalla build examples/boston.toml
docker compose up -d                                     # builds tiles, starts stock Valhalla 3.9.3
uv run overture-valhalla route -71.0942 42.3601 -71.0865 42.3625
```

```
0.83 km, 1.7 min
    0.04 km  Drive northwest on Massachusetts Avenue.
    0.50 km  Turn right onto Vassar Street.
    0.28 km  Turn right onto Main Street.
    0.00 km  You have arrived at your destination.
segments
  overture    58caf170-cff2-4bcc-b522-d60685093a4a
  overture    67131190-7a8d-4990-8f09-b911e48bc924
  overture    883ca514-09ac-47ec-aa9b-30d7d1798786
  overture    8d899c78-9bcd-4022-b6d2-753a88d49e93
  overture    ebb46a3d-b908-4078-b189-54f838d97dfc
```

The last part of the output is the Overture segment ids the route uses. Any Valhalla client works on
`http://127.0.0.1:8190`.

After changing inputs, run `build` again, then `docker compose down` and `up -d`.

## Input

Segments need `id`, `class`, `geometry` and `connectors`. Every other column is optional, and what
is used is listed in [schema.py](src/overture_valhalla/schema.py). As in Overture, segments join
only where both list the same connector id. Lines that merely cross do not join, because one may be
a bridge.

The config lists one or more sources, each a GeoParquet `path` or a DuckDB `query`. If sources share
a segment id, the later one wins.

## How it works

Valhalla builds tiles in stages. The first few parse OSM into intermediate files; the rest never
look at OSM again. We write those intermediate files and let Valhalla do everything after.

1. **Validate** (`loader.py`). Schema errors stop the build before anything is written.
2. **Flatten** (`graph.py`). Cut each segment at its connectors and wherever a rule starts or ends,
   so each piece has uniform attributes.
3. **Write** (`docker/writer.cc`). Store the pieces using Valhalla's own structs, then run
   `valhalla_build_tiles` from the `constructedges` stage.
4. **Look up** (`lookup.py`). Turn a route's way ids back into segment ids with `way_map.parquet`.

Anything left out is counted in the build output and listed by id in `build/skipped.parquet`.

## Result: greater Boston, Overture 2026-11-18.0

127,629 road segments. `tests/compare_osm.py` drives 1,000 random trips here and on a Valhalla 3.9.3
built from OSM: all 1,000 route on both, and the median trip time is 0.969 of the OSM one. This
suggests the transform loses little. It does not say which data is better.

## Background

This enters Valhalla at the point proposed in the RFC from Overture's archived
[transportation-routing](https://github.com/OvertureMaps/transportation-routing/tree/main/docs/rfc/01-overture-graph-tiles)
project, as suggested there by a Valhalla maintainer. The code is new.
[docs/reference](docs/reference) has that project's attribute mapping notes.
