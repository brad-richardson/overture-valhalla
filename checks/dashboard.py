"""Render the regional release dashboard offline from completed checks."""

import argparse
import json
import os
from pathlib import Path

CHECK = Path("build/check")
HERE = Path(__file__).parent


def snapshot(folder: Path) -> dict:
    data = json.loads((folder / "report.json").read_text())
    expected = json.loads((folder / "expected.json").read_text())
    if data["format"] != 1 or data["candidate"] != expected["release"]:
        raise ValueError("Need a comparison and known-answer checks for the same candidate")
    rows = [
        {"area": area, **row} for area, result in data["areas"].items() for row in result["summary"]
    ]
    if not rows or not expected["cases"]:
        raise ValueError("Missing trips or known-answer cases")
    versions = next(iter(data["areas"].values()))["after"]["versions"]
    result = {
        "baseline": data["baseline"],
        "candidate": data["candidate"],
        "valhalla": data["valhalla"],
        "schema_package": versions["overture-schema-theme-transportation"],
        "thresholds": data["thresholds"],
        "alarms": data["alarms"],
        "rows": rows,
        "cases": expected["cases"],
    }
    if "GITHUB_RUN_ID" in os.environ:
        result["run"] = (
            f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/"
            f"{os.environ['GITHUB_RUN_ID']}/attempts/{os.environ['GITHUB_RUN_ATTEMPT']}"
        )
    return result


def totals(item: dict) -> dict:
    return {k: sum(row[k] for row in item["rows"]) for k in ("trips", "broken", "slower")}


def markdown(history: list[dict]) -> str:
    latest = history[0]
    lines = [
        "# Regional routing checks",
        "",
        (
            "Fixed trips on two Overture releases, using the same Valhalla version in each pair. "
            "Results cover the sampled areas only. Download [index.html](index.html) and open it "
            "in a browser for the interactive report."
        ),
        "",
        (
            "| Overture release | Compared with | Valhalla | Trips | Lost routes | Slower | "
            "Review alerts | Failed cases |"
        ),
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for item in history:
        t = totals(item)
        name = item["candidate"]
        if "run" in item:
            name = f"[{name}]({item['run']})"
        failed = sum(c["status"] == "FAIL" for c in item["cases"])
        lines.append(
            f"| {name} | {item['baseline']} | {item['valhalla']} | {t['trips']:,} | "
            f"{t['broken']} | {t['slower']} | {len(item['alarms'])} | {failed} |"
        )
    lines.extend(
        [
            "",
            f"## Latest results by area · {latest['candidate']}",
            "",
            "| Area | Trips | Lost routes | Slower |",
            "|---|---:|---:|---:|",
        ]
    )
    for area in sorted({r["area"] for r in latest["rows"]}):
        t = totals({"rows": [r for r in latest["rows"] if r["area"] == area]})
        lines.append(f"| {area} | {t['trips']} | {t['broken']} | {t['slower']} |")
    lines.extend(
        [
            "",
            (
                "Failed cases include stale tests. Documented known failures are tracked separately. "
                "Read [the results](history.json) for each mode, threshold and individual case."
            ),
            "",
            (
                "© [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), "
                "[Overture Maps Foundation](https://overturemaps.org)"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def render(item: dict, site: Path):
    site.mkdir(parents=True, exist_ok=True)
    path = site / "history.json"
    history = json.loads(path.read_text()) if path.exists() else []
    key = (item["candidate"], item["baseline"])
    pairs = {(h["candidate"], h["baseline"]): h for h in history}
    pairs[key] = item
    history = [pairs[k] for k in sorted(pairs, reverse=True)]
    payload = json.dumps(history, ensure_ascii=False, allow_nan=False, indent=2)
    template = (HERE / "dashboard.html").read_text()
    page = template.replace("__HISTORY__", payload.replace("<", r"\u003c"))
    (site / "index.html").write_text(page)
    (site / "README.md").write_text(markdown(history))
    path.write_text(payload + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, default=CHECK / "dashboard")
    parser.add_argument("--reports", type=Path, default=CHECK)
    args = parser.parse_args()
    render(snapshot(args.reports), args.site)
