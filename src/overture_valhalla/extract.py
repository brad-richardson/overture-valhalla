"""Keep all layers of a cached extract on the same release and selection."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from .manifest import digest
from .sql import quote

LAYERS = ("segments", "points", "division_areas", "divisions")
_publish = Lock()


def select(folder: Path, release: str | None, *, box=None, country=None) -> set[str]:
    """Verify every cached layer before use and return the names still to download.

    Bump the format when layer projections or selection rules change. A release of None
    requests an existing, complete offline extract for the requested area.
    """
    key = {"format": 2, "release": release, "box": box, "country": country}
    note = folder / "selection.json"
    guidance = f"Move {folder} aside or choose a fresh extract name. Keep any custom config."
    if (
        release
        and not note.exists()
        and not any((folder / f"{n}.parquet").exists() for n in LAYERS)
    ):
        folder.mkdir(parents=True, exist_ok=True)
        # Pin the selection before any download, even if the first COPY fails.
        with note.open("x") as stream:
            json.dump({**key, "files": {}}, stream, indent=2)
        return set(LAYERS)

    try:
        saved = json.loads(note.read_text())
        if not isinstance(saved, dict) or not isinstance(saved.get("release"), str):
            raise TypeError
        files = saved.pop("files", None)
        if release is None:
            key["release"] = saved["release"]
        if not isinstance(files, dict) or saved != key or not key["release"]:
            raise ValueError
    except (OSError, TypeError, ValueError):
        raise SystemExit(
            f"Cannot verify the requested area and release against {note}. {guidance}"
        ) from None

    missing = set()
    for name in LAYERS:
        path = folder / f"{name}.parquet"
        if not path.exists():
            missing.add(name)
        elif not path.is_file() or files.get(path.name) != digest(path):
            raise SystemExit(f"Cannot verify {path} against {note}. {guidance}")
    if missing and release is None:
        raise SystemExit(f"Incomplete extract in {folder}. Missing {', '.join(sorted(missing))}.")
    return missing


def download(con, folder: Path, name: str, query: str) -> None:
    """Publish one finished layer and its checksum. Other layers may download in parallel."""
    note = folder / "selection.json"
    path = folder / f"{name}.parquet"
    with TemporaryDirectory(dir=folder) as tmp:
        part = Path(tmp) / path.name
        con.execute(f"COPY ({query}) TO {quote(part)} (FORMAT parquet)")
        checksum = digest(part)
        # A crash between renames leaves a missing layer that can be downloaded again.
        with _publish:
            if path.exists():
                raise SystemExit(f"Another download created {path}. Retry to verify the extract.")
            saved = json.loads(note.read_text())
            saved["files"][path.name] = checksum
            updated = Path(tmp) / note.name
            updated.write_text(json.dumps(saved, indent=2) + "\n")
            updated.replace(note)
            part.replace(path)
