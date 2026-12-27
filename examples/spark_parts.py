"""Submit independent conversion jobs to Spark. See docs/objects.md for setup."""

import argparse
from pathlib import Path

import boto3
from pyspark.sql import SparkSession

from overture_valhalla.objects import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("choose a new output directory")

    bucket, prefix = args.bucket, args.prefix
    coordinator = Store(boto3.client("s3"), bucket, prefix)
    plan_id, count = coordinator.publish(args.checkpoint)
    print(f"Plan {plan_id} has {count} parts", flush=True)

    def convert(index):
        # Clients stay on the worker. Spark transports only IDs and receipts.
        return Store(boto3.client("s3"), bucket, prefix).convert(plan_id, index)

    receipts = []
    if count:
        spark = SparkSession.builder.appName("Overture road conversion").getOrCreate()
        try:
            jobs = spark.sparkContext.parallelize(range(count), count)
            receipts = jobs.map(convert).collect()
        finally:
            spark.stop()
    coordinator.assemble(plan_id, receipts, args.out)
    print(args.out / "manifest.json")


if __name__ == "__main__":
    main()
