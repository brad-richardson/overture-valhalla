# Findings

## What Valhalla would need for supported external data

Each item is something this prototype ran into with 3.9.3.

| Gap | What we do today | Upstream change |
|---|---|---|
| Intermediate files are raw dumps of internal structs, which change between versions | Compile against one exact release and refuse any other | A documented, versioned input format at the `constructedges` stage |
| Ids must be integers, and `/route` does not return way ids at all | Number the ways, make a second `trace_attributes` call, and join to `way_map.parquet` | String external ids, returned in routes |
| With an admin database, places it does not cover drive on the left ([valhalla#6460](https://github.com/valhalla/valhalla/issues/6460), closed as not planned) | Build without an admin database; the config must state the driving side | Fall back to the side given in the data |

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
example is written. A heading without a mode applies to vehicles, not people on foot. Either the
data or the schema's wording should change, as every user of the data will meet this.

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

## Compared with OSM

`tests/compare_osm.py` makes the same 1,000 random trips here and on a stock Valhalla 3.9.3 built
from OSM. Close agreement suggests the transform loses little. It does not say which data is better.

| | Routed here / OSM | Median time difference | Median distance difference | Distance more than 10% apart |
|---|---|---|---|---|
| Car, all of Massachusetts | 998 / 999 | 1.3% | 0.0% | 2.7% |
| Truck, all of Massachusetts | 991 / 996 | 1.3% | 0.0% | 2.9% |
| Car, Boston | 1,000 / 1,000 | 3.0% | 0.0% | 4.1% |
| Bicycle, Boston, 1 to 8 km | 1,000 / 1,000 | 2.9% | 2.2% | 17.7% |
| Walking, Boston, 0.5 to 3 km | 1,000 / 1,000 | 0.1% | 0.0% | 2.1% |

Bicycle routes differ most. The ones we looked at come down to the three losses listed above: bike
lanes (Western Avenue), cycling against a one-way street (Marshall Street) and a harbor ferry that
does not take bikes. The few large differences for cars are trips that start on forest tracks around
the Quabbin Reservoir.

## Scale

Measured on one desktop with 20 cores and 62 GB of memory. "Texas" is a box around the state that
includes parts of its neighbors.

| | Massachusetts | Texas | Lower 48 states (estimate) |
|---|---|---|---|
| Segments | 1.87 million | 7.07 million | 58 million |
| Input file | 0.5 GB | 1.8 GB | 15 GB |
| Transform | 13 s | 47 s | 10 to 35 min |
| Valhalla's stages | 40 s | 3 min | 25 to 30 min |
| Memory, transform | 13 GB | 23 GB, or 9 GB if limited | whatever DuckDB is given |
| Memory, Valhalla's stages | 4 GB | 16 GB, or 5 GB with 4 threads | about 1 GB per thread |
| Scratch disk, transform | 2 GB | 8 GB, or 30 GB with memory limited | 65 to 250 GB |
| Scratch disk, Valhalla's stages | 4 GB | 12 GB | 100 GB |
| Finished tiles | 0.6 GB | 2.2 GB | 18 GB |

The estimate multiplies Texas by the number of segments and has not been tested. It suggests that a
country needs no more than a desktop, but does need about 300 GB of free disk.

To use less memory, add `setup = ["SET memory_limit = '8GB'"]` to the config for the transform, and
run `THREADS=4 docker compose up -d` for the tiles. With those limits Texas took 4 minutes instead of
47 seconds to transform, and Valhalla's stages about 20 seconds longer.

## Not handled yet

- Admin areas, so one driving side per build, no border crossings, and no translated names. Overture's
  divisions theme could supply these.
- Updates: each change is a full rebuild.
