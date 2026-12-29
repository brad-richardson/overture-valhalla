# Input: Overture's data, your own, or both

`examples/fetch.py` writes a config for Overture's data. This page is for changing it or adding your own data.

Column types and allowed values come from Overture's own
[pydantic models](https://github.com/OvertureMaps/schema), and every source is checked against them
before anything is written. Segments need `id`, `class`, `geometry` and `connectors`. Every other column
is optional, and [schema.py](../src/overture_valhalla/schema.py) lists what is used. As in Overture,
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

An overlay replaces each supplied column in full. For example, supplying `access_restrictions`
replaces the entire list of rules. A null value keeps the current value and an empty list clears it.

The build summary counts each matched id once per overlay. It reports how many matched ids changed
at least one column and how many stayed the same. If two overlays set the same name, the second
leaves it unchanged. Clearing an already absent list also counts as unchanged. The summary lists
two other counts separately, for ids with no segment and for ids whose whole segment comes from a
later source. Neither group receives the overlay.

The [admin database](#country-coverage) uses Overture divisions for country and state
codes, driving side and some naming rules. Valhalla charges for crossing a border only
at a border control point. The build leaves out per-country access overrides.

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
400 trips raised no flag in the [original comparison](what-works.md#comparing-trips).
The other lost turn restrictions that named Overture's connector ids.

| Setting | |
|---|---|
| `driving_side` | `"right"` or `"left"`. Required. Supplies the fallback for missing division norms and the direction for all inferred roundabouts. |
| `cars_on_ferries` | Default `false`, because Overture does not say which ferries take cars. |
| `alternate_names` | Default `false`, as in Valhalla. |
| `infer_roundabouts` | Default `false`. Set to `true` to detect roundabouts from one-way loops and geometry. See [measurements](gaps.md#inferred-roundabouts). |

## Country coverage

The build clips division areas to a box around the segments. If no country or
dependency survives, the build omits `admins.parquet` so Valhalla uses the
configured `driving_side`. A region needs a country parent. Within a covered
area a missing driving side falls back to the country's norm, then to the config.

With a `division_area` source, check `coverage.admins` in `manifest.json`.
After replacements and overlays, the build samples up to 4,096 road and water
segments ordered by DuckDB's hash of the ID, then ID. It checks both ends of
each sampled segment before splitting, counting a shared endpoint once per
segment end. The sample can change with the input IDs or DuckDB version.

- `without_country` counts ends outside all country and dependency polygons.
- `multiple_countries` counts ends covered by several such polygons, including
  points on a shared border.
- `conflicting_driving_side` counts those overlaps with different driving sides.

The report includes up to three example segment IDs and coordinates per pattern.
A clean sample can miss gaps between endpoints or elsewhere in a large extract.
This measures polygon coverage. Valhalla 3.9.3 can assign the only area found
in a tile to nodes outside that area, or default to left-hand traffic where the
database has no match. Include areas beyond the selection box when long segments
extend past its edges.

## Source access checks

Each segment input in `manifest.json` has `access.counts` and `access.examples`.
The build checks the rows returned by that path or query before later sources
replace segments, overlays edit them or conversion applies defaults. The same ID
can count in two inputs. Within each input a segment counts once per matching
pattern. Examples give up to three segment IDs per road pattern, sorted by ID.
Consider those IDs when sharing a manifest or comparison report.

`roads` and `water_segments` give the totals for each subtype. Their
`_with_rules` counts include any nonempty access list, even if the rules are
timed or cover only part of the segment. An omitted access column reads as
no rules. Check the projection of a custom query before interpreting a zero.

The remaining checks use only **untimed, whole-road rules** (no range or
`[0, 1]`). They look for the following patterns in list order.

| Road pattern | What counts |
|---|---|
| `directional_no_mode`, `directional_with_mode` | A denial for a heading, without or with an explicit mode list. Excludes vehicle conditions and purpose or status exceptions. |
| `directional_motor_vehicle_only` | The same denial with exactly `[motor_vehicle]`. This leaves bicycles outside that rule. Other rules may still restrict them. |
| `directional_before_allowance` | A directional denial without a mode precedes an allowance. |
| `limit_before_allowance` | A denial without a mode, purpose or status, with at least one greater-than or greater-than-or-equal vehicle condition, precedes an allowance. |
| `private_allowance`, `destination_allowance` | An allowance without a mode includes `as_private` in `recognized` or `at_destination` in `using`, respectively. |
| `private_without_prior_denial`, `destination_without_prior_denial` | The first such allowance comes before any unrestricted denial, or there is no such denial. A denial limited to one mode or direction cannot establish a general closure. |

An allowance here means `allowed` or `designated` without a heading or vehicle
condition. The order checks exclude allowances for walking alone. They include
purpose-specific access such as a truck delivery. A general denial has no
heading, mode, vehicle, purpose or status condition.

These checks describe the rows. A later exception can be intentional. A missing
rule can also leave no trace. For example, establishing that a particular street
allows contraflow cycling requires independent evidence. See the
[controlled Boston comparison](routing-evidence.md#access-checks-on-the-same-roads).

## Consumer interpretations

Earlier versions ran roundabout detection by default. To reproduce that setting, put
`infer_roundabouts = true` at the top of the TOML file, before the first `[[source]]`.
The detector uses the configured driving side throughout the extract, even with
division data. It cannot recover missing one-way restrictions. With detection off,
Valhalla treats a loop as ordinary roads, which can change speeds, directions and routes.
Other access and routing defaults still apply.

Each build writes `inferences.parquet`, including with `--no-way-map`. It records the
selected decisions below once per source segment and reason, even if several pieces or
directions match. The `source` column names the segment input after source replacement.
Use `skipped.parquet` separately for data left out of the conversion.

| Reason | When the converter records it |
|---|---|
| `directional_ban_preserved` | A general allowance or designation overlaps modes already denied in that direction. The directional ban takes precedence. |
| `vehicle_limit_preserved` | A later allowance or designation overlaps a recorded limit for a mode Valhalla can restrict. The converter retains the limit at this step. |
| `separate_vehicle_limits` | The converter treats multiple supported upper bounds in a denial without time or purpose conditions as independent limits. |
| `private_as_destination` | The converter interprets an allowance with `as_private` as destination access for the matching modes. |
| `pedestrians_exempt_from_oneway` | A directional denial names no mode and the converter exempts currently allowed pedestrians. It still applies such denials to footways, paths, steps and pedestrian streets. |
| `roundabout_from_geometry` | The optional detector marked the segment as part of a roundabout. |
| `exit_number_from_bearing` | The converter used road bearings to assign a left or right exit number to the outgoing segment. |

These are review candidates. Access decisions are recorded as rules are processed,
even on pieces ultimately skipped. A rule can apply on just one part of a segment,
be superseded later or affect a different travel mode. An entry alone cannot tell you
whether the data was wrong or a trip changed. The report omits routine defaults such
as speeds by road class. It contains no rows for rules the build never evaluated.

For example, find roads where a later allowance might otherwise reopen a one-way street.

```sql
SELECT source, segment_id
FROM read_parquet('build/inferences.parquet')
WHERE reason = 'directional_ban_preserved'
ORDER BY source, segment_id;
```

The CLI and `manifest.json` summarize distinct segments by reason under
`coverage.inferences_by_reason`. Reasons overlap. Check `options.roundabouts` to
distinguish a disabled detector from an enabled one that found no loops.
[Compare two configurations](compare.md) to measure the effect on trips.

## Keeping tiles and segment IDs together

The [private transform format](worker.md) (manifest version 4) stores all tables as
Zstd Parquet. Update the worker and writer image together and regenerate checkpoints.
Completed format 2 and 3 builds remain readable. Older builds have no inference report. Use `way_id` to join `ways.*.parquet` to
`waynodes.*.parquet` and order by `shape_index` within a way. Access and speed rules
have a `rule_index` within each way. The physical row order carries no shape information.

Each way carries its original `segment_id` and `source` as strings and its `from_frac`
and `to_frac` as doubles. By default assembly also exports these fields with `way_id`
to `way_map.parquet`, sorted by way ID with a target of 16,384 rows per group.
Keep this compact file for repeated lookups or HTTP access.

To skip the export, use `build --no-way-map` or `resume --no-way-map`, or pass
`export_map=False` to Python's `build`, `resume` or `Store.assemble`. For local lookups
pass the build folder or its `manifest.json` to `route --way-map`, Python's `route` or
`compare.travel`. These read the way parts covering the requested IDs and verify
each selected file against the manifest. Keep the folder immutable while reading.
The CLI defaults to `build/way_map.parquet` and uses `build/` if only the inline data
is available. The explorer and tile builder work with either option.

Each `build` or [checkpoint restart](runbook.md#restart-after-input-preparation) assigns a fresh ID, even if the inputs are unchanged. Keep the output folder
together until the tiles are built. To serve the tiles on another machine, you can keep just
`way_map.parquet` on the machine where you run `route`.

- `build/manifest.json` records the build ID, software versions, settings and source order.
  It includes SHA-256 hashes of the config, Python source, individual local input files and
  generated files. The manifest includes source names. Paths, queries and setup SQL stay
  in the config. For URLs, globs and queries, save a snapshot separately if you need to
  reproduce the inputs. Keep inputs and outputs unchanged while building.
- The tile builder checks the generated files against the manifest before replacing the graph.
  It copies the manifest to `/tiles/graph/manifest.json` with the Valhalla version, thread
  count and settings for time zones and signs. Hashing adds a sequential read of the files.
- The ID lives in the manifest, exported map metadata and Valhalla's `dataset_id` tile header. Valhalla returns
  that header as `osm_changeset` in `trace_attributes`. On these tiles the value identifies
  the transform. It has no connection to an OpenStreetMap edit. Two tile builds from the
  same transform can use different tile settings and still share the same lookup file.

If the ID is missing or differs, check `--url` and `--way-map`. For older builds, rerun the
transform and rebuild the Docker image and tiles as described in the [quickstart](../README.md#try-it).
For directions alone, add `--no-segments` or pass `None` as the Python `route` function's
`way_map`. This skips tracing and omits the `segments` field from JSON.

### Reading a remote way map

Pass the URL as a string to Python's `route` or `compare.travel`, or use the CLI with
a Valhalla service running the matching tiles.

```bash
uv run overture-valhalla route -71.0942 42.3601 -71.0865 42.3625 \
  --way-map 'https://example.org/boston/build-123/way_map.parquet'
```

Use a separate, immutable URL per build. The build ID check and the row reads
can require separate requests. The host should return the file size on `HEAD` and support byte
ranges on `GET` (HTTP 206). DuckDB loads its `httpfs` extension on first use, which
may require a download. Small files can be fetched in full.

For repeated trips, keep a local copy or use `compare.travel` to look up all trips
together. Each standalone route opens a fresh remote connection. See
[transfer measurements](large-areas.md#remote-way-map-lookups).

## Reusing a download

The [fetch example](../examples/fetch.py) and [regional checks](../checks/release.py)
pin the release, country or box, and extraction rules in `selection.json`. They record a
SHA-256 checksum as each layer finishes. Repeating the request verifies every existing
layer before downloading any missing ones. Keep `release.txt` and the generated TOML
with an example download. Repeating the fetch command with those files and a complete
extract works even after the release is no longer online. The connector experiment's
`--extract` option needs all four verified layers for the selected city.

If a file changed, the selection differs or the cache predates checksums, move the
directory aside or choose a fresh name before downloading again. The fetch example
preserves an existing TOML file, so check its driving side and any custom edits when
changing areas. You can still use local Parquet files, including old or edited extracts,
directly with `build`. That command records their current contents in the build manifest
and leaves download metadata alone.

## Tied infrastructure points

At a shared position the last source wins, then the first class in alphabetical order.
For ties within that class, prefer a point with an explicit `access` tag. Break remaining
ties by point ID, sorted tag pairs and name.

The summary counts locations tied within the winning source and class. Two additional
counts identify locations with different explicit `access` values and locations where
all tags and names agree, ignoring tag order and point IDs. Other ties contribute only
to the total. For example, a missing `access` tag alongside `access=destination` is
neither an explicit conflict nor an identical duplicate. The counts cover the selected
infrastructure layer, including points that do not attach to a road.
