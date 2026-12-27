"""Scheduler-facing conversion on a shared filesystem or in object storage."""

from collections.abc import Iterable
from pathlib import Path

from . import checkpoint, loader
from .objects import Store

__all__ = ["Local", "Store"]


class Local:
    """One immutable checkpoint and its separate directory of numbered results."""

    def __init__(self, plan: Path, parts: Path):
        if loader._overlap(plan, parts):
            raise ValueError("choose a parts directory separate from the checkpoint")
        self.plan, self.parts = plan, parts

    def prepare(self, config: Path, *, scratch: Path | None = None) -> tuple[str, int]:
        """Prepare once on the coordinator. Return the plan ID and part count."""
        if scratch and scratch.resolve().is_relative_to(self.parts.resolve()):
            raise ValueError("choose scratch space outside the parts directory")
        loader.build(config, self.plan, scratch=scratch, prepare_only=True)
        plan = checkpoint.read(self.plan)
        return plan["digest"], plan["parts"]

    def convert(
        self, plan_id: str, index: int, *, worker: str = "python", scratch: Path | None = None
    ) -> tuple[int, str]:
        """Return a verified receipt. Local workers stage beside the result for atomic rename."""
        if not plan_id:
            raise ValueError("missing plan ID")
        meta = loader.convert_part(self.plan, index, self.parts, plan_id=plan_id, worker=worker)
        return index, meta["digest"]

    def assemble(
        self,
        plan_id: str,
        receipts: Iterable[tuple[int, str]],
        out: Path,
        *,
        scratch: Path | None = None,
        export_map: bool = True,
    ) -> dict:
        """Require exactly one selected result per index, even when more files are available."""

        if not plan_id:
            raise ValueError("missing plan ID")

        def stage(plan, staged):
            ready = checkpoint.select_parts(plan, receipts, lambda i, _: self.parts / f"{i:04}")
            for index, meta in ready.items():
                checkpoint.copy_part(self.parts / f"{index:04}", meta, staged)
            return ready

        return loader._restore(
            self.plan,
            out,
            scratch=scratch,
            cache=self.parts,
            export_map=export_map,
            stage=stage,
            plan_id=plan_id,
        )
