"""Compare local configurations and write the same reports as the monthly release check."""

import csv
import json
import math
import sys
import tomllib
from pathlib import Path

import duckdb

from .compare import (
    KM,
    SECONDS,
    SHARE,
    Change,
    Made,
    alarms,
    compare,
    distance_changed,
    read_trips,
    report,
    summary,
)
from .loader import SchemaError, build
from .lookup import ValhallaError, _decode
from .runtime import VERSION, build_image


def metadata(folder: Path) -> dict:
    """Include source hashes but leave the long list of intermediate files in the manifest."""
    data = json.loads((folder / "manifest.json").read_text())
    return {k: v for k, v in data.items() if k != "files"}


def _meters(a, b):
    x, y = map(math.radians, a)
    lon, lat = map(math.radians, b)
    h = math.sin((lat - y) / 2) ** 2 + math.cos(y) * math.cos(lat) * math.sin((lon - x) / 2) ** 2
    return round(12742000 * math.asin(math.sqrt(min(1, h))), 1)


def _route(made: Made | None, trip):
    if not made:
        return None
    line = [p for shape in made.shapes for p in _decode(shape)]
    if not line:
        raise ValhallaError(f"{trip.id}: invalid route geometry")
    return {
        "seconds": made.seconds,
        "km": made.km,
        "segments": made.segments,
        "start": line[0],
        "end": line[-1],
        "start_offset_m": _meters(trip.start, line[0]),
        "end_offset_m": _meters(trip.end, line[-1]),
    }


def result(c: Change) -> dict:
    both = c.old is not None and c.new is not None
    return {
        **c.trip._asdict(),
        "kind": c.kind,
        "distance_changed": distance_changed(c.old, c.new) if both else None,
        "shape_changed": c.old.shapes != c.new.shapes if both else None,
        "before": _route(c.old, c.trip),
        "after": _route(c.new, c.trip),
        "divergence": c.divergence,
        "line_matches": [{"before": s, "after": u} for s, u in c.matches],
        "observations": [{"segment": key, "changes": words} for key, words in c.causes],
    }


def _endpoints(row: dict) -> list[str]:
    def point(pair):
        return f"{pair[0]:.6f}, {pair[1]:.6f}"

    lines = [
        "",
        f"### Trip {_cell(row['id'])} · {row['mode']}",
        "",
        "| Points | Start (lon, lat) | End (lon, lat) |",
        "|---|---|---|",
        f"| Requested | {point(row['start'])} | {point(row['end'])} |",
    ]
    for stage in ("before", "after"):
        if route := row[stage]:
            coords = [
                f"{point(route[key])} ({route[key + '_offset_m']:.1f} m away)"
                for key in ("start", "end")
            ]
            lines.append(f"| {stage.title()} | {coords[0]} | {coords[1]} |")
        else:
            lines.append(f"| {stage.title()} | No route | — |")
    if row["depart"]:
        lines += ["", f"Requested departure at the origin · {row['depart']}"]
    return lines


def _table(data: dict) -> dict:
    rows = {
        "Build ID": data["build_id"],
        "Config": data["config_sha256"][:12],
        "Python source": data["python_source_sha256"][:12],
    }
    rows.update(data["versions"])
    rows.update({k: v for k, v in data["options"].items() if k != "roundabouts"})
    for i, source in enumerate(data["sources"], 1):
        rows[f"Source {i}"] = (
            f"{source['name']} ({source['type']}) " + source.get("sha256", "no hash")[:12]
        )
    for key, label in (
        ("segments_by_source", "Segments"),
        ("skipped_by_reason", "Skipped"),
        ("counts", "Count"),
    ):
        rows.update({f"{label} · {name}": n for name, n in data["coverage"][key].items()})
    return rows


def _cell(value):
    return str(value).replace("|", "&#124;").replace("\n", " ")


def _source_access(pair: tuple[dict, dict]) -> list[str]:
    def counts(data):
        return {
            (i, src["name"], key): value
            for i, src in enumerate(data["sources"], 1)
            for key, value in src.get("access", {}).get("counts", {}).items()
        }

    left, right = map(counts, pair)
    if not left and not right:
        return []
    rows = [
        "",
        "Source patterns before replacements and overlays. Counts overlap and do not trigger trip alarms.",
        "",
        "| Segment source | Access check | Before | After |",
        "|---|---|---:|---:|",
    ]
    for key in left | right:
        rank, name, check = key
        rows.append(
            f"| {rank} · {_cell(name)} | {_cell(check)} | {left.get(key, '—')} | {right.get(key, '—')} |"
        )
    return rows


