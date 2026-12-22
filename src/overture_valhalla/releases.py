"""Which Overture releases can be downloaded. Only the newest few stay online."""

from __future__ import annotations

import json
import urllib.request

BUCKET = "s3://overturemaps-us-west-2/release"
CATALOG = "https://stac.overturemaps.org/catalog.json"


class NotOnline(ValueError):
    pass


def online() -> list[str]:
    """The releases that are online, oldest first."""
    with urllib.request.urlopen(CATALOG, timeout=30) as reply:
        links = json.load(reply)["links"]
    return sorted(x["href"].split("/")[-2] for x in links if x["rel"] == "child")


def pick(wanted: str | None = None) -> str:
    """The wanted release if it is still online, or the newest if none is given."""
    found = online()
    if not wanted:
        return found[-1]
    if wanted not in found:
        raise NotOnline(
            f"Overture release {wanted} is not online. These are: {', '.join(found)}. "
            "Overture removes a release after about two months."
        )
    return wanted
