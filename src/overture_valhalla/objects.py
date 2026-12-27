"""Move verified checkpoint files between machines using an optional S3 client."""

import base64
import hashlib
import re
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from . import checkpoint, loader, manifest


class Store:
    """Every object, including each plan, is named by the digest of its bytes."""

    def __init__(self, client, bucket: str, prefix: str):
        self.client = client
        self.bucket = bucket
        self.prefix = prefix.strip("/")

    def _key(self, digest):
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("invalid object digest")
        return f"{self.prefix}/sha256/{digest}".lstrip("/")

    def _get(self, digest, target=None):
        """Stream a download or verify the winner of a conditional write."""
        response = self.client.get_object(Bucket=self.bucket, Key=self._key(digest))
        actual = hashlib.sha256()
        with closing(response["Body"]) as body:
            while chunk := body.read(1024 * 1024):
                actual.update(chunk)
                if target is not None:
                    target.write(chunk)
        if actual.hexdigest() != digest:
            raise ValueError(f"damaged object {digest}")

    def _put(self, path, digest):
        if path.is_symlink() or not path.is_file() or manifest.digest(path) != digest:
            raise ValueError(f"invalid local file {path}")
        for attempt in range(2):
            try:
                with path.open("rb") as body:
                    self.client.put_object(
                        Bucket=self.bucket,
                        Key=self._key(digest),
                        Body=body,
                        ChecksumSHA256=base64.b64encode(bytes.fromhex(digest)).decode(),
                        IfNoneMatch="*",
                    )
                return
            except self.client.exceptions.ClientError as exc:
                status = exc.response["ResponseMetadata"]["HTTPStatusCode"]
                if status == 412:
                    return self._get(digest)
                if status != 409 or attempt:
                    raise

    def _publish(self, folder, meta):
        for name, digest in meta["files"].items():
            self._put(folder / name, digest)
        # The plan becomes readable only after every referenced object is available.
        self._put(folder / "plan.json", meta["digest"])
        return meta["digest"]

    def _metadata(self, folder, digest):
        folder.mkdir()
        with (folder / "plan.json").open("xb") as target:
            self._get(digest, target)
        (folder / "complete").write_text(digest)

    def _fetch(self, folder, meta, name):
        # Only called after checkpoint.read or part_metadata checked the exact inventory.
        with (folder / name).open("xb") as target:
            self._get(meta["files"][name], target)

    def prepare(self, config: Path, *, scratch: Path | None = None) -> tuple[str, int]:
        """Prepare and publish a plan, keeping only the remote copy."""
        with TemporaryDirectory(dir=scratch) as tmp:
            folder = Path(tmp) / "plan"
            loader.build(config, folder, prepare_only=True)
            return self.publish(folder)

    def publish(self, folder: Path) -> tuple[str, int]:
        """Upload a local checkpoint. Return its immutable reference and worker count."""
        plan = checkpoint.read(folder)
        return self._publish(folder, plan), plan["parts"]

    def convert(self, plan_id: str, index: int, *, scratch: Path | None = None) -> tuple[int, str]:
        """Run one independent worker. The returned receipt fits in a task result."""
        with TemporaryDirectory(dir=scratch) as tmp:
            folder, cache = Path(tmp) / "plan", Path(tmp) / "parts"
            self._metadata(folder, plan_id)
            plan = checkpoint.read(folder)
            if type(index) is not int or not 0 <= index < plan["parts"]:
                raise ValueError("worker index outside plan")
            self._fetch(folder, plan, checkpoint.shard(index))
            meta = loader.convert_part(folder, index, cache, plan_id=plan_id)
            result = cache / f"{index:04}"
            return index, self._publish(result, meta)

    def assemble(
        self,
        plan_id: str,
        receipts: Iterable[tuple[int, str]],
        out: Path,
        *,
        scratch: Path | None = None,
        export_map: bool = True,
    ) -> dict:
        """Verify one result per index and resolve the graph into a new local transform."""
        if out.exists():
            raise ValueError("assemble needs a new output directory")
        with TemporaryDirectory(dir=scratch) as tmp:
            folder = Path(tmp) / "plan"
            self._metadata(folder, plan_id)
            plan = checkpoint.read(folder)

            def locate(index, digest):
                result = Path(tmp) / f"{index:04}"
                self._metadata(result, digest)
                return result

            ready = checkpoint.select_parts(plan, receipts, locate)
            for name in plan["files"]:
                if not name.startswith("segments."):
                    self._fetch(folder, plan, name)

            def stage(_plan, staged):
                # Verify bytes as they land on the output filesystem. No second cache copy.
                for meta in ready.values():
                    for name in meta["files"]:
                        self._fetch(staged, meta, name)
                return ready

            return loader._restore(
                folder,
                out,
                scratch=Path(tmp) / "work",
                export_map=export_map,
                stage=stage,
                plan_id=plan_id,
            )
