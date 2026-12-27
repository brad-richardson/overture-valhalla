"""Replay traced trips against sorted and shuffled Parquet on a loopback HTTP origin."""

import argparse
import re
import tempfile
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from threading import Thread

import duckdb

from overture_valhalla import compare, lookup, records
from overture_valhalla.sql import literal, quote


class Origin(ThreadingHTTPServer):
    request_queue_size = 256


@contextmanager
def serve(path):
    """Serve only the map and record each response body as a half-open byte range."""
    requests = []
    size = path.stat().st_size

    class Handler(BaseHTTPRequestHandler):
        disable_nagle_algorithm = True
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if self.path.partition("?")[0] != "/way_map.parquet":
                return self.send_error(404)
            start, end = 0, size
            span = self.headers.get("Range")
            if span:
                match = re.fullmatch(r"bytes=(\d+)-(\d*)", span)
                if not match:
                    return self.send_error(416)
                start = int(match[1])
                if match[2]:
                    end = min(end, int(match[2]) + 1)
                if start >= end:
                    return self.send_error(416)
            requests.append((start, end if self.command == "GET" else start))
            self.send_response(206 if span else 200)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start))
            self.send_header("ETag", '"fixed"')
            if span:
                self.send_header("Content-Range", f"bytes {start}-{end - 1}/{size}")
            self.end_headers()
            if self.command == "GET":
                with path.open("rb") as f:
                    self.connection.sendfile(f, start, end - start)

    with Origin(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/way_map.parquet", requests
        finally:
            server.shutdown()
            thread.join()


def measure(path, build_id, expected, singles, bulk):
    offsets = duckdb.execute(
        """SELECT data_page_offset FROM parquet_metadata(?) WHERE path_in_schema = 'segment_id'""",
        [literal(path)],
    ).fetchall()
    print(f"{path.name} ({path.stat().st_size:,} bytes, {len(offsets)} groups)", flush=True)
    with serve(path) as (url, requests):
        for name, batches in [("single", singles), ("bulk", [bulk] * 5)]:
            samples = []
            for ids in batches:
                details = name == "single"
                requests.clear()
                start = time.perf_counter()
                with lookup.open_map(url) as mapping:
                    rows = mapping.read(ids, details=details)
                ms = (time.perf_counter() - start) * 1000
                reference = [expected[i] if details else expected[i][:2] for i in ids]
                if mapping.build_id != build_id or sorted(rows) != sorted(reference):
                    raise ValueError("HTTP attribution differs from the local map")
                groups = sum(any(a <= pos < b for a, b in requests) for (pos,) in offsets)
                samples.append((groups, len(requests), sum(b - a for a, b in requests), ms))
            groups, count, size, ms = map(median, zip(*samples))
            print(
                f"{name} median of {len(samples)}: {groups} groups, {count} requests, "
                f"{size / 1e6:.3f} MB, {ms:.1f} ms",
                flush=True,
            )


def benchmark(path, trips):
    singles = [set(ids) for ids in trips if ids]
    if not singles:
        raise ValueError("No routed trips to measure")
    bulk = set().union(*singles)
    build_id = lookup.map_id(path)
    print(f"DuckDB {duckdb.__version__}, {len(singles)} trips, {len(bulk)} unique ways")
    with tempfile.TemporaryDirectory() as tmp, duckdb.connect(config={"threads": 1}) as con:
        shuffled = Path(tmp) / "shuffled.parquet"
        con.execute(
            f"""COPY (FROM read_parquet(?, hive_partitioning=false) ORDER BY hash(way_id))
                        TO {quote(shuffled)} (FORMAT PARQUET, COMPRESSION zstd,
                        ROW_GROUP_SIZE {records.GROUP}, KV_METADATA {{ov_build_id: '{build_id}'}})""",
            [literal(path)],
        )
        rows = con.execute(
            """SELECT way_id, segment_id, source, from_frac, to_frac
               FROM read_parquet(?, hive_partitioning=false) WHERE way_id IN (SELECT unnest(?))""",
            [literal(path), sorted(bulk)],
        ).fetchall()
        expected = {row[0]: row for row in rows}
        if len(rows) != len(bulk) or expected.keys() != bulk:
            raise ValueError("Missing or duplicate way IDs in the local map")
        for source in (path, shuffled):
            measure(source, build_id, expected, singles, bulk)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("way_map", type=Path)
    parser.add_argument("trips", type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:8190", help="matching Valhalla service")
    args = parser.parse_args()
    made = compare.trace_trips(lookup.http(args.url), compare.read_trips(args.trips), args.way_map)
    benchmark(args.way_map, [m.segments for m in made.values() if m])
