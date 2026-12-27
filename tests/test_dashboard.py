"""The report must work offline and survive repeated monthly runs."""

import json
from pathlib import Path

import pytest


@pytest.fixture
def dashboard(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).parent.parent / "checks"))
    import dashboard

    row = {"mode": "auto", "trips": 100, "broken": 1, "slower": 2}
    data = {
        "format": 1,
        "candidate": "2026-12-16.0",
        "baseline": "2026-11-18.0",
        "thresholds": {},
        "valhalla": "3.9.3",
        "alarms": ["one alert"],
        "areas": {
            "boston": {
                "summary": [row],
                "trips": ["private trip detail"],
                "after": {"versions": {"overture-schema-theme-transportation": "2.1.0"}},
            }
        },
    }
    expected = {"release": data["candidate"], "cases": [{"name": "</script>", "status": "FAIL"}]}
    (tmp_path / "report.json").write_text(json.dumps(data))
    (tmp_path / "expected.json").write_text(json.dumps(expected))
    return dashboard


def test_dashboard_keeps_history_and_replaces_a_repeat(dashboard, tmp_path):
    site = tmp_path / "site"
    item = dashboard.snapshot(tmp_path)
    dashboard.render(item, site)
    older = dict(item, candidate="2026-11-18.0", baseline="2026-10-21.0")
    dashboard.render(older, site)
    dashboard.render(dict(item, alarms=[]), site)

    history = json.loads((site / "history.json").read_text())
    assert len(history) == 2
    assert history[0]["alarms"] == []
    assert history[1] == older
    text = (site / "README.md").read_text()
    assert "| boston | 100 | 1 | 2 |" in text
    assert "| 3.9.3 | 100 | 1 | 2 | 0 | 1 |" in text
    page = (site / "index.html").read_text()
    assert "private trip detail" not in page
    embedded = page.split('type="application/json">', 1)[1].split("</script>", 1)[0]
    assert json.loads(embedded) == history


@pytest.mark.parametrize(
    "expected",
    [
        {"release": "wrong", "cases": [{"status": "pass"}]},
        {"release": "2026-12-16.0", "cases": []},
    ],
)
def test_reject_incomplete_or_mismatched_reports(dashboard, tmp_path, expected):
    (tmp_path / "expected.json").write_text(json.dumps(expected))
    with pytest.raises(ValueError):
        dashboard.snapshot(tmp_path)
