# Findings

## What Valhalla would need for supported external data

Each item is something this prototype ran into with 3.9.3.

| Gap | What we do today | Upstream change |
|---|---|---|
| Intermediate files are raw dumps of internal structs, which change between versions | Compile against each release, test it, and refuse any other | A documented, versioned input format at the `constructedges` stage |
| Ids must be integers, and `/route` does not return way ids at all | Number the ways, make a second `trace_attributes` call, and join to `way_map.parquet` | String external ids, returned in routes |
| Places the admin database does not cover drive on the left ([valhalla#6460](https://github.com/valhalla/valhalla/issues/6460), closed as not planned). Without a database this is everywhere, unless `use_admin_db` is also turned off: `valhalla_build_config` leaves it on. Until 2026-12-16 our builds missed that, so they all kept left. | Make the database from Overture's divisions, kept for the area around the roads. Without divisions, turn `use_admin_db` off and take the side from the config | Fall back to the side given in the data |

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
- 49,449 segments have class `unknown` and no access rule, nearly all of them from TomTom. Nothing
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

## Compared with OSM

`checks/osm.py` makes the same trips here and on Valhalla's own build from OSM, and lists the ways
only one of the two routes takes. Close agreement suggests the transform loses little. It does not say
which data is better. [Gaps](gaps.md) has the results for five cities and Massachusetts, and what
each difference comes from.

Across Massachusetts, 386 of 400 trips took the same route in about the same time (within 10% or a
minute, and half a km), with car and truck trips up to 200 km in a straight line. Of the 9 car and
truck trips that differ, 5 start or end on a track, which the two builds drive at different speeds
(see [tracktype](gaps.md#not-in-the-schema)), one goes over roads edited in OSM since Overture's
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
Paulo and Nairobi, half by car and the rest by truck, bicycle and on foot. A trip is flagged if it
takes at least 10% and a minute longer.

**2026-11-18.0 compared with 2026-10-21.0:** no trip broke and 6 got slower, 5 of them in London. There,
368 segments (20 km) went from 30 to 20 mph, including Kennington Lane and Walworth Road, which follows
edits in OSM. The release is fine.

**Does it catch a bad release?** We took 1% of connector references in Boston and gave them an id no
other segment has, so roads stop meeting there. Every column is still valid, so schema checks pass. Of
400 trips, 2 broke and 62 got slower, and the report names the lost joins. A release compared with itself shows
no change on all 400.

Limits: trips have no time of day, so rules for certain times are ignored. The report lists changes along
the old and new route, and not every one is a reason.

## Valhalla versions

We compile against each release's own headers, so changes in the layout of its structs take care of
themselves. Behavior does not: 3.8.3 compiles with a two-line change, but then ignores timed closures
and loses timed speed limits. A version counts as supported once `tests/test_tiles.py` passes on it.

## Scale

Measured on one desktop with 20 cores and 62 GB of memory, busy with other work, on release
2026-11-18.0 with infrastructure points, roundabouts and admin areas. "Texas" is a box around the
state that includes parts of its neighbors. `overture-valhalla build` prints how long each stage took.

| | Massachusetts | Texas | Lower 48 states |
|---|---|---|---|
| Segments | 1.87 million | 7.13 million | 61.9 million |
| Input file | 0.5 GB | 1.8 GB | 17.5 GB, downloaded in 5 min |
| Transform | 16 s | 52 s | 74 min, on 8 cores with DuckDB held to 12 GB |
| Valhalla's stages, with our writer | 46 s | 2 min | 1 h 41 min on 8 cores in 40 GB, or 5 h 40 min in 20 GB |
| Memory, transform | 9 GB | 19 GB, or 9 GB if limited | 16 GB |
| Memory, Valhalla's stages | 4 GB | 16 GB, or 5 GB with 4 threads | 40 GB, most of it to cache its working files |
| Scratch disk, transform | 2 GB | 8 GB, or 30 GB with memory limited | 41 GB written out |
| Scratch disk, Valhalla's stages | 4 GB | 12 GB | under 100 GB |
| Finished tiles | 0.65 GB | 2.3 GB | 21 GB |

From Massachusetts to Texas, 3.8 times the segments took 2.7 to 3.5 times as long in each stage,
except finding roundabouts, which took 6.5 times as long but is still only 6 s. Making ways and nodes takes longest (27 s for
Texas, in 20 processes), then reading the sources (8 s), finding roundabouts and giving connectors
node ids (6 s each). DuckDB uses what memory it is allowed: about 80% of the machine unless limited.

Two changes took the Texas transform from 68 to 52 seconds, with the same routes:

- **Node ids from a hash of the connector id**, instead of numbering every connector in order, which
  needed a sort and a join. If two connectors hash the same, the build hashes again with another seed.
  The same goes for splitting segments into parts for the processes: by hash, not by sorting them all.
- **Roundabouts:** only one-way segments that could be on a loop are read in full. Those that nothing
  leads into, or out of without a sharp bend, are left out first, using just the points at each end.

The lower 48 states were a box from 124.8° W to 66.9° W and 24.4° N to 49.4° N, which takes in
southern Canada and northern Mexico. On the same box, Valhalla's own build from an OSM extract took
2 h 50 min on 8 cores in 14 GB, and made 22 GB of tiles. A desktop is enough, but two stages
grew much faster than the data:

- **Giving connectors node ids and placing points** took 48 of the transform's 74 minutes. Held to
  12 GB, DuckDB spilled about 745 GB to disk.
- **Valhalla's `BuildLocalTiles`** took 3 h 51 min in 20 GB, against 5 s for Texas and 18 min on
  OSM data. It reads Valhalla's working files tile by tile. In 40 GB, with the machine less busy,
  it took 46 min, and all of Valhalla's stages 1 h 30 min rather than 5 h 16 min: the files no
  longer fit in memory. They are larger than for OSM because we write one way per edge, 126.6
  million ways against OSM's 56.3 million for about the same 127 million edges, and our ways are
  in no order of place. Numbering nodes in order of place alone changed little: on Texas in 6 GB,
  41 s rather than 47 s. Fewer, longer ways should close most of the remaining gap; not yet tried.

Routes agree. Of 520 random trips, 300 by car (a median of 1,950 km), 100 by truck, 60 by bike
and 60 on foot, 440 took within 2% of the time on OSM's tiles and 510 within 10%. Of the trips picked, five found a
route only on OSM's tiles, all to or from a ferry or a border crossing (Vancouver Island, Martha's
Vineyard, Mexicali). Valhalla's statistics put every road class in the US within 0.7% of OSM's
length.

To use less memory, add `setup = ["SET memory_limit = '8GB'"]` to the config for the transform, and
run `THREADS=4 docker compose up -d` for the tiles. With those limits Texas took 4 minutes instead of
47 seconds to transform (both before points and roundabouts were added), and Valhalla's stages about
20 seconds longer.

## Not handled yet

- Translated names, which need each country's default language. Overture's divisions don't have it.
- Updates: each change is a full rebuild.
