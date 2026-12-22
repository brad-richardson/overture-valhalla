# overture-valhalla (prototype)

Build routing tiles for an **unmodified** [Valhalla](https://github.com/valhalla/valhalla) from data
that follows the [Overture schema](https://docs.overturemaps.org/schema/). There is no OSM file or
OSM-format conversion involved, and routes can be traced back to Overture segment ids.

It covers car, truck, bus, bicycle and walking routes, and every field of the Overture segment type
that Valhalla has a counterpart for: access rules, size and time limits, turn restrictions, speeds,
names, route numbers, signs, levels and ferries. Traffic signals, stop signs, gates and exit numbers come
from Overture's `infrastructure` points. [Schema coverage](docs/coverage.md) lists them all.

[What works and what doesn't yet](docs/what-works.md) says in plain words what to expect.

## Try it

Luxembourg, from nothing to a first route. You need git, Docker with Compose, and
[uv](https://docs.astral.sh/uv/) (it brings its own Python). Allow 4 GB of memory and 4 GB of disk. Everything
runs on x86, and Valhalla's images also come for ARM, where we haven't tried it.

```bash
git clone https://github.com/brad-richardson/overture-valhalla.git
cd overture-valhalla
uv run python examples/fetch.py LU                       # the newest Overture release, about 110 MB
uv run overture-valhalla build data/lu.toml
docker compose up -d                                     # builds tiles, starts stock Valhalla 3.9.3
uv run overture-valhalla route 6.1296 49.6117 6.1339 49.5999 --map route.html
```

```
2.25 km, 2.9 min
    0.06 km  Drive east on Place du Théâtre.
    0.23 km  Turn left onto Côte d'Eich.
    1.97 km  Turn left onto Boulevard Royal.
    0.00 km  Your destination is on the left.
segments
  overture    6e687c59-f45f-4426-98d4-fa1e85df5fa3
  overture    1d3d5cfc-1d9c-4d76-8073-a185fb1141e6
  overture    b215c438-1182-4138-9eb9-98a110829b23
  ...
```

Points are longitude first, then latitude. The last part of the output is the Overture segment ids the route
uses. `--map` also draws the route: open `route.html` in a browser. Add `--mode bicycle`, `pedestrian` or `truck`
for other routes. Any Valhalla client works on `http://127.0.0.1:8190`.

That took us under a minute, plus what the first `up` does once: it compiles our tile writer (1 to 2 minutes) and
downloads Valhalla's image and time zone boundaries (120 MB on disk). Rules for certain times of day need those. Use
`TIMEZONES=0 docker compose up -d` to do without. If `up` fails, `docker compose logs tiles` says why.

### Another area

```bash
uv run python examples/fetch.py AD                                   # a country, by its two-letter code
uv run python examples/fetch.py boston -71.32 42.20 -70.90 42.48     # or a box: west south east north
uv run overture-valhalla build data/boston.toml
docker compose down && docker compose up -d
```

`build` and `up` replace the area that was there. To keep both, give the second its own folder, port and project:

```bash
uv run overture-valhalla build data/boston.toml --out build-boston
LOAD=./build-boston PORT=8191 docker compose -p valhalla-boston up -d
uv run overture-valhalla route -71.0942 42.3601 -71.0865 42.3625 \
  --url http://127.0.0.1:8191 --way-map build-boston/way_map.parquet
```

Overture publishes about once a month and keeps only the last releases online, usually two. `fetch.py` takes the
newest, or the one you name with `--release`, and says which exist if that one is gone. It keeps files it already
has, so delete `data/lu` and run it again to get a newer release.

To remove everything, run `docker compose down -v` and delete the folder.

### Compare with OSM

This makes 400 trips in Luxembourg on Overture's data and on Valhalla's own build from OSM, and lists those that
differ, with links to the roads. It also needs [osmium](https://osmcode.org/osmium-tool/).

```bash
mkdir -p build/osm
curl -L -o build/osm/luxembourg.osm.pbf https://download.geofabrik.de/europe/luxembourg-latest.osm.pbf   # 48 MB
uv run python checks/osm.py luxembourg                   # about 1 minute; report in build/check/
```

[checks/osm.py](checks/osm.py) says how to do the same for the other cities.

### A large area

The commands are the same. What it took on a 20-core, 62 GB machine shared with other work:

| | Luxembourg | Massachusetts | Germany | Lower 48 states |
|---|---|---|---|---|
| Road segments | 0.26 million | 1.87 million | 17.6 million | 61.9 million |
| Cores used | 4 | 20 | 4 | 4 |
| Download | 0.1 GB, 20 s | 0.5 GB | 4.6 GB, 1 min | 17.5 GB, 5 min |
| `build`: time and memory | 11 s, 1 GB | 16 s, 9 GB | 25 min, 13 GB | 48 min, 15 GB |
| `build` folder | 0.1 GB | 2 GB | 8 GB | 33 GB |
| Tiles: time and memory | 10 s¹, 0.4 GB | 46 s, 4 GB | 21 min, up to 18 GB² | 1 h 45 min, up to 18 GB² |
| Finished tiles | 0.1 GB | 0.65 GB | 5.9 GB | 21 GB |

¹ With time zones, but without compiling the writer and downloading Valhalla's image, which happen once.<br>
² The limit we set. We didn't measure how much of it was needed.

"Lower 48" is a box that takes in southern Canada and northern Mexico, and Germany includes 30 km around it. While
tiles are being built, Valhalla's working files take a few times the space of the finished tiles. On
8 cores the lower 48 took 25 minutes and 1 h 13 min.

To use less memory, run `THREADS=4 docker compose up -d`, and put `setup = ["SET memory_limit = '8GB'"]` at the top of the
config for `build`. [Findings](docs/findings.md#scale) has more.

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

## Results

Of 400 trips across Massachusetts by car, truck, bike and on foot (Overture 2026-11-18.0), 386 take the same route
in about the same time as on a Valhalla built from OSM. This suggests the transform loses little. It does not say
which data is better. [What works and what doesn't yet](docs/what-works.md) has the other areas.
[Findings](docs/findings.md) has the other modes, larger areas, and what we learned about the data.
[Gaps](docs/gaps.md) lists what Overture data can't tell a router, and what this build does about each.

## What's next

See the [roadmap](docs/roadmap.md).

## Background

This enters Valhalla at the point proposed in the RFC from Overture's archived
[transportation-routing](https://github.com/OvertureMaps/transportation-routing/tree/main/docs/rfc/01-overture-graph-tiles)
project, as suggested there by a Valhalla maintainer. The code is new.
[docs/reference](docs/reference) has that project's attribute mapping notes.