def _admin_coverage(pair: tuple[dict, dict]) -> list[str]:
    left, right = (data["coverage"].get("admins", {}).get("counts", {}) for data in pair)
    if not left and not right:
        return []
    rows = [
        "",
        "Country coverage at sampled segment ends before conversion. Shared endpoints can repeat.",
        "",
        "| Admin check | Before | After |",
        "|---|---:|---:|",
    ]
    for key in left | right:
        rows.append(f"| {_cell(key)} | {left.get(key, '—')} | {right.get(key, '—')} |")
    return rows


def _provenance(area: str, pair: tuple[dict, dict]) -> list[str]:
    left, right = map(_table, pair)
    before, after = (data["coverage"].get("inferences_by_reason") for data in pair)
    rows = [
        "",
        f"### {area}",
        *_source_access(pair),
        *_admin_coverage(pair),
        "",
        "| Consumer interpretation | Before | After |",
        "|---|---:|---:|",
    ]
    states = ["on" if data["options"]["roundabouts"] else "off" for data in pair]
    rows.append(f"| Roundabout inference | {states[0]} | {states[1]} |")
    for reason in sorted(set(before or {}) | set(after or {})):
        values = ["—" if counts is None else counts.get(reason, 0) for counts in (before, after)]
        rows.append(f"| {_cell(reason)} | {values[0]} | {values[1]} |")
    rows.extend(["", "| Build detail | Before | After |", "|---|---|---|"])
    for key in left | right:
        if key != "Build ID" and left.get(key) == right.get(key):
            continue
        rows.append(
            f"| {_cell(key)} | {_cell(left.get(key, '—'))} | {_cell(right.get(key, '—'))} |"
        )
    return rows


def save(
    folder: Path,
    results: dict[str, list[Change]],
    builds: dict[str, tuple[dict, dict]],
    old="before",
    new="after",
    *,
    title=None,
) -> str:
    """Save every observation in JSON. Keep the Markdown short for the CI job summary."""
    text = report(old, new, results, title=title)
    data = {
        "format": 1,
        "baseline": old,
        "candidate": new,
        "valhalla": VERSION,
        "thresholds": {"share": SHARE, "seconds": SECONDS, "km": KM},
        "alarms": alarms(results),
        "areas": {},
    }
    lines = [
        text,
        "## Builds",
        "",
        (
            f"Valhalla {VERSION}. Consumer interpretations count distinct segments per reason, "
            "including decisions superseded later. A segment can appear in several rows. These counts "
            "do not measure errors or changed trips. Build details show IDs and changed fields. "
            "Hashes show the first 12 characters. The JSON report includes the full values."
        ),
    ]
    for area, changes in results.items():
        before, after = builds[area]
        data["areas"][area] = {
            "before": before,
            "after": after,
            "timezones": any(c.trip.depart for c in changes),
            "summary": summary(changes),
            "trips": [result(c) for c in changes],
        }
        lines.extend(_provenance(area, (before, after)))
        if len(changes) == 1:
            row = data["areas"][area]["trips"][0]
            lines.extend(_endpoints(row))
    text = "\n".join(lines) + "\n"
    (folder / "report.json").write_text(
        json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    (folder / "report.md").write_text(text, encoding="utf-8")
    return text


def run(args) -> int:
    try:
        trips = read_trips(args.trips)
        if args.trip is not None:
            trips = [t for t in trips if t.id == args.trip]
            if not trips:
                raise SchemaError(f"unknown trip ID {args.trip!r}")
        if args.out.exists():
            raise SchemaError(f"{args.out} already exists. Choose a new directory with --out.")
        build_image()
        args.out.mkdir(parents=True)
        a, b = args.out / "before", args.out / "after"
        for config, folder in ((args.before, a), (args.after, b)):
            print(f"Building {folder.name}...", file=sys.stderr, flush=True)
            build(config, folder)
        changes = compare(a, b, trips)
    except (UnicodeError, csv.Error, tomllib.TOMLDecodeError, duckdb.Error) as exc:
        raise SchemaError(str(exc)) from exc
    results = {"local": changes}
    save(
        args.out, results, {"local": (metadata(a), metadata(b))}, title="# Local routing comparison"
    )
    total = "1 trip" if len(changes) == 1 else f"{len(changes):,} trips"
    print(f"Compared {total}. Reports in {args.out}/report.md and {args.out}/report.json")
    found = alarms(results)
    for alarm in found:
        print(f"needs a look: {alarm}", file=sys.stderr)
    return int(bool(found) and not args.report_only)
