# Routing evidence

A route difference is a starting point. Check the published rows, the transformation, what
the native writer accepted and what Valhalla did with the result. Record the first stage at
which the expected information is missing or changes. Some examples have more than one cause.

Use the [ranked Overture observations](gaps.md) for the full data review and [Valhalla
findings](findings.md) for engine behavior and workarounds. This index connects a few of
those observations to reproducible checks. The numbered references below retain the existing
gap numbers. They describe particular releases and examples.

## Overture inputs

| Observation | Evidence and scope | Control or next check |
|---|---|---|
| Access rule order · [2](gaps.md#2-access-rules-come-out-in-the-wrong-order) | In Boston, segment `ff6f6a94-3efc-4391-ad39-de55551634df` on both 2026-11-18.0 and 2026-12-16.0 denies travel backward, then allows destination access for heavy goods vehicles. A literal last-match interpretation can reopen the wrong direction. | Check the raw rule order separately from the [truck cases](../checks/expected.toml). A route can pass while the converter handles this order specially. |
| Point attachment · [31](gaps.md#31-signals-stops-and-gates-are-not-linked-to-roads) | The input used here has infrastructure coordinates and source tags. The converter infers attachment by matching road vertices. The [Massachusetts comparison](findings.md#signals-stops-and-gates) measured where that agrees with source links. | Test the attachment and facing direction before testing turn costs. Count ambiguous positions separately. |
| Time text · [45](gaps.md#45-times-are-run-together) | São Paulo segment `1a4b6536-b2b7-4eae-ac14-728a930ecb17` has `Mo-Fr17:0019:00` in the published 2026-12-16.0 access rule. The same text reaches the native writer. | Check the release text again and compare with the underlying source before inferring an intended schedule. Never silently supply missing punctuation. |

### Access checks on the same roads

The [source checks](input.md#source-access-checks) read segment rules before conversion.
These are the counts for two published Boston extracts using the monthly check's
[selection](../checks/regions.toml). The order checks deliberately cover a narrower
set of rules than the converter processes.

| Boston segments | 2026-11-18.0 | 2026-12-16.0 |
|---|---:|---:|
| Roads | 151,412 | 151,691 |
| Roads with any access rule | 36,118 | 36,127 |
| Directional denial without a mode before an allowance | 2,634 | 2,639 |
| Private allowance without a prior general denial | 3,896 | 3,899 |
| Destination allowance without a prior general denial | 137 | 136 |
| Water segments with any access rule | 0 of 35 | 0 of 35 |

To test whether these checks detect a change that trips miss, we made two
**independent edits to local copies** of the December segment input. For each,
we compared the original with the edited copy using Valhalla 3.9.3, the
[400 Boston trips](../checks/trips/boston.csv) and a truck trip from 90% to 10%
along the Mount Vernon Street segment above. All 401 trips routed with identical
results in both comparisons.

| Local edit | Source pattern | Conversion decisions |
|---|---|---|
| Reverse the two rules on Mount Vernon Street | `directional_before_allowance` fell from 2,639 to 2,638 | `directional_ban_preserved` fell from 2,726 to 2,725 |
| Prepend a general denial on the 15 residential roads whose sole rule was an unqualified whole-road private allowance (`recognized = [as_private]` as the only condition) | `private_without_prior_denial` fell from 3,899 to 3,884 | `private_as_destination` stayed at 4,427 and every other interpretation count also held steady |

The private-road edit demonstrates why the monthly check measures the input
separately. To verify a future release, inspect changed rules at known locations
and rerun the relevant [route cases](../checks/expected.toml) before changing
conversion behavior.

### When to remove an interpretation

On Valhalla 3.9.3 and the published 2026-12-16.0 extracts, 14 of the 17
[known-answer cases](cases.md#compare-the-source-and-the-tiles) passed.
The three expected exceptions were the bicycle detour on Marshall Street
and off-target endpoints for the Storrow Drive truck and bicycle dismount
cases. An off-target result alone cannot establish that a restriction is wrong.

We edited two segments in a separate Boston extract and reran the affected cases.

| Segment | Published rules | Local control | Trip result |
|---|---|---|---|
| Marshall Street `6b46167a-1468-423b-b1d2-588368968d4c` | Backward denial without a mode | Limit the denial to `motor_vehicle` | Bicycle trip shortened from 519 m to 102 m, using the intended street |
| Mount Vernon Street `ff6f6a94-3efc-4391-ad39-de55551634df` | Backward denial before truck destination access | Reverse the order | Trucks still detoured 887 m in one direction and used 283 m of the street in the other |

These edits model potential changes. For a new release, check the actual lists
in `expected.json`, including walking access on Taylor Street
(`7290f470-180c-4573-ab93-4444acbad9b4`). Look at the counts across cities,
rerun the affected modes with and without the workaround and preserve cases for
older inputs. A single fixed road cannot establish coverage everywhere.

### Roundabout inference on the same roads

We also tested [evidence from other themes](theme-evidence.md), including
explicit junction tags on bridges, traffic islands and nearby named places.

We ran the [400 Boston trips](../checks/trips/boston.csv) twice on the cached
2026-11-18.0 Boston extract with Valhalla 3.9.3, driving on the right and time zones
off. Only `infer_roundabouts` changed. Both builds routed every trip.

| Observation | Off | On |
|---|---:|---:|
| Segments marked from loop geometry | 0 | 320 |
| Segments where a directional ban survived a general allowance | 2,722 | 2,722 |
| Segments where a vehicle limit survived an allowance | 49 | 49 |
| Distinct segments with any recorded interpretation | 23,363 | 23,363 |

The same total hides a difference. All 320 newly marked segments already had
another recorded interpretation. Eight trips changed shape (six car, one bicycle
and one pedestrian), 97 changed travel time and four exceeded the distance
threshold. This comparison isolates the effect of the setting. It cannot tell
which route was better. The [earlier OSM comparison](gaps.md#inferred-roundabouts)
used a separate reference to evaluate the detector.

To repeat the check, [compare two configurations](compare.md#check-an-inference)
using the same inputs. Inspect [the reported decisions](input.md#consumer-interpretations)
independently of trip alarms. A later access rule can override an earlier decision.

## Valhalla and the native writer

| Observation | Evidence and scope | Control or next check |
|---|---|---|
| Stop signs and signals | [Turn tests](../tests/test_signs.py) and [measurements](findings.md#turns-at-stop-signs-and-signals) document which end of the approach contributes a sign through 3.9.3. The optional `SIGNS=1` pass changes turn attributes. | Hold the input fixed. Test a sign at the junction, at the far end, behind a crosswalk, and absent. Record stock behavior separately from the optional pass on each version. |
| Time parsing | With 3.9.3, the writer received empty parser results for the London and São Paulo access rows below. These rules were omitted. A parser can also accept only part of a value. | Test valid wall-clock hours alongside unsupported or malformed values. Compare timed routes before and during the window with the same time zone database. |
| Incomplete admin coverage | [The build findings](findings.md#what-valhalla-would-need-for-supported-external-data) describe fallback driving side with and without an admin database. | Exercise right- and left-driving areas, an uncovered point and a border. Check the same inputs after a version upgrade. |
| External data interface | The writer compiles against Valhalla internals. The CLI traces the route shape and consults a matching map to recover original segment IDs. | Keep [version checks](runbook.md#valhalla-compatibility) and reject a mismatched build ID. Track API requests separately from data fidelity. |

### Admin and time zone coverage

With a right-driving test network on Valhalla 3.9.3, a zero-row admin file
changed both inspected edges to left-driving. Omitting the file restored the
configured side. The build now omits it if no country or dependency survives.
A single nearby polygon can still be assigned outside its footprint. The
[3.9.3 lookup](https://github.com/valhalla/valhalla/blob/3.9.3/src/mjolnir/graphbuilder.cc#L687-L692)
uses a single candidate without testing each point.

On the 2026-12-16.0 extracts the [endpoint sample](input.md#country-coverage)
missed a rare coverage gap. The full [tile check](cases.md#compare-the-source-and-the-tiles)
found three of 493,687 London node records without an admin and zero without
a time zone. Separately, a polygon check on all converted London junction
coordinates found three outside any country. They belonged to ferries from
Rosslare to Dunkerque and Zeebrugge to Teesport. Their bounding boxes intersect
the selection even though the endpoints are far outside it. Boston and Nairobi
had zero missing admin indices across 286,053 and 114,520 node records respectively.
Time zones were disabled in those two builds.

### Route segment attribution

The CLI asks for a JSON route, then sends its shape to `trace_attributes` to recover
numeric way IDs. Matching a shape to roads can introduce ambiguity. Valhalla 3.9.3
can also return the original path in one [Protobuf response](https://github.com/valhalla/valhalla/blob/3.9.3/src/tyr/serializers.cc#L185-L238).

The optional diagnostic takes the [comparison CSV](compare.md) and a matching service
and map. Use a running London build for these examples. Omit `--trip` for all 400.

```sh
uv run --extra direct overture-valhalla check-attribution checks/trips/london.csv \
    --trip london-bicycle-47 --way-map build/way_map.parquet --url http://127.0.0.1:8190
```

Each comparison requests a Protobuf route, an independent JSON route to check the
shape, and a retrace of the **Protobuf** shape. Both route requests suppress
instructions. Every Protobuf leg and every trace chunk must match the map's build
ID. The JSON route alone carries no build ID. Each CSV row has two endpoints.
An unreachable route is reported as `no_route`, `direct_only` or `json_only`.
A service failure or build mismatch stops the check.

For different directed edge sequences, `index` gives the first mismatch, counting
from zero. A missing side means that path ended. `way_on_segment` gives the full
way's span on its original segment. `travel_on_edge` gives fractions along the
directed graph edge, which can be just one part of that way. Comparing edge IDs
ignores small differences in those fractions. For the segment comparison, collapse
only adjacent visits with the same source and ID. An interior edit takes precedence
over an endpoint edit. Paths with no shared segment count as interior differences.

On London 2026-12-16.0 with Valhalla 3.9.3, all [400 trips](../checks/trips/london.csv)
had matching JSON and Protobuf shapes. Two runs gave the same agreement counts.

| Result | Trips |
| --- | ---: |
| Same directed edges | 343 |
| Different edges, same segment sequence | 16 |
| Only endpoint segment edits | 35 |
| Interior segment edits | 6 |

- On `london-auto-6` at edge 216, the route uses the final four metres of its last
  segment. The trace instead reports the next road with start and end both at
  zero. That adds a segment with no travel on it.
- On `london-bicycle-47` at edge 3, the route takes a cycleway and the trace selects
  a service road. The source geometries share both connectors, with different
  intermediate coordinates. Removing zero-length visits would leave this discrepancy.

The [known paths](../tests/test_attribution.py) include partial traversals and a
return leg on each supported Valhalla version. Direct edges identify the route
Valhalla selected. Shape matching can choose a different road. Neither checks the
underlying map against conditions on the ground.

On a shared Linux host with Python 3.14 and the 3.9.3 Python bindings, the median
direct request including decoding took 63 ms. JSON plus retracing took 33 ms
(median of per-trip sums). This was a serial loopback Docker run, excluding the
shared Parquet lookup. The two approaches needed 400 and 800 requests respectively.
Higher network latency could change the balance. Keep normal JSON routing and
directions, including `--no-segments`, while the direct client remains an opt-in
diagnostic for investigating attribution.

### Way boundaries

One source segment can produce several ways, and one way can span several graph
edges. The [converter](../worker/src/convert.rs) joins adjacent pieces with
the same effective attributes where turn rules and signs allow it. A connector
inside the way remains a junction. The fractions in the way map describe that
way's extent on the original segment. A trip can traverse only part of it.

We varied the joining rule in the [worker study](large-areas.md#comparing-python-and-rust-workers)
and rebuilt tiles on Valhalla 3.9.3 using the same prepared inputs.

| Worker behavior | London ways | Massachusetts ways | Changed shapes across 800 trips |
|---|---:|---:|---:|
| Join compatible pieces | 322,926 | 2,036,043 | Reference |
| Split at junctions and road controls that create graph nodes | 579,335 | 3,809,295 | 0 |
| Start a new way at every cut, including redundant rule boundaries | 584,197 | 3,822,493 | 9 |

The junction variant also matched travel times, distances and traced segment sequences.
Keeping every cut changed six London shapes and three in Massachusetts. On
`london-auto-109` the time went from 1,719.866 to 1,325.151 seconds with the same
snapped endpoints. The cause of that path change remains open.

### Native tile replay

[Replaying London](runbook.md#check-tile-reproducibility) on Valhalla 3.9.3 with the same
2026-12-16.0 transform reproduced a difference even at the same worker count. Both the
four-worker and single-worker repeats differed from the single-worker control in all
93 files. In 85 files only the two-byte tileset ID changed. The other eight contained
unused date bits in untimed restrictions and changed checksums. The dataset ID stayed
fixed and all 400 traced trips agreed on each repeat.

The [3.9.3 constructor](https://github.com/valhalla/valhalla/blob/3.9.3/valhalla/baldr/complexrestriction.h#L28-L31)
leaves fields unset that [the restriction builder](https://github.com/valhalla/valhalla/blob/3.9.3/src/mjolnir/restrictionbuilder.cc#L243-L272)
fills only for timed records. Our writer supplies the inputs to that stage. The check
keeps the actual date fields of timed records, graph IDs, modes, probability and via
lists. Restriction order matters because the router can stop at the first match.

### Timed turns through an intermediate road

Three of the 603 conditional-only relations in the Massachusetts OSM extract of
2026-11-30 have a way as the via member. All three say `no_left_turn` during specific
hours. They illustrate two independent problems in [gap 4](gaps.md#4-timed-turn-bans-are-dropped)
and [gap 6](gaps.md#6-turn-bans-through-another-road-hit-the-wrong-traffic).

| OSM relation | From → via → to (OSM ways) | Local hours |
|---|---|---|
| [18724920](https://www.openstreetmap.org/relation/18724920/history) | 8651648 → 8650665 → 1457660294 | Mon–Fri 07:00–09:00 |
| [18783231](https://www.openstreetmap.org/relation/18783231/history) | 533611394 → 533611395 → 8814799 | Daily 07:00–09:00 and 16:00–18:00 |
| [20952756](https://www.openstreetmap.org/relation/20952756/history) | 8855027 → 1527699779 → 643469887 | Mon–Sat 15:00–19:00 |

1. **Overture input.** Matching `sources[].record_id` before the `@` to the nine way IDs
   (prefix `w`) in 2026-11-18.0 found 13 segments. None had a prohibited transition.
2. **OSM reference.** Extracting the three relations with their members using `osmium getid -r`
   gave 118 nodes and nine ways. On 3.9.3, `valhalla_build_tiles` followed by
   [the edge dump](../docker/edges.cc) showed three complex bans, each with one via and
   `timed=0`. The [OSM parser](https://github.com/valhalla/valhalla/blob/3.9.3/src/mjolnir/pbfgraphparser.cc#L4205-L4279)
   handles times in a branch that requires an empty via-way list. The resulting OSM tiles
   overstate the hours of these bans.
3. **Writer control.** [Our writer](../docker/writer.cc) sets the time domain directly
   when a rule is supplied. The [routing fixture](../tests/test_tiles.py) takes a detour
   through the morning ban and a direct route at noon. A permanent truck ban on the
   same movement still requires the detour at noon and without a departure time.
   This covers the order emitted by our writer. It does not exercise OSM's deferred
   expansion of an `only_*` restriction across tiles.

The same tests check two speed windows by time and speed, independently of their
order in the API response. Keep this separate from the raw tile ordering check.

### Stop signs at tile boundaries

[Valhalla #6671](https://github.com/valhalla/valhalla/issues/6671) and
[the proposed fix #6672](https://github.com/valhalla/valhalla/pull/6672) track the direction
used to compute stop impact. [Valhalla #6673](https://github.com/valhalla/valhalla/pull/6673)
addresses retaining controls across tile boundaries. The [sign controls](../tests/test_signs.py)
place the junction four metres east of a tile boundary with a stop eight metres back,
then repeat inside one tile. Both layouts also have an unsigned control. The
calculation runs during tile construction. When testing a release that includes the change,
rebuild tiles with the new writer and leave `SIGNS=0` for the control. Compare junctions
within one tile and across tiles. Test signs behind crosswalks separately before deciding
which parts of the optional pass still help.

### Time rules rejected during native conversion

We ran the 3.9.3 writer over the 2026-12-16.0 extracts for Boston, London, Luxembourg, Nairobi,
São Paulo and Zurich. Only the following two extracts produced empty time-parser results.
For each affected row, the same string appeared in the corresponding source segment's
`access_restrictions`. Counts describe this sample of writer inputs. They do not measure
trips affected, all unsupported schedules, or whether accepted rules are correct.

| Area | Values and rejected rows | Distinct ways | Distinct segments |
|---|---|---:|---:|
| London | `(sunset-07:00)` × 6, `(sunset-08:00)` × 4, `dusk` × 1, `sunset` × 2 | 13 | 12 |
| São Paulo | `Mo-Fr17:0019:00` × 6 | 3 | 1 |

A rule can generate several ways and direction-specific rows. For example, the six São Paulo
rows came from one timed denial. Separate solar-time support from text that already lacks
separators in the published data. The sample establishes where rejection happened. It does
not establish the validity of every expression or a fault in Valhalla.

To repeat a check with a cached city under `build/check/<release>/<city>`, compare
`segments.parquet` with `out/access.*.parquet` joined to `out/way_map.parquet` by `way_id`.
Run the matching tile image on the verified output in a fresh volume. Inspect [the parser](../docker/writer.cc) and its standard error. Compare the
counts by expression, then by original segment ID.

## Converter and validation

- **Same-position gates.** London 2026-12-16.0 has two gates at (−0.2513421, 51.5011494),
  IDs `6559cad4-5c75-378d-83cd-94fa7a5538df` and `de96ddd7-1e64-3d43-bc97-f73b14d85485`.
  One supplies `access=destination`. The other omits access. Reversing their order changed
  `tagged_access` and `private` in a controlled selection test. The access mask stayed the
  same. The [tie policy](input.md#tied-infrastructure-points) now prefers the explicit tag. No route impact has been established.
- **Missing diagnostic.** The native time rejections above happened after the transform wrote
  `skipped.parquet`. None of the 12 London segment IDs occurred there. The São Paulo ID
  occurred only for an unrelated repeated sign. New writers record these omissions in the tile manifest as described below.
- **Boundary effects.** A referenced segment outside an extract, a missing point layer,
  disabled time zones, changed dates, or a shifted route endpoint can all look like a data
  problem. Try a larger or complete input and an unchanged control. Keep a case unresolved
  when the available evidence cannot distinguish causes.

## Find the original segment for a rejected time

In the tile volume, `graph/manifest.json` records each rejected rule in `tiles.rejected_times`.
Read `source` and `segment_id` to find the original row, and `table`, `way_id` and `during`
to identify the input to the native parser. A turn refers to its incoming way. Several rows
can refer to the same segment. The writer checks the input manifest and requires exactly one
match per rejected way. Format 3 reads these fields directly from the verified ways.

An empty array means no parser call returned an empty result. Older manifests may omit
the field or give only the table, way ID and expression. For a manifest with rejections
but no segment IDs, copy it from the tile volume and run this query in DuckDB with
the matching transform.

```sql
WITH rejected AS (
    SELECT build_id, unnest(tiles.rejected_times) AS rule
    FROM read_json_auto('tile-manifest.json')
)
SELECT m.source, m.segment_id, r.rule."table", r.rule.during
FROM rejected r JOIN read_parquet('build/way_map.parquet') m ON m.way_id = r.rule.way_id
WHERE r.build_id = (
    SELECT value::VARCHAR::BIGINT FROM parquet_kv_metadata('build/way_map.parquet')
    WHERE key = 'ov_build_id'
);
```

Use the query when there are rejections. A mismatched build ID yields no rows.

## Adding evidence

Record the release, area, segment or point ID, relevant field, software versions and options.
Include expected and observed results, a control, the first differing stage, any workaround,
the last verified version and an issue or local test where available. Keep unknown causes
explicit. Distinguish source, schema, published conversion, extraction, this converter,
native parsing, routing behavior and test limitations.

Use [known-answer cases](cases.md) when a route can test the claim. Keep source assertions
and native fixtures for claims a route cannot settle. Recheck before marking a finding
resolved. An upstream change, a local workaround and an unexplained pass are different results.
