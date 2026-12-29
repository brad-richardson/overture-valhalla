# Findings

The [routing evidence index](routing-evidence.md) connects examples from both Overture and
Valhalla to controls and follow-up checks.

## What Valhalla would need for supported external data

Each item is something this prototype ran into with 3.9.3.

| Gap | What we do today | Upstream change |
|---|---|---|
| Intermediate files are raw dumps of internal structs, which change between versions | Compile against each release, test it, and refuse any other | A documented, versioned input format at the `constructedges` stage |
| The default JSON route omits numeric way IDs | Trace the shape and look up the IDs in `way_map.parquet`. We also [tested direct Protobuf attribution](routing-evidence.md#route-segment-attribution) | String external ids, returned in routes |
| Places the admin database does not cover drive on the left ([valhalla#6460](https://github.com/valhalla/valhalla/issues/6460), closed as not planned). Without a database this is everywhere, unless `use_admin_db` is also turned off: `valhalla_build_config` leaves it on. Until 2026-12-16 our builds missed that, so they all kept left. | Make the database from Overture's divisions, kept for the area around the roads. [Check coverage](input.md#country-coverage) and use the configured side if no usable country or dependency remains | Fall back to the side given in the data |

The first is the important one: it would remove `docker/writer.cc`'s dependency on internals.

The `latest` image is built from development code. When this was written it called itself 3.9.3 too,
but its config files do not work with the 3.9.3 release. Hence the pinned digest.

## Overture data

These come from the 2026-11-18.0 release, mostly Massachusetts.

**"Last matching rule wins" gives wrong routes if taken literally.** The schema says later access
rules override earlier ones, but releases do not seem to be written that way:

| Written as | Taken literally | In Massachusetts |
|---|---|---|
| `denied: backward`, then `allowed: hgv` (or another mode, or no mode at all) | Trucks may drive the wrong way down a one-way street | 20,163 such rules. OSM agrees the street is one-way for that mode in all but 87. |
| `denied: height > X`, then `designated: hgv` | Trucks of any height may go under a low bridge | More than 350 segments |
| `denied: backward` with no mode | Nobody may walk against one-way traffic | Nearly every one-way street |

So a general `allowed` does not cancel an earlier one-way, size or time restriction here. Only a rule
with the same heading reopens a one-way street, which is how the schema's own contraflow bus lane
example is written. A heading without a mode applies to vehicles, not people on foot.

The documentation is not the problem. It says the last match wins, and that "it is important to write
more general rules before more specific ones". Releases do the opposite. Reading every Massachusetts
road literally, before and after moving rules with a heading or a vehicle size to the end of their list:

| Open, though a rule denies it | As released | Reordered |
|---|---|---|
| Trucks, the wrong way on a one-way street | 11,284 segments | 25 |
| Cars, the wrong way on a one-way street | 753 | 25 |
| Trucks over a size limit | 296 | 9 |

So writing the same rules in another order would fix nearly all of it, with no schema change. People on
foot need one more thing: `denied: backward` should say `mode: [vehicle]`.

Things in OSM that are lost on the way to Overture, and change routes:

- **Cycling both ways on one-way streets.** OSM's `oneway:bicycle=no` usually arrives as a plain
  `denied: backward`.
- **Ferry access and duration.** No ferry in Massachusetts has any access rule. In OSM, 40 of the 59
  we could match are closed to motor vehicles, and 41 have a duration.
- **Bike lanes** on roads have no field in the schema.

Smaller things:

- An `allowed` rule does not deny anyone it does not match, so a road that is only `allowed` for
  `as_private` is technically open to all. We map it to destination-only.
- Opening hours lose the separator between times: `Mo-Fr07:00-09:0016:00-18:00`. Valhalla's parser
  copes, but others may not.
- 49,045 segments in Massachusetts have class `unknown` and no access rule, nearly all of them from TomTom. Nothing
  says who may use them, so they are left out.
- Destination signs are repeated at connectors where the turn cannot be made: about 40% of those in Boston.
- Flags and levels often cover only part of a segment.

## Signals, stops and gates

Overture has these as points in the `base` theme, with nothing to say which road they are on. We
compared two ways to find out, for the same day's data in Massachusetts:

- **Overture only:** use points on exactly the same spot as a road vertex.
- **Through OSM:** from the segment's `sources` to its OSM ways, to the tagged nodes on them.

Both give the same 69,508 pairs of point and segment. 22 come only from the first and 21 only from the
second. Trips were identical on both, so there is no need for OSM here. It works because both themes
keep OSM's coordinates and, in 99.97% of the segments we checked, the direction of the OSM way.

Two things would make it safer: a link from the point to its connector or segment, and a real field for
the direction a signal faces. That is only in `source_tags` now.

The join through `sources` could supply what Overture has no field for. Of the Massachusetts roads for
cars, OSM has a lane count for 83%, bike lanes for 7%, turn lanes for 1.8%, and marks 0.5% as roundabouts.

## Turns at stop signs and signals

Valhalla makes some turns less attractive where the driver has to stop: those across oncoming traffic onto
another class of road, and from ramp to ramp. Up to 3.9.3 it looks for the sign at the far end of the road the
driver arrives on, so it mostly counts signs that they don't meet. `SIGNS=1 docker compose up -d` corrects those
turns after the build, with `docker/signs.cc`. It is off by default.

It looks at the end of the road the driver arrives on. If there is no sign, it looks further back, because a
crosswalk cuts the road in pieces and the sign then sits on the piece before. It goes back up to 30 m, and never
past a node where another road for cars joins. Nothing else in the tiles changes.

We checked every such turn against OSM's own nodes, on tiles built from Overture 2026-11-18.0:

| Turns where the driver meets a sign | Turns | Right without it | Right with it |
|---|--:|--:|--:|
| Boston | 3,734 | 6% | 95% |
| London | 2,686 | 20% | 91% |
| Massachusetts | 32,457 | 10% | 96% |

Of the turns without a sign, 99.9% or more are right with it, and 98.5% to 99.3% without. Left out:
1% to 2% of the turns, which we could not match to OSM, and up to 1% where OSM doesn't make clear who a sign is for.

**Routes:** of 21,968 car trips in the three areas, 1,217 (5.5%) take another way. No trip lost its route. In 95%
the new way costs no more than the old one when every sign in OSM is counted. Whether the new ways are better in
the real world we can't say: we have no travel times for them.

**What it still gets wrong:**

- A signal on the cut itself counts for both directions, because tiles don't keep which way it faces.
- Tiles don't say where on a road a sign is, so one far back on the piece before a crosswalk counts too.
- Where one piece has two signs, Valhalla keeps only one.
- Signs more than 30 m behind a cut are missed. Looking further finds a few more and adds more wrong ones.

## Compared with OSM

`checks/osm.py` makes the same trips here and on Valhalla's own build from OSM, and lists the ways
only one of the two routes takes. [The results](gaps.md#how-we-measured) cover five cities
and Massachusetts.

Across Massachusetts, 386 of 400 trips raised no flag in the [original time and distance
comparison](what-works.md#comparing-trips). Car and truck trips reached 200 km in a straight line. Of the 9 car and
truck trips that differ, 5 start or end on a track, which the two builds drive at different speeds
(see [tracktype](gaps.md#19-how-rough-a-track-is)), one goes over roads edited in OSM since Overture's
release, and 3 take another route of about the same time.

An earlier comparison, 1,000 random trips against OSM of 2026-11-01 with no admin areas on either side:

| | Routed here / OSM | Median time difference | without points | Time more than 10% apart | without points |
|---|---|---|---|---|---|
| Car, Boston | 1,000 / 1,000 | 1.2% | 2.9% | 1.4% | 4.1% |
| Car, across Massachusetts | 1,000 / 1,000 | 0.9% | 1.4% | 2.3% | 3.8% |
| Truck, across Massachusetts | 996 / 995 | 0.9% | 1.5% | 2.7% | 4.2% |
| Walking, Boston, 0.5 to 3 km | 1,000 / 1,000 | 0.0% | 0.0% | 3.9% | 4.0% |
| Bicycle, Boston, 1 to 8 km | 1,000 / 1,000 | 2.4% | 2.7% | 20.3% | 18.0% |

"Points" are the signals, stops, gates and exits above. Median distance differs by 0.0%, except 2.0% for
bicycles. Those differ most, for reasons listed above: bike lanes (Western Avenue), cycling against a
one-way street (Marshall Street) and a harbor ferry that does not take bikes.

## Release check

`checks/release.py` makes 2,000 fixed trips on two releases: 400 each in Boston, London, Zurich, São
Paulo and Nairobi, half by car and the rest by truck, bicycle and on foot.

The release and OSM reports both show which trips each build could route. For trips that routed
on both, the reports count changes in time, distance and shape independently. For example, a
detour can count as both slower and longer.

- **Within limits** means time and distance both stayed within their limits. Each limit is 10%
  of the baseline value, with a minimum of one minute for time and half a kilometer for distance.
  The earlier release or the OSM build is the baseline.
- **Shape changed** means the exact sequence of coordinates returned by Valhalla changed. Even
  two routes on the same road can differ in how many points describe a curve.
- **Median time difference** uses absolute percentage changes for trips with a positive baseline time.

The [monthly job](../.github/workflows/release-check.yml) asks for review if more than 2% of
trips in a city for one mode become unreachable or more than 5% get slower beyond the time limit.

**2026-11-18.0 compared with 2026-10-21.0:** no trip broke and 6 got slower, 5 of them in London. There,
368 segments (20 km) went from 30 to 20 mph, including Kennington Lane and Walworth Road, which follows
edits in OSM. No review threshold was crossed.

### Test the check with disconnected roads

Run the [connector experiment](../checks/connectors.py) from a checkout with Docker and uv.

```bash
uv run python checks/connectors.py --city boston
```

It routes all 400 trips twice on the same inputs. Then it copies the roads and gives about 1%
of connector references an ID unique to that segment and position. Roads can stop meeting even
though every column still passes schema checks. The sample depends on the segment ID and
position in its connector list, so changing the file order leaves the sample unchanged.

Look in `build/check/connectors/{control,disconnected}/` for Markdown and JSON reports.
The experiment succeeds when at least one control trip routes, every control result repeats
and the changed network crosses a review threshold. Use `--out` for a fresh folder on each run.
Pass `--release` to choose a release or `--extract` to reuse a cached city directory containing
the four Parquet inputs from the monthly check. Keep that directory in place while using the
example configurations. The experiment links to the unchanged inputs.

On Boston data from 2026-11-18.0, all 400 control trips matched. After isolating 4,839 references,
one trip became unreachable and 74 slowed beyond the time limit. The report found fewer joins on
all 75 affected trips. Different samples can give different counts.

These trips have no time of day, so timed rules are outside the check. Changes along the old and
new routes give leads to investigate. For example, a segment ID can disappear when a road is split.

### Trips with a known answer

The monthly check also runs [known-answer cases with tile coverage](cases.md#compare-the-source-and-the-tiles)
on the candidate. Run `uv run python checks/expected.py` to try the [individual cases](../checks/expected.toml).
See [how to add a case](cases.md) for directed turns in Nairobi, truck weights in London
and a tunnel closure tested before and during its local time window.
The check compares the route's shape and length with the requested stretch of road. A detour must
reach the other end. Missing routes, missing segments and inconclusive geometry need review. Two
nearby roads can fall within the same five-meter corridor, so the check alone cannot prove which
road was used.

An issue link gives context. Only the specific outcome recorded in `known_failure` is excused on
the Overture build. The report also highlights cases that start passing again.

## Valhalla versions

We compile against each release's own headers, so changes in the layout of its structs take care of
themselves. Behavior does not: 3.8.3 compiles with a two-line change, but then ignores timed closures
and loses timed speed limits. See the [compatibility checks](runbook.md#valhalla-compatibility) for each supported release.

## Scale

Measured on one desktop with 20 cores and 62 GB of memory, busy with other work, on release
2026-11-18.0 with infrastructure points, roundabouts and admin areas. "Texas" is a box around the
state that includes parts of its neighbors. `overture-valhalla build` prints how long each stage took.

| | Massachusetts | Texas | Lower 48 states |
|---|---|---|---|
| Segments | 1.87 million | 7.13 million | 61.9 million |
| Input file | 0.5 GB | 1.8 GB | 17.5 GB, downloaded in 5 min |
| Transform | 16 s | 52 s | 25 min, on 8 cores with DuckDB held to 12 GB |
| Valhalla's stages, with our writer | 46 s | 2 min | 1 h 13 min on 8 cores in 20 GB |
| Memory, transform | 9 GB | 19 GB, or 9 GB if limited | 16 GB |
| Memory, Valhalla's stages | 4 GB | 16 GB, or 5 GB with 4 threads | 20 GB, as much as it was given |
| Scratch disk, transform | 2 GB | 8 GB, or 30 GB with memory limited | 33 GB written out |
| Scratch disk, Valhalla's stages | 4 GB | 12 GB | under 100 GB |
| Finished tiles | 0.65 GB | 2.3 GB | 21 GB |

From Massachusetts to Texas, 3.8 times the segments took 2.7 to 3.5 times as long in each stage,
except finding roundabouts, which took 6.5 times as long but is still only 6 s. Making ways and nodes takes longest (27 s for
Texas, in 20 processes), then reading the sources (8 s), finding roundabouts and giving connectors
node ids (6 s each). DuckDB uses what memory it is allowed: about 80% of the machine unless limited.

These changes made the transform faster, with the same routes:

- **Node ids from a hash of the connector id**, instead of numbering every connector in order, which
  needed a sort and a join. If two connectors hash the same, the build hashes again with another seed.
  The same goes for splitting segments into parts for the processes: by hash, not by sorting them all.
- **Roundabouts:** only one-way segments that could be on a loop are read in full. Those that nothing
  leads into, or out of without a sharp bend, are left out first, using just the points at each end.
- **Writing segments out in the order they came in**, one file, rather than a file for each process.
  Overture's files are already in order of place. On Texas held to 6 GB this step went from 143 s
  to 20 s, and the whole transform from 5 min 5 s to 3 min 6 s.
- **One way for each run of a segment that is alike all along**, rather than one for each edge. Each
  way still belongs to one segment, so `way_map` still leads from every edge back to its segment
  and the part of it the edge covers. Massachusetts went from 3.8 million ways to 2.0 million, and
  Valhalla's stages from 129 s to 38 s with the same routes.

The lower 48 states were a box from 124.8° W to 66.9° W and 24.4° N to 49.4° N, which takes in
southern Canada and northern Mexico. On the same box, Valhalla's own build from an OSM extract took
2 h 50 min on 8 cores in 14 GB, and made 22 GB of tiles; reading the PBF file was 1 h 33 min of it.
From Overture's files, the transform and the tiles together take 1 h 38 min on a desktop.

- **The transform** spends 3 min reading the sources, 1 min finding roundabouts, 7 min giving
  connectors node ids and placing points, and 13 min making ways, the Python part, in 8 processes.
  Peak memory was 16 GB.
- **The tiles** take 13 min for our writer to write Valhalla's working files, then 60 min in
  Valhalla's own stages, against 1 h 19 min for the same stages on OSM data, after its 1 h 33 min
  reading the PBF file. The way joining above made the difference: 69.1 million ways rather than
  126.6 million (OSM has 56.3 million), in order of place. Before, Valhalla's stages took 5 h 40 min in 20 GB, nearly 4 h of it in
  `BuildLocalTiles`, which reads the working files tile by tile and thrashed once they no longer fit
  in memory; it now takes 5 min.

Routes agree. Of 728 random trips, 720 are possible on both sets of tiles: 418 by car (a median of
1,910 km), 134 by truck, 84 by bike and 84 on foot. Of those, 615 took within 2% of the time on OSM's
tiles and 707 within 10%. Three trips are possible on neither, and five only on OSM's tiles, all to or
from a ferry or a border crossing (Vancouver Island, Martha's
Vineyard, Mexicali). Valhalla's statistics put every road class in the US within 0.7% of OSM's
length. The same trips on the tiles from joined ways gave the same counts within three trips; the
few that changed are long car trips from Mexico where Valhalla's search, which is not exact over
1,000 km, settled on another border crossing.

`checks/edges.py` compares the two sets of tiles edge by edge. In the lower 48, 92% of OSM's
16.3 million km of edges have one with the same two ends in ours. What differs most is listed in
[gaps](gaps.md); the largest gaps are road numbers, lane counts, bare-ground surfaces, bike networks and route
direction.

To use less memory, add `setup = ["SET memory_limit = '8GB'"]` to the config for the transform, and
run `THREADS=4 docker compose up -d` for the tiles. With those limits Texas took 4 minutes instead of
47 seconds to transform (both before points and roundabouts were added), and Valhalla's stages about
20 seconds longer.

## Not handled yet

- Translated names, which need each country's default language. Overture's divisions don't have it.
- Updates: each change is a full rebuild.
