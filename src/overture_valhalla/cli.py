import argparse
import json
import sys
import tomllib
from pathlib import Path

from .loader import SchemaError, build, convert_part, resume
from .lookup import ValhallaError, geojson, http, route

# The background map comes from OpenFreeMap, which needs no key. Nothing is sent anywhere else. The map
# brings its own credit. We add the route's, and `compact: false` keeps it visible on small screens.
PAGE = """<!DOCTYPE html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Route</title>
<link rel="stylesheet" href="https://unpkg.com/maplibre-gl@5.6.0/dist/maplibre-gl.css">
<script src="https://unpkg.com/maplibre-gl@5.6.0/dist/maplibre-gl.js"></script>
<style>html, body, #map { height: 100%; margin: 0 }</style>
<div id="map"></div>
<script>
const route = ROUTE;
const bounds = new maplibregl.LngLatBounds();
for (const f of route.features)
  for (const p of f.geometry.type === "Point" ? [f.geometry.coordinates] : f.geometry.coordinates)
    bounds.extend(p);
const map = new maplibregl.Map({container: "map", bounds, fitBoundsOptions: {padding: 60},
  style: "https://tiles.openfreemap.org/styles/positron", attributionControl: {compact: false,
    customAttribution: `Route: © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap
      contributors</a>, <a href="https://overturemaps.org">Overture Maps Foundation</a>`}});
map.addControl(new maplibregl.NavigationControl());
map.on("load", () => {
  map.addSource("route", {type: "geojson", data: route});
  map.addLayer({id: "line", type: "line", source: "route", filter: ["==", "$type", "LineString"],
    layout: {"line-join": "round", "line-cap": "round"},
    paint: {"line-color": "#1565c0", "line-width": 5, "line-opacity": 0.8}});
  map.addLayer({id: "turns", type: "circle", source: "route", filter: ["==", "$type", "Point"],
    paint: {"circle-radius": 5, "circle-color": "#fff", "circle-stroke-width": 2,
      "circle-stroke-color": "#1565c0"}});
  map.on("click", "turns", e => new maplibregl.Popup().setLngLat(e.lngLat)
    .setText(e.features[0].properties.instruction).addTo(map));
});
</script>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(prog="overture-valhalla")
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo", help="compare driving and walking around a street closure")
    d.add_argument("--out", type=Path, default=Path("build/closure-demo"), help="new output folder")
    e = sub.add_parser("explore", help="pick points and inspect routes on one or two local builds")
    e.add_argument("before", type=Path, nargs="?", default=Path("build"), help="build folder")
    e.add_argument("after", type=Path, nargs="?", help="second build folder to compare")
    e.add_argument("--port", type=int, default=0, help="loopback port (default: automatic)")
    b = sub.add_parser("build", help="validate sources and write tile builder input")
    b.add_argument("config", type=Path)
    b.add_argument("--out", type=Path, default=Path("build"))
    b.add_argument("--checkpoint", type=Path, help="save prepared inputs in a new folder")
    prepare = sub.add_parser("prepare", help="save a checkpoint without converting any parts")
    prepare.add_argument("config", type=Path)
    prepare.add_argument("--out", type=Path, required=True, help="new checkpoint directory")
    worker = sub.add_parser("convert-part", help="convert one checkpoint part independently")
    worker.add_argument("checkpoint", type=Path)
    worker.add_argument("index", type=int, help="zero-based part number")
    worker.add_argument("--parts", type=Path, required=True, help="directory for completed parts")
    again = sub.add_parser("resume", help="restart conversion from prepared local inputs")
    again.add_argument("checkpoint", type=Path)
    again.add_argument("--out", type=Path, required=True, help="new output directory")
    again.add_argument("--parts", type=Path, help="reuse verified parts and save missing ones here")
    for command in (b, again):
        command.add_argument(
            "--no-way-map",
            dest="export_map",
            action="store_false",
            help="keep segment attribution on ways only and skip the sorted Parquet export",
        )
    for command in (b, again, prepare):
        command.add_argument("--scratch", type=Path, help="parent directory for DuckDB work files")
    c = sub.add_parser("compare", help="compare trips on two build configurations")
    c.add_argument("before", type=Path, help="baseline TOML")
    c.add_argument("after", type=Path, help="candidate TOML")
    c.add_argument("trips", type=Path, help="CSV of trips")
    c.add_argument("--trip", metavar="ID", help="run a single trip")
    c.add_argument("--out", type=Path, default=Path("build/comparison"), help="new output folder")
    c.add_argument(
        "--report-only",
        action="store_true",
        help="exit successfully even when a threshold is crossed",
    )
    check = sub.add_parser("check-attribution", help="compare route edges with shape matching")
    check.add_argument("trips", type=Path, help="CSV of trips")
    check.add_argument("--trip", metavar="ID", help="run a single trip")
    r = sub.add_parser("route", help="travel between points and show the original segment ids")
    r.add_argument("coords", type=float, nargs="+", metavar="LON LAT")
    r.add_argument("--mode", default="auto", help="auto, bicycle, pedestrian, truck, bus...")
    attribution = r.add_mutually_exclusive_group()
    attribution.add_argument(
        "--no-segments",
        dest="way_map",
        action="store_const",
        const=None,
        help="route without looking up segment IDs",
    )
    default = Path("build/way_map.parquet")
    if not default.exists() and default.with_name("manifest.json").exists():
        default = default.parent
    for command, group in ((r, attribution), (check, check)):
        command.add_argument("--url", default="http://127.0.0.1:8190")
        group.add_argument(
            "--way-map", help="build folder, manifest.json, local Parquet path or HTTP(S) URL"
        )
        command.set_defaults(way_map=default)
    r.add_argument("--json", action="store_true", help="print the full response")
    r.add_argument("--map", type=Path, metavar="FILE.html", help="also draw the route on a map")
    args = parser.parse_args()
    try:
        if args.cmd == "explore":
            from .explore import run

            run([args.before, args.after] if args.after else [args.before], args.port)
            return 0
        if args.cmd == "check-attribution":
            from .attribution import check
            from .compare import read_trips

            trips = read_trips(args.trips)
            if args.trip is not None:
                trips = [t for t in trips if t.id == args.trip]
                if not trips:
                    raise SchemaError(f"unknown trip ID {args.trip!r}")
            print(json.dumps(check(http(args.url), args.way_map, trips), indent=2))
            return 0
        if args.cmd == "compare":
            from .validation import run

            return run(args)
        if args.cmd == "demo":
            from .demo import run

            run(args.out)
            return 0
        return (
            _build(args)
            if args.cmd in ("build", "resume", "prepare", "convert-part")
            else _route(args, parser)
        )
    except (OSError, SchemaError, ValhallaError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2 if args.cmd == "compare" else 1


def _build(args) -> int:
    try:
        if args.cmd == "prepare":
            result = build(args.config, args.out, scratch=args.scratch, prepare_only=True)
            print(f"checkpoint: {args.out} ({result['parts']} parts)")
            return 0
        if args.cmd == "convert-part":
            convert_part(args.checkpoint, args.index, args.parts)
            print(f"part: {args.parts / f'{args.index:04}'}")
            return 0
        if args.cmd == "resume":
            result = resume(
                args.checkpoint,
                args.out,
                scratch=args.scratch,
                cache=args.parts,
                export_map=args.export_map,
            )
        else:
            result = build(
                args.config,
                args.out,
                save=args.checkpoint,
                scratch=args.scratch,
                export_map=args.export_map,
            )
    except tomllib.TOMLDecodeError as exc:
        raise SchemaError(f"{args.config}: {exc}") from exc
    print(f"manifest: {args.out / 'manifest.json'}")
    print("segments used")
    for source, n in result.pop("rows"):
        print(f"  {source:<50}{n:>12,}")
    enabled = result.pop("infer_roundabouts")
    print(f"roundabout inference: {'on' if enabled else 'off'}")
    inferences = result.pop("inferences")
    skipped = result.pop("skipped")
    seconds = result.pop("seconds")
    for label, value in result.items():
        print(f"{label:<52}{value:>12,}")
    if inferences:
        print(
            f"segments with interpretations during conversion, including later overrides (ids in {args.out / 'inferences.parquet'})"
        )
        for reason, n in inferences:
            print(f"  {reason:<50}{n:>12,}")
    if skipped:
        print(f"segments with something left out (ids in {args.out / 'skipped.parquet'})")
        for reason, n in skipped:
            print(f"  {reason:<50}{n:>12,}")
    print("seconds")
    for stage, n in seconds.items():
        print(f"  {stage:<50}{n:>12,.1f}")
    return 0


def _route(args, parser) -> int:
    if len(args.coords) < 4 or len(args.coords) % 2:
        parser.error("give at least two points, each as LON LAT")
    points = list(zip(args.coords[::2], args.coords[1::2]))
    result = route(http(args.url), args.way_map, points, args.mode)
    if args.map:
        # `<` could end the script early, should a street name have one.
        found = json.dumps(geojson(result)).replace("<", "\\u003c")
        args.map.write_text(PAGE.replace("ROUTE", found), encoding="utf-8")
        print(f"map: {args.map}", file=sys.stderr)
    if args.json:
        print(json.dumps(result))
        return 0
    summary = result["trip"]["summary"]
    print(f"{summary['length']:.2f} km, {summary['time'] / 60:.1f} min")
    for leg in result["trip"]["legs"]:
        for m in leg["maneuvers"]:
            print(f"  {m['length']:>6.2f} km  {m['instruction']}")
    if args.way_map is None:
        return 0
    print("segments")
    for s in result["segments"]:
        print(f"  {s['source']:<12}{s['id']}")
    return 0
