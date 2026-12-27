"""Measure S3 payloads against a private, short-lived RustFS server. See docs/storage-trial.md."""

import argparse
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path

from benchmark_parts import fingerprint

from overture_valhalla.pipeline import Store


@contextmanager
def server(binary, root):
    """Start an empty store on loopback. Never accept a bucket or endpoint from the caller."""
    import boto3
    import botocore.session
    from botocore.config import Config
    from botocore.exceptions import ClientError, EndpointConnectionError

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        address = f"127.0.0.1:{sock.getsockname()[1]}"
    data = root / "data"
    data.mkdir()
    access, secret = secrets.token_hex(9), secrets.token_hex(16)
    env = {
        "HOME": str(root),
        "RUSTFS_CONSOLE_ENABLE": "false",
        "RUSTFS_ACCESS_KEY": access,
        "RUSTFS_SECRET_KEY": secret,
    }
    process = subprocess.Popen(
        [binary, "server", "--address", address, data],
        env=env,
        cwd=root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        session = botocore.session.get_session()
        session.set_config_variable("config_file", os.devnull)
        session.set_config_variable("credentials_file", os.devnull)
        session.set_config_variable("profile", None)
        with closing(
            boto3.Session(botocore_session=session).client(
                "s3",
                endpoint_url=f"http://{address}",
                region_name="us-east-1",
                aws_access_key_id=access,
                aws_secret_access_key=secret,
                config=Config(
                    proxies={}, retries={"max_attempts": 0}, s3={"addressing_style": "path"}
                ),
            )
        ) as client:
            for _ in range(150):
                if process.poll() is not None:
                    raise RuntimeError(
                        "RustFS exited at startup. Check --rustfs and available disk."
                    )
                try:
                    client.list_buckets()
                    break
                except (ClientError, EndpointConnectionError):
                    time.sleep(0.1)
            else:
                raise RuntimeError("RustFS did not become ready")
            yield client
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class Meter:
    """Count successful payload bytes and the nominal sizes of rejected conditional PUTs."""

    def __init__(self, client):
        self.client = client
        self.exceptions = client.exceptions
        self.created = {}
        self.stages = {}

    @contextmanager
    def stage(self, name, scratch):
        self.counts = Counter()
        start = time.monotonic()
        yield
        self.stages[name] = {**self.counts, "seconds": round(time.monotonic() - start, 3)}
        if any(scratch.iterdir()):
            raise ValueError(f"{name} left files in scratch")

    def put_object(self, **kwargs):
        size = Path(kwargs["Body"].name).stat().st_size
        try:
            self.client.put_object(**kwargs)
        except self.exceptions.ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 412:
                self.counts["duplicates"] += 1
                self.counts["duplicate_object_bytes"] += size
            raise
        self.created[kwargs["Key"]] = size
        self.counts["puts"] += 1
        self.counts["put_bytes"] += size

    def get_object(self, **kwargs):
        result = self.client.get_object(**kwargs)
        self.counts["gets"] += 1
        self.counts["get_bytes"] += result["ContentLength"]
        return result


def clean(client, bucket, created):
    """Check the isolated bucket against the successful writes before deleting any test data."""

    def inventory():
        pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket)
        return {item["Key"]: item["Size"] for page in pages for item in page.get("Contents", [])}

    if inventory() != created:
        raise ValueError("unexpected inventory")
    keys = [{"Key": key} for key in created]
    for start in range(0, len(keys), 1000):
        client.delete_objects(Bucket=bucket, Delete={"Objects": keys[start : start + 1000]})
    if inventory():
        raise ValueError("cleanup left objects")
    client.delete_bucket(Bucket=bucket)


def measure(plan, store, root):
    scratch = root / "scratch"
    scratch.mkdir()
    baseline, candidate = root / "baseline", root / "candidate"
    stage = store.client.stage
    with stage("publish", scratch):
        digest, count = store.publish(plan)
    with stage("republish", scratch):
        if store.publish(plan) != (digest, count):
            raise ValueError("plan changed")
    with stage("convert", scratch):
        receipts = [store.convert(digest, i, scratch=scratch) for i in range(count)]
    if count:
        with stage("retry_first", scratch):
            retry = store.convert(digest, 0, scratch=scratch)
    with stage("assemble", scratch):
        store.assemble(digest, receipts, baseline, scratch=scratch)
    with stage("resolve", scratch):
        resolution = store.resolve(digest, reversed(receipts), scratch=scratch)
    with stage("materialize", scratch):
        store.materialize(resolution, candidate, scratch=scratch)
    expected = fingerprint(baseline)
    if expected != fingerprint(candidate):
        raise ValueError("split assembly changed coverage or table contents")
    return {
        "parts": count,
        "matching_tables": len(expected["tables"]),
        "scratch_empty": True,
        "same_receipt": retry == receipts[0] if count else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="prepared checkpoint")
    parser.add_argument("--rustfs", type=Path, required=True, help="RustFS server executable")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, server(args.rustfs.resolve(), Path(tmp)) as client:
        bucket = "routing-" + secrets.token_hex(8)
        client.create_bucket(Bucket=bucket)
        meter = Meter(client)
        store = Store(meter, bucket, "trial")
        result = measure(args.plan, store, Path(tmp))
        start = time.monotonic()
        clean(client, bucket, meter.created)
        result.update(
            stages=meter.stages,
            cleanup_seconds=round(time.monotonic() - start, 3),
            deleted_objects=len(meter.created),
            deleted_bytes=sum(meter.created.values()),
        )
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
