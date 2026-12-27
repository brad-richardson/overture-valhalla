"""Keep all layers of a cached extract on the same release and selection."""

import json
from pathlib import Path

LAYERS = ("segments", "points", "division_areas", "divisions")


def select(folder: Path, release: str, *, box=None, country=None) -> None:
    """Pin the selection before the first download, including for interrupted runs.

    Bump the format when the layer projections or selection rules change. Individual files
    are renamed into place only after COPY completes. Existing user configs are left alone.
    """
    folder.mkdir(parents=True, exist_ok=True)
    key = {"format": 1, "release": release, "box": box, "country": country}
    note = folder / "selection.json"
    if note.exists():
        try:
            if json.loads(note.read_text()) == key:
                return
        except ValueError:
            pass
    elif not any((folder / f"{name}.parquet").exists() for name in LAYERS):
        # Exclusive creation prevents concurrent downloads with different selections.
        with note.open("x") as stream:
            json.dump(key, stream, indent=2)
        return
    raise SystemExit(
        f"Cannot verify the requested area and release against {note}. "
        f"Move {folder} aside or choose a fresh extract name. Keep any custom config."
    )
