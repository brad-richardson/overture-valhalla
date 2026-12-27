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

## Valhalla and the native writer

| Observation | Evidence and scope | Control or next check |
|---|---|---|
| Stop signs and signals | [Turn tests](../tests/test_signs.py) and [measurements](findings.md#turns-at-stop-signs-and-signals) document which end of the approach contributes a sign through 3.9.3. The optional `SIGNS=1` pass changes turn attributes. | Hold the input fixed. Test a sign at the junction, at the far end, behind a crosswalk, and absent. Record stock behavior separately from the optional pass on each version. |
| Time parsing | With 3.9.3, the writer received empty parser results for the London and São Paulo access rows below. These rules were omitted. A parser can also accept only part of a value. | Test valid wall-clock hours alongside unsupported or malformed values. Compare timed routes before and during the window with the same time zone database. |
| Incomplete admin coverage | [The build findings](findings.md#what-valhalla-would-need-for-supported-external-data) describe fallback driving side with and without an admin database. | Exercise right- and left-driving areas, an uncovered point and a border. Check the same inputs after a version upgrade. |
| External data interface | The writer compiles against Valhalla internals. Returning original segment IDs requires tracing the route shape and consulting a matching map. | Keep [version checks](runbook.md#valhalla-compatibility) and reject a mismatched build ID. Track API requests separately from data fidelity. |

### Stop signs at tile boundaries

[Valhalla #6671](https://github.com/valhalla/valhalla/issues/6671) and
[the proposed fix #6672](https://github.com/valhalla/valhalla/pull/6672) track the direction
used to compute stop impact, including an approach that crosses a tile boundary. The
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
can refer to the same segment. The writer checks the build ID of the verified way map and
requires exactly one match for each rejected way.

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
