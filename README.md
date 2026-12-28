# overture-valhalla (prototype)

Build routing tiles for an **unmodified** [Valhalla](https://github.com/valhalla/valhalla) from
[Overture Maps](https://overturemaps.org) data, or from your own data in the
[Overture schema](https://docs.overturemaps.org/schema/). Valhalla is an open-source routing engine. It normally
builds its road network from OpenStreetMap (OSM) files. Here there is no OSM file and no conversion to an OSM format,
and you can trace a route back to the source segments.

**How well can we route on Overture today? What gaps do consumers have to work around?**
We publish tools and [reproducible checks](docs/routing-evidence.md) so others can test the
data, trace problems and verify fixes. This is a prototype you run yourself, without support
or guarantees. Operating a hosted routing service is outside the project's scope.

The builder reports [which segments needed interpretation](docs/input.md#consumer-interpretations)
separately from rules it skipped. Roundabout detection from geometry is now **opt-in**.
To keep the earlier behavior, set `infer_roundabouts = true` before the first
`[[source]]` in your build configuration.

## What works today

- **Routes** for cars, trucks, buses, bikes and people on foot, with directions, in any country or box you choose.
- **Rules from the data:** who may use a road, one-way streets, turn bans, truck size and weight limits, speed
  limits, and closures at certain times.
- **Points from the data:** traffic signals, stop signs, gates and exit numbers.
- **Your own roads or changes**, such as a closure, on top of Overture's. [How](docs/input.md)
- **[Valhalla 3.9.0 to 3.9.3](docs/runbook.md#valhalla-compatibility).** The default is 3.9.3.

The largest area we built is the lower 48 US states. [What works and what doesn't yet](docs/what-works.md) has
the details, and [schema coverage](docs/coverage.md) lists every field.

## Try it

For the [prebuilt wheel](docs/worker-wheels.md), you need [uv](https://docs.astral.sh/uv/)
and Docker. The wheel includes the CLI and Rust converter. You can try the demo
without a checkout or compiler. After unzipping the wheel into `build/wheels/`, run

```bash
uvx --from build/wheels/*.whl overture-valhalla demo
```

For the examples below, use git, Docker with Compose and uv. Install a current
stable Rust toolchain and C compiler for the first source build, or
[use the wheel in a checkout](docs/worker-wheels.md#follow-the-repository-examples-with-a-wheel).
For Linux x86-64, see [how to use a prebuilt tile writer](docs/runbook.md#choose-a-tile-writer)
to skip local compilation when an image is available.

```bash
git clone https://github.com/brad-richardson/overture-valhalla.git
cd overture-valhalla
```

### See what a street closure changes

```bash
uv run overture-valhalla demo
```

Open `build/closure-demo/index.html` to compare driving and walking around a four-road block.
Select a road to see how the closure affected each trip. The [demo](docs/closure-demo.md) uses
synthetic roads and stock Valhalla. The first run downloads dependencies and builds the tile writer.
The finished page works offline.

To choose your own points, switch modes and inspect roads on a [local map](docs/explore.md), run

```bash
uv run overture-valhalla explore build/closure-demo/before build/closure-demo/after
```

To check the same change in CI, [compare two builds](docs/compare.md) with a CSV of trips.
The command writes a summary and a JSON report with the route endpoints and segment IDs.

### Route on Overture data

For a first route in Luxembourg, allow 4 GB of memory and 4 GB of disk. You can skip the demo
and run these commands directly from the checkout.

```bash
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

Points are longitude first, then latitude. The last part of the output lists Overture segment IDs
[matched to the route shape](docs/routing-evidence.md#route-segment-attribution).
Open `route.html` in a browser to see the map. Add `--mode bicycle`, `pedestrian` or `truck`
for other routes. Any Valhalla client works on `http://127.0.0.1:8190`.

Each build has its own numeric way IDs. `route` checks that the tiles and lookup data
belong together before showing segment IDs. To investigate a match, use
[`check-attribution`](docs/routing-evidence.md#route-segment-attribution) to compare
the route's original edges with the retraced shape.

**Upgrading an existing build?** Rerun `build`, then
run `docker compose down` and `docker compose up -d --build` once to update the tile builder.
Pass a [build folder](docs/input.md#keeping-tiles-and-segment-ids-together), local map path
or an [HTTP(S) URL](docs/input.md#reading-a-remote-way-map)
to `--way-map` to use a map stored elsewhere. Use `route --no-segments` for directions
or a map without segment lookup.

The Luxembourg example took us under a minute, plus what the first `up` does once: it compiles our tile writer (1 to 2 minutes) and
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

For a country as large as Germany, see [large areas](docs/large-areas.md) first.

## How it compares with Valhalla on OSM

We compared 400 trips per area. These historical results predate the change to opt-in
roundabout inference. The table counts trips where the earlier check flagged no difference.
It allowed the larger of 10% or one minute for travel time and the larger of 10% or half a kilometer
for distance. It also counted trips that neither build could route. Different streets can give similar
times and distances. [Current reports](docs/findings.md#release-check) show reachability and route
shape separately.

| | Car, of 200 | Truck, of 60 | Walking, of 70 | Bike, of 70 | All |
|---|---|---|---|---|---|
| Massachusetts | 194 | 57 | 68 | 67 | 97% |
| São Paulo | 194 | 57 | 69 | 63 | 96% |
| Boston | 194 | 56 | 69 | 59 | 95% |
| Nairobi | 186 | 52 | 70 | 68 | 94% |
| London | 188 | 55 | 70 | 60 | 93% |
| Zurich | 185 | 54 | 67 | 54 | 90% |
| Luxembourg | 173 | 49 | 68 | 57 | 87% |

Long trips differ more. By a stricter count, 204 of 720 trips across the lower 48 states differ by over 5% in time or
length. For 707 of the 720, the time is within 10%. [More on both](docs/what-works.md#comparing-trips).

### Compare with OSM

This makes 400 trips in Luxembourg on Overture's data and on Valhalla's own build from OSM, and lists those that
differ, with links to the roads. It also needs [osmium](https://osmcode.org/osmium-tool/).

```bash
mkdir -p build/osm
curl -L -o build/osm/luxembourg.osm.pbf https://download.geofabrik.de/europe/luxembourg-latest.osm.pbf   # 48 MB
uv run python checks/osm.py luxembourg                   # about 1 minute; report in build/check/
```

[checks/osm.py](checks/osm.py) says how to do the same for the other cities.

## Known limits

- **Detours around open motorways** that the data marks as under construction. This is the main cause of the
  differences on long trips.
- **No car ferries by default**, because Overture doesn't say which ferries take cars. A setting opens all of them.
- **Bikes do worst:** Overture has no field for painted bike lanes and says too little about surfaces.
- **"Avoid tolls" does nothing,** and there is no lane guidance.
- **No updates and no live traffic.** Each new Overture release needs a new build.
- **Turns at stop signs and signals:** Valhalla mostly counts signs that the driver doesn't meet. `SIGNS=1` corrects
  that and is off by default. We haven't shown that it gives better routes on real roads.
  [Details](docs/findings.md#turns-at-stop-signs-and-signals)
- **Not tried:** Native tile construction on ARM and a build of the whole world.

[What doesn't work yet](docs/what-works.md#what-doesnt-work-yet) has the full table, with what helps.

## How it works

Valhalla builds tiles in stages. The first few parse OSM into intermediate files; the rest never
look at OSM again. We write those intermediate files and let Valhalla do everything after.

1. **Validate** (`loader.py`, `schema.py`). Schema errors stop the build before anything is written.
2. **Convert** ([Rust worker](worker/src/convert.rs)). Cut each segment at its connectors and wherever a rule starts or ends,
   then [join compatible pieces](docs/routing-evidence.md#way-boundaries) within each segment
   while keeping junctions. Workers process up to 100,000 segments at a time.
3. **Resolve** ([Python](src/overture_valhalla/graph.py)). Connect turns and signs across parts.
4. **Write** (`docker/writer.cc`). Store the ways using Valhalla's own structs, then run
   `valhalla_build_tiles` from the `constructedges` stage.
5. **Look up** (`lookup.py`). Turn a route's way ids back into segment ids with the build folder or its sorted `way_map.parquet` export.

The transform lists skipped segments and rules in `build/skipped.parquet`. The native writer
reports time expressions it cannot parse in its log and tile manifest. See [routing evidence](docs/routing-evidence.md).

## More

- [Input](docs/input.md): the config, your own data, and all settings
- [Repeatable builds](docs/runbook.md) covers offline inputs, resource limits, testing a candidate and rollback.
- [Installation and upgrades](docs/worker-wheels.md) for the CLI and Python API.
- [Retry conversion parts](docs/runbook.md#retry-individual-parts) locally or [move work between machines](docs/objects.md) with an existing object store.
- [Large areas](docs/large-areas.md): time, memory and disk
- [Findings](docs/findings.md): what we learned about the data and Valhalla
- [Gaps](docs/gaps.md): what Overture data can't tell a router, and what this build does about each
- [Release check](docs/findings.md#release-check): 2,000 fixed trips on the two newest Overture releases, each month
- The [roadmap](docs/roadmap.md) tracks route attribution, portable conversion and distributed builds.

## License

The code is under the [MIT license](LICENSE), and so is Valhalla. **The data is not.** Overture publishes its roads,
borders and signals under the Open Database License (ODbL). Most of it comes from OpenStreetMap. If others use your
routes, credit OpenStreetMap. If you share tiles, more conditions apply.
[Licenses and attribution](docs/licenses.md) has the terms, the credit line and what we couldn't confirm.

Data in the examples and results here: © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright),
[Overture Maps Foundation](https://overturemaps.org).

## Background

This enters Valhalla at the point proposed in the RFC from Overture's archived
[transportation-routing](https://github.com/OvertureMaps/transportation-routing/tree/main/docs/rfc/01-overture-graph-tiles)
project, as suggested there by a Valhalla maintainer. The code is new.
[docs/reference](docs/reference) has that project's attribute mapping notes.
