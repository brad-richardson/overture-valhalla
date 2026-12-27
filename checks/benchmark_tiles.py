"""Rebuild one frozen transform and compare every graph tile and traced trip."""

import argparse
import struct
import tempfile
from collections import Counter
from pathlib import Path

import release

from overture_valhalla import compare, lookup, runtime
from overture_valhalla.releases import pick


def restrictions(tile, start, end):
    """Read one direction of the 3.9 complex restriction list, retaining every via ID."""
    rows = []
    while start < end:
        if end - start < 24:
            raise ValueError("Truncated complex restriction")
        a, b, c = struct.unpack_from("<QQQ", tile, start)
        stop = start + 24 + 8 * ((c >> 16) & 31)
        if stop > end:
            raise ValueError("Invalid complex restriction length")
        # ComplexRestriction in baldr/complexrestriction.h. Ignore only spare bits
        # and date fields on records without has_dt. Always preserve probability.
        c &= (1 << 47) - 1
        if not a & (1 << 46):
            a &= (1 << 47) - 1
            b &= (1 << 46) - 1
            c &= ((1 << 21) - 1) | (127 << 40)
        rows.append((a, b, c, tile[start + 24 : stop]))
        start = stop
    return rows


def classify(left, right):
    """Classify differences without changing either file. Unknown layouts fail closed."""
    if left == right:
        return "identical"
    if (
        len(left) != len(right)
        or len(left) < 272
        or runtime.VERSION not in {"3.9.0", "3.9.1", "3.9.2", "3.9.3"}
    ):
        return "other"
    # Little-endian 3.9 GraphTileHeader. checksum_ packs a 48-bit tile hash and
    # a 16-bit tileset ID. dataset_id_ (our transform ID) must still match.
    if left[:88] != right[:88]:
        return "other"
    if left[96:] == right[96:]:
        return "tileset ID" if left[88:94] == right[88:94] else "checksum"
    forward, reverse, end = struct.unpack_from("<III", left, 96)
    if not 272 <= forward <= reverse <= end <= len(left):
        return "other"
    if left[96:forward] != right[96:forward] or left[end:] != right[end:]:
        return "other"
    result = "unused bits"
    for start, stop in [(forward, reverse), (reverse, end)]:
        a = restrictions(left, start, stop)
        b = restrictions(right, start, stop)
        if a != b:
            if sorted(a) != sorted(b):
                return "other"
            result = "restriction order"
    return result


def differences(reference, candidate):
    counts = Counter()
    examples = {}
    paths = {p.relative_to(reference) for p in reference.rglob("*.gph")}
    if not paths:
        raise ValueError("No reference graph tiles")
    paths.update(p.relative_to(candidate) for p in candidate.rglob("*.gph"))
    for path in sorted(paths):
        a, b = reference / path, candidate / path
        kind = (
            classify(a.read_bytes(), b.read_bytes()) if a.is_file() and b.is_file() else "inventory"
        )
        counts[kind] += 1
        examples.setdefault(kind, path)
    return counts, examples


def benchmark(built, trips, workers, strict):
    way_map = built / "way_map.parquet"
    print(f"## Valhalla {runtime.VERSION}, transform {lookup.map_id(way_map)}", flush=True)
    runtime.build_image()
    failed = False
    with tempfile.TemporaryDirectory() as tmp:
        reference = Path(tmp) / "reference"

        def replay(folder, threads):
            with runtime.serve(built, threads=threads, tiles=folder) as call:
                return compare.trace_trips(call, trips, way_map)

        baseline = replay(reference, workers[0])
        routed = sum(t is not None for t in baseline.values())
        if not routed:
            raise ValueError("No routes in the reference")
        print(f"Reference with {workers[0]} worker(s) routed {routed}/{len(trips)} trips.\n")
        for index, threads in enumerate(workers[1:], 1):
            with tempfile.TemporaryDirectory(dir=tmp) as scratch:
                folder = Path(scratch) / "repeat"
                made = replay(folder, threads)
                counts, examples = differences(reference / "graph", folder / "graph")
                changed = [key for key, trip in baseline.items() if trip != made[key]]
                print(f"### Repeat {index} with {threads} worker(s)\n")
                print(f"- {counts['identical']}/{counts.total()} byte-identical tiles")
                for kind, n in sorted(counts.items()):
                    if kind != "identical":
                        print(f"- {n} {kind} (example `{examples[kind]}`)")
                        if strict or kind not in {"tileset ID", "unused bits"}:
                            failed = True
                print(f"- {len(changed)} changed trips", *changed[:5], end="\n\n", flush=True)
                failed |= bool(changed)
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", choices=release.regions(), default="london")
    parser.add_argument("--transform", type=Path, help="use an existing build without downloading")
    parser.add_argument("--workers", nargs="+", type=int, default=[1, 4, 1, 4])
    parser.add_argument("--strict", action="store_true", help="fail on any tile byte change")
    args = parser.parse_args()
    if len(args.workers) < 2 or min(args.workers) < 1:
        parser.error("give at least two positive worker counts")
    built = args.transform
    if built is None:
        version = pick()
        print(f"Overture {version}, {args.area}\n")
        built = release.built(version, args.area)
    trips = compare.read_trips(release.HERE / "trips" / f"{args.area}.csv")
    return benchmark(built, trips, args.workers, args.strict)


if __name__ == "__main__":
    raise SystemExit(main())
