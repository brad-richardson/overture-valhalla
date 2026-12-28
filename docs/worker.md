# Conversion worker contract

This private format connects [preparation and assembly](runbook.md#retry-individual-parts).
A worker needs one prepared Parquet file, `plan.json` and `complete`. It can run on a
laptop without object storage, a scheduler, Valhalla or neighboring parts.

## Compatibility

The plan, each result receipt and the final build manifest carry `format` (4) and
`routing_rules` (1). Bump the former for incompatible changes to the handoff, including
schemas or ID assignment. Bump the latter for changes in routing semantics, even when
the same columns can represent them. Regenerate older checkpoints. Completed formats 2 and 3
remain readable, with a matching sorted map required for format 2.

Format 4 adds the `inferences` report and carries the segment ID and source on
`branches` so the resolver can attribute exit numbers without fetching ways.
The routing rules for a given set of resolved options are unchanged. Preparation now
defaults `infer_roundabouts` to false and saves the choice in `options.roundabouts`.

Each receipt identifies the `producer` by name and version. The manifest records
distinct producers in part order in `workers`. Preparation and assembly also
check the recorded Python source and package versions. Only run trusted workers.
Checksums detect damage but cannot establish that an implementation follows
the routing rules.

The [bundled Rust worker](worker-wheels.md) records its crate version and the
executable's SHA-256. The Python adapter verifies the input and sends options,
the part assignment and the running interpreter's digit sets to the binary.
This keeps route numbering consistent across Python Unicode versions. The
binary reads the prepared part, writes the same Parquet tables into private
staging and returns counts. The adapter checks the protocol, versions and
results before publishing. No Python road objects cross the process boundary.

## Input and IDs

Preparation assigns parts by integer division of the combined table's row ID by
100,000. A rail-only gap can leave an empty part. Use the plan's part count and
indices, since repartitioning or rebuilding can change IDs. For index `i`, open
`segments.{i:04}.parquet` literally with Hive partition discovery disabled. Verify
its SHA-256 against `files` and process rows for that part ordered by `tile, rank, id`.

The [segment columns and DuckDB types](../src/overture_valhalla/schema.py) come from
`columns()`. Preparation fills absent properties with typed nulls and normalizes
`subtype`. [The projection](../src/overture_valhalla/loader.py) adds these fields.

| Columns | Meaning |
| --- | --- |
| `source`, `rank` | Source name and zero-based position |
| `wkb` | Two-dimensional LineString bytes, longitude then latitude |
| `nodes` | Collision-checked IDs in connector order, from 1 through 2^62 |
| `points` | Matched controls with kind, x, y, tags and name, nullable list |
| `referenced`, `roundabout`, `short_tons` | Flags computed with the complete input |
| `tile`, `part` | Start tile and worker index |

For `n` parts, each owns `width = floor(2^32 / n)` way IDs. Start at
`1 + i * width`, advance once per emitted way and stop before 2^32 or the next
range. New shape node IDs start at `2^62 + 1 + i * 2^40`. Use the supplied connector
IDs unchanged. A plan with zero parts invokes no workers.

## Output and retry

Write Zstd Parquet files with the same numbered suffix, including typed empty files.
[The table definitions](../src/overture_valhalla/records.py) specify column order and
types. Emit `ways` in increasing ID order with the original segment ID, source and
start and end fractions. Preserve `shape_index` in `waynodes` and `rule_index` in
`access` and `speeds`. Also return `points`, `pieces`, `branches`, `skipped`, `inferences`
and `rules`. The last is the [projection of original turn and sign rows](../worker/src/main.rs)
with their nested types intact. Assembly resolves cross-part turns and signs, merges
reports and optionally projects a sorted map from the ways.

Publish the result's `plan.json` with `checkpoint` (the input plan digest), `part`,
versions, `producer`, `counts`, source totals in `sources` and the filename-to-SHA-256
map in `files`. Both input and result use a `complete` marker containing the lowercase
SHA-256 hex digest of the exact JSON bytes. Publish the marker last. Assembly checks
the marker, format, rules, producer fields, plan digest, index, complete file inventory
and file digests. It also checks the flat output schemas, way counts, ID order,
ranges and presence of source fields. A retry can reuse an intact result. Assemble one result per index in
numeric order, regardless of completion order.

For [split assembly](objects.md#use-a-separate-writer-host), a resolution ID identifies
a sealed JSON object with the format, routing rules, checkpoint digest and an ordered
`receipts` list of result digests. Its `files` inventory covers `restrictions`, `signs`,
`skipped` and `inferences` with the part count as their suffix. Workers emit each
[interpretation](input.md#consumer-interpretations) once per segment and reason.
The resolver alone emits `exit_number_from_bearing`. Assembly deduplicates its rows. The writer host reads those
exact attempts again and verifies the remaining tables before publishing the build.
