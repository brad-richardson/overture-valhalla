-- Overture roads and ferries for Massachusetts and its surroundings. Only recent releases stay
-- online: see https://docs.overturemaps.org/release/ and change the date if this one is gone.
INSTALL spatial; LOAD spatial; INSTALL httpfs; LOAD httpfs;
SET s3_region = 'us-west-2';
COPY (
    SELECT * FROM read_parquet(
        's3://overturemaps-us-west-2/release/2026-11-18.0/theme=transportation/type=segment/*')
    WHERE subtype IN ('road', 'water')
      AND bbox.xmin >= -73.51 AND bbox.xmax <= -69.85
      AND bbox.ymin >= 41.18 AND bbox.ymax <= 42.89
) TO 'data/massachusetts.parquet';

-- Traffic signals, stop signs, gates and exits, from another Overture theme.
COPY (
    SELECT id, class, names, source_tags, geometry FROM read_parquet(
        's3://overturemaps-us-west-2/release/2026-11-18.0/theme=base/type=infrastructure/*')
    WHERE subtype IN ('transportation', 'barrier')
      AND bbox.xmin >= -73.51 AND bbox.xmax <= -69.85
      AND bbox.ymin >= 41.18 AND bbox.ymax <= 42.89
) TO 'data/massachusetts_points.parquet';
