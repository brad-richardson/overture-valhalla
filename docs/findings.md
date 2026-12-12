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

- Access rules are "last match wins", and an `allowed` rule does not deny anyone it does not match.
  So a road tagged only `allowed` for `as_private` is technically open to all. We map it to
  Valhalla's destination-only, so routes do not cut through.
- There are no traffic signals or stop signs. An earlier experiment found this explains about half
  of the 3% difference in Boston trip times compared with OSM.
- Flags such as `is_under_construction` often cover part of a segment, so they need cuts too.

## Not handled yet

- **Other modes.** Bikes have no access, footpaths are left out, and trucks, buses and taxis get the
  same access as cars. Use `auto` costing only.
- Turn restrictions that pass through more than one connector (331 segments in Boston).
- Rules that depend on time of day, vehicle size, or who is driving.
- Admin areas and time zones, so no `date_time` requests and one driving side per build.
- Route numbers, destination signs, lanes, and names that apply to part of a segment.
- Updates: each change is a full rebuild.
- Scale: only metro areas have been run. Segments are read in batches, but connector ids stay in
  memory, and the flatten step is single-threaded Python.
