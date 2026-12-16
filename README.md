# overture-valhalla (prototype)

Build routing tiles for an **unmodified** [Valhalla](https://github.com/valhalla/valhalla) from data
that follows the [Overture schema](https://docs.overturemaps.org/schema/). There is no OSM file or
OSM-format conversion involved, and routes can be traced back to Overture segment ids.

It covers car, truck, bus, bicycle and walking routes, and every field of the Overture segment type
that Valhalla has a counterpart for: access rules, size and time limits, turn restrictions, speeds,
names, route numbers, signs, levels and ferries. Traffic signals, stop signs, gates and exit numbers come
from Overture's `infrastructure` points. [Schema coverage](docs/coverage.md) lists them all.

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
    0.04 km  Drive northwest on Massachusetts Avenue/MA 2A.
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

The last part of the output is the Overture segment ids the route uses. Add `--mode bicycle`,
`pedestrian` or `truck` for other routes. Any Valhalla client works on `http://127.0.0.1:8190`.

The first `up` downloads time zone boundaries (120 MB of tiles volume), which rules for certain
times of day need. Use `TIMEZONES=0 docker compose up -d` to do without.

After changing inputs, run `build` again, then `docker compose down` and `up -d`.

To use another Valhalla release, set `VALHALLA_VERSION` for `docker compose up`, with `--build` the first
time. Releases 3.9.0 to 3.9.3 are supported. [The Dockerfile](docker/Dockerfile) says how to add one.

## Input

Column types and allowed values come from Overture's own
[pydantic models](https://github.com/OvertureMaps/schema), and every source is checked against them
before anything is written. Segments need `id`, `class`, `geometry` and `connectors`. Every other column
is optional, and [schema.py](src/overture_valhalla/schema.py) lists what is used. As in Overture,
segments join only where both list the same connector id. Lines that merely cross do not join, because
one may be a bridge.

The config lists one or more sources, each a GeoParquet `path` or a DuckDB `query`. They apply in order:

| `type` | What it has | If an id is already there |
|---|---|---|
| `segment` (default) | whole segments | replaces the segment |
| `overlay` | `id` and any columns except `geometry`, `connectors` and `subtype` | changes only those columns |
| `infrastructure` | points: `class`, `geometry` and preferably `source_tags` | replaces the point on the same spot |
| `division_area` | countries and states: `division_id`, `subtype`, `country`, `geometry`, and `region` for states | replaces the area |
| `division` | `id` and `norms`, for the side traffic keeps to | replaces the division |

In an overlay, an empty value leaves the segment as it is, and an empty list clears the column.

Countries and states from Overture's divisions theme become Valhalla's admin database, which
Valhalla's own build makes from OSM boundaries. Every road then has its country and state codes, and
traffic keeps to the side its country's `division` gives. Valhalla also uses the country for a few
naming rules. It charges for crossing a border only at a border control point, not where areas meet. `driving_side` is used where
divisions don't say. Only areas around the roads are kept. Valhalla's
per-country defaults for who may use which roads are left out, since access comes from the data.

If your columns have other names or another form, say how to get ours with `columns`. Each is the name of
a column or a DuckDB expression:

```toml
[[source]]
name = "my-roads"
path = "roads.parquet"
columns = { id = "road_no", class = "lower(road_type)", names = "{'primary': street}" }
make_connectors = true

[[source]]
name = "closures"
type = "overlay"
path = "closures.parquet"    # id and access_restrictions
```

Roads without `connectors` can have them made with `make_connectors = true`. Each segment gets one at
both ends and wherever it shares a vertex with another segment of the same source, to 7 decimal places.
Lines that cross without a shared vertex stay apart, because one may be a bridge. Where a point lands on
a connector of an earlier source, that connector is used, so your roads join the Overture network
there. The summary counts points that touch an earlier road between its connectors, which do not join.
A made connector's id is the source's name, `@` and its position, such as `my-roads@-71.0589000,42.3601000`,
which is what turn restrictions in that source must use.

Tried on Boston without Overture's connectors, this made 219,791 where Overture has 225,015, and 399 of
400 trips came out the same. The other lost turn restrictions that named Overture's connector ids.

| Setting | |
|---|---|
| `driving_side` | `"right"` or `"left"`. Required. With divisions, used only where they don't say. |
| `cars_on_ferries` | Default `false`, because Overture does not say which ferries take cars. |
| `alternate_names` | Default `false`, as in Valhalla. |
| `infer_roundabouts` | Default `true`. The schema has no way to mark a roundabout, so the build finds them from the shape of the roads. See [gaps](docs/gaps.md#inferred-roundabouts). |

## How it works

Valhalla builds tiles in stages. The first few parse OSM into intermediate files; the rest never
look at OSM again. We write those intermediate files and let Valhalla do everything after.

1. **Validate** (`loader.py`, `schema.py`). Schema errors stop the build before anything is written.
2. **Flatten** (`graph.py`). Cut each segment at its connectors and wherever a rule starts or ends,
   so each piece has uniform attributes. Runs in parallel, 100,000 segments at a time.
3. **Write** (`docker/writer.cc`). Store the pieces using Valhalla's own structs, then run
   `valhalla_build_tiles` from the `constructedges` stage.
4. **Look up** (`lookup.py`). Turn a route's way ids back into segment ids with `way_map.parquet`.

Anything left out is counted in the build output and listed by id in `build/skipped.parquet`.

## Release check

`uv run python checks/release.py` makes 2,000 fixed trips in five cities on the two newest Overture
releases. It reports trips that broke, got slower or took another way, and what changed on the roads
they use: closed, removed, no longer joined, a new speed limit and so on. It needs Docker and takes
about 10 minutes. [GitHub runs it](.github/workflows/release-check.yml) each month, and the run fails
if a release breaks more than 2% of a city's trips by one mode, or slows more than 5%.
[Findings](docs/findings.md#release-check) has the first results.

## Results: Massachusetts, Overture 2026-11-18.0

1,820,160 segments become routing tiles in about a minute and a quarter on a 20-core desktop. Of 400
trips across the state by car, truck, bike and on foot, 386 take the same route in about the same time
as on a Valhalla built from OSM. This suggests the transform loses little. It does not say which data
is better.
[Findings](docs/findings.md) has the other modes, larger areas, and what we learned about the data.
[Gaps](docs/gaps.md) lists what Overture data can't tell a router, and what this build does about each.

## What's next

See the [roadmap](docs/roadmap.md).

## Background

This enters Valhalla at the point proposed in the RFC from Overture's archived
[transportation-routing](https://github.com/OvertureMaps/transportation-routing/tree/main/docs/rfc/01-overture-graph-tiles)
project, as suggested there by a Valhalla maintainer. The code is new.
[docs/reference](docs/reference) has that project's attribute mapping notes.
