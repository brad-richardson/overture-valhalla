"""Submit independent conversion jobs to Spark. See docs/objects.md for setup."""

import argparse
from pathlib import Path

import boto3
from pyspark.sql import SparkSession

from overture_valhalla.pipeline import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("checkpoint", type=Path, nargs="?", help="existing local checkpoint")
    source.add_argument("--config", type=Path, help="prepare and publish from a local TOML")
    parser.add_argument("--no-way-map", action="store_true", help="skip the sorted map export")
    parser.add_argument("--worker", choices=("python", "rust"), default="python")
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--prefix", required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--out", type=Path)
    target.add_argument(
        "--resolve-only", action="store_true", help="print a reference for a separate writer host"
    )
    args = parser.parse_args()
    if args.resolve_only and args.no_way_map:
        parser.error("choose the map export on the writer host")
    if args.out and args.out.exists():
        parser.error("choose a new output directory")

    bucket, prefix, worker = args.bucket, args.prefix, args.worker
    coordinator = Store(boto3.client("s3"), bucket, prefix)
    if args.config:
        plan_id, count = coordinator.prepare(args.config)
    else:
        plan_id, count = coordinator.publish(args.checkpoint)
    print(f"Plan {plan_id} has {count} parts", flush=True)

    def convert(index):
        # Clients stay on the worker. Spark transports only IDs and receipts.
        return Store(boto3.client("s3"), bucket, prefix).convert(plan_id, index, worker=worker)

    receipts = []
    if count:
        spark = SparkSession.builder.appName("Overture road conversion").getOrCreate()
        try:
            jobs = spark.sparkContext.parallelize(range(count), count)
            receipts = jobs.map(convert).collect()
        finally:
            spark.stop()
    if args.resolve_only:
        print("Resolution", coordinator.resolve(plan_id, receipts))
        return
    coordinator.assemble(plan_id, receipts, args.out, export_map=not args.no_way_map)
    print(args.out / "manifest.json")


if __name__ == "__main__":
    main()
