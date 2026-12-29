# Can other themes recover roundabouts?

**Occasionally, on bridges.** In three city extracts from Overture 2026-12-16.0,
35 road segments shared at least one source way with a Base feature carrying
`junction=roundabout`. Every match came from a bridge in `base.infrastructure`.
Only eight segments missed by the optional [loop detector](gaps.md#inferred-roundabouts)
had this evidence for the entire segment. Keep the detector opt-in and use the
join to investigate individual examples. A routing build needs no extra layers.

## What matched

The [release catalog](https://stac.overturemaps.org/2026-12-16.0/catalog.json)
links to [schema 2.1.0](https://github.com/OvertureMaps/schema/releases/tag/overture-schema-v2.1.0).
It has no roundabout flag. Four Base types carry `source_tags` from the underlying
map. A road on a bridge can share the original OpenStreetMap way with the bridge
feature. Join on the exact way **and version** in `sources.record_id`. Require
`dataset = 'OpenStreetMap'` and an empty `property` on both sides to exclude
property-specific sources such as route relations. Segment and bridge IDs differ.

| City | Reference roundabout segments | Found by loop detector within reference | With Base evidence | With Base evidence and missed by detector | Of those, entire segment covered |
|---|---:|---:|---:|---:|---:|
| Boston | 359 | 278 | 6 | 2 | 0 |
| London | 894 | 569 | 23 | 12 | 8 |
| Nairobi | 810 | 187 | 6 | 6 | 0 |
| Total | 2,063 | 1,034 | 35 | 20 | 8 |

Counts are distinct Overture road segment IDs per [city box](../checks/regions.toml).
To construct the reference, we matched source ways by ID and version to
highways tagged `junction=roundabout` in the 2026-11-30 OSM extracts. All 35
Base hits also matched the reference. The two datasets share OSM ancestry.
This measures how often the original tag is recoverable, without establishing
real-world accuracy. Unmatched versions and roads from other providers cannot
contribute to that reference.

- Boston segment `95a36f0b-4259-4482-a649-3f2a5141ccaf` matches
  `w80676224@22` only from fraction 0.476 to 0.880. Applying the tag to the
  entire segment would extend it beyond the evidence.
- London segment `8eef284f-54d5-4f7d-bd25-ff8ea089bb06` has two matching ways
  that meet at fraction 0.641688844. Of 17 fully covered segments, 15 have a
  single match and two have adjoining ranges covering the full line.
- None of the six matched Nairobi bridge ways had an explicit `oneway` tag.
  A partial bridge match alone cannot supply a complete directed loop.

We also tried proximity. None of the six `base.land_use` features classified as
`traffic_island` were within 30 m of a reference segment. Of 21 Places features
whose primary name contained “roundabout” (case insensitive), one was that close.
We measured minimum geometry distance in local UTM coordinates (19N, 30N and
37S respectively). A named business or nearby island cannot tell us which
connected roads form the loop or which direction to permit.

## Other interpretations

We joined [conversion decisions](input.md#consumer-interpretations) to the same
Base matches by segment ID. A hit below means at least one matching way carries
the listed tag, even when it covers only part of a segment. These counts give
leads to check against the affected stretch of road.

| Decision | Original tag sought | Segments with tag / segments with decision |
|---|---|---:|
| Private access treated as destination access | `access=private` | 295 / 24,525 |
| Directional ban preserved after an allowance | `oneway=yes` | 254 / 6,528 |
| Walking exempted from one-way travel | `oneway:foot=no` | 8 / 43,855 |
| Vehicle limit preserved after an allowance | Any of `maxheight`, `maxwidth`, `maxlength`, `maxweight` | 5 / 173 |
| Combined vehicle conditions interpreted separately | Two or more of those keys on one way | 4 / 31 |

For example, London segment `fa5b7c59-3f05-45cb-984a-a73a3e4a3df1` shares
`w23068615@18` with a bridge carrying both `maxwidth=6'6"` and `maxweight=3`.
This is a useful control for separate restrictions. An `access=private` tag
can confirm the original classification but does not settle how to model
private trips in Valhalla. Missing tags give no evidence either way.

Exit numbers are a different problem. The converter already reads
`ref:left` and `ref:right` from Base motorway junction points. None of the eight
segments assigned an exit number by bearing in these extracts had a matching
Base way with tags. The point still leaves us to identify the outgoing branch.
Division norms in this release supply driving side, useful for the orientation
test, but contain no local circulation rules.

## Repeat the join

Run the following DuckDB SQL in a city directory from
[the release check](../checks/release.py), with `selection.json` and the original
`segments.parquet`. The four Base scans require network access while the
release is online. The usual point extract omits bridges. Use a bounding box
extract and the same release for every layer.

```sql
LOAD httpfs;
SET s3_region='us-west-2';
SET VARIABLE root = (SELECT 's3://overturemaps-us-west-2/release/' || release ||
    '/theme=base/type=' FROM read_json_auto('selection.json'));
SET VARIABLE bounds = (SELECT box FROM read_json_auto('selection.json'));

CREATE TEMP TABLE matches AS
WITH base AS (
    SELECT sources, class, source_tags, bbox FROM read_parquet(getvariable('root') || 'infrastructure/*')
    UNION ALL
    SELECT sources, class, source_tags, bbox FROM read_parquet(getvariable('root') || 'land_use/*')
    UNION ALL
    SELECT sources, class, source_tags, bbox FROM read_parquet(getvariable('root') || 'land/*')
    UNION ALL
    SELECT sources, class, source_tags, bbox FROM read_parquet(getvariable('root') || 'water/*')
), tags AS (
    SELECT unnest(sources) AS src, class, source_tags FROM base
    WHERE bbox.xmin <= getvariable('bounds')[3] AND bbox.xmax >= getvariable('bounds')[1]
      AND bbox.ymin <= getvariable('bounds')[4] AND bbox.ymax >= getvariable('bounds')[2]
), roads AS (
    SELECT id, unnest(sources) AS src FROM 'segments.parquet' WHERE subtype='road'
)
SELECT r.id, r.src.record_id AS way, r.src."between" AS span, t.class, t.source_tags AS tags
FROM roads r JOIN tags t ON r.src.record_id = t.src.record_id
WHERE r.src.dataset='OpenStreetMap' AND t.src.dataset='OpenStreetMap'
  AND r.src.property='' AND t.src.property=''
  AND regexp_full_match(r.src.record_id, 'w[0-9]+@[0-9]+');

SELECT id, way, span, class FROM matches
WHERE tags['junction']='roundabout' ORDER BY id, way;
```

A null `span` means the whole segment. For multiple rows, inspect the union of
the ranges. The last query returns one row per matching source pair. Count
distinct segment IDs for the table above. To check another interpretation,
join `matches.id` to `out/inferences.parquet` on `segment_id` and filter by
`reason`. For the loop comparison, run with `infer_roundabouts = true` and
look for `roundabout_from_geometry`.

The optional reference comparison uses `osmium tags-filter -R CITY.osm.pbf
w/highway -f opl`. Select ways carrying `junction=roundabout`, construct
`w<ID>@<version>` from the first two fields and join to the same road sources
before joining Base. Keep the original release and reference dates with the
results.
