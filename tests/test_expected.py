"""Known-answer trips through part of a road, without a running service."""

from contextlib import nullcontext
from pathlib import Path

import duckdb
import pytest

from overture_valhalla.lookup import NoRoute, ValhallaError


@pytest.fixture
def expected(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).parent.parent / "checks"))
    import expected

    monkeypatch.setattr(expected, "WORK", tmp_path)
    monkeypatch.setattr(expected, "build_image", lambda: None)
    monkeypatch.setattr(expected, "built", lambda *args: tmp_path / "out")
    monkeypatch.setattr("sys.argv", ["expected.py", "example"])
    # The middle half runs from (0, 0) to (0.001, 0), about 111 m.
    with duckdb.connect() as con:
        con.execute("INSTALL spatial; LOAD spatial")
        con.execute(
            """COPY (SELECT 'a' AS id,
                      ST_GeomFromText('LINESTRING(-0.0005 0, 0.0015 0)') AS geometry)
               TO ? (FORMAT parquet)""",
            [str(tmp_path / "segments.parquet")],
        )
    return expected


def reply(shape, km):
    def call(action, body):
        assert action == "route"
        return {"trip": {"summary": {"length": km}, "legs": [{"shape": shape}]}}

    return call


@pytest.mark.parametrize(
    ("shape", "km", "outcome"),
    [
        ("???o}@", 0.111, "use"),  # straight through
        ("??o}@??o}@n}@?", 0.334, "avoid"),  # three sides of the block
        ("??o}@?n}@??o}@", 0.334, "unclear"),  # a loop, then the whole interval
        ("??gEg^fEg^", 0.113, "unclear"),  # short, but 11 m away in the middle
        ("o}@?n}@o}@", 0.157, "off_target"),  # starts 111 m away
        ("??o}@o}@", 0.157, "off_target"),  # ends 111 m away
        ("", 0.0, "unclear"),
    ],
)
def test_shape_and_length_must_agree(expected, shape, km, outcome):
    case = expected.Case("test", "here", "auto", "a", (0.25, 0.75), "use", (), "")
    where = expected.places(expected.WORK / "segments.parquet", [case])
    assert expected.run(reply(shape, km), case, where[case])[0] == outcome


def test_no_route_never_counts_as_avoidance_and_stale_cases_are_reported(expected, monkeypatch):
    case = expected.Case("drive", "here", "auto", "a", (0.25, 0.75), "avoid", (), "issue", "use")
    stale = case._replace(name="missing", segment="old-id")
    monkeypatch.setattr(expected, "cases", lambda: [stale, case])

    def no_route(*args):
        raise NoRoute()

    monkeypatch.setattr(expected, "serve", lambda path: nullcontext(no_route))
    assert expected.main() == 1
    text = (expected.WORK / "expected.md").read_text()
    assert "**FAIL** (stale)" in text and "old-id" in text
    assert "**FAIL** (no_route)" in text


def test_only_the_documented_outcome_can_be_waived(expected, monkeypatch):
    case = expected.Case("drive", "here", "auto", "a", (0.75, 0.25), "avoid", (), "issue")
    monkeypatch.setattr(expected, "cases", lambda: [case])
    # Reverse trip along the segment. The issue reference alone cannot waive it.
    monkeypatch.setattr(expected, "serve", lambda path: nullcontext(reply("?o}@?n}@", 0.111)))
    assert expected.main() == 1
    case = case._replace(known_failure="use")
    assert expected.main() == 0
    assert "known failure (use)" in (expected.WORK / "expected.md").read_text()
    case = case._replace(expect="use", known_failure="avoid")
    assert expected.main() == 0
    assert "unexpected pass" in (expected.WORK / "expected.md").read_text()


def test_engine_errors_are_not_routing_decisions(expected, monkeypatch):
    case = expected.cases()[0]._replace(segment="a")
    where = expected.places(expected.WORK / "segments.parquet", [case])

    def broken(*args):
        raise ValhallaError("unavailable")

    with pytest.raises(ValhallaError, match="unavailable"):
        expected.run(broken, case, where[case])


def test_a_missing_route_cannot_be_waived_in_toml(expected, monkeypatch):
    monkeypatch.setattr(expected, "HERE", expected.WORK)
    (expected.WORK / "expected.toml").write_text(
        '[[case]]\nname = "test"\nexpect = "avoid"\nissue = "issue"\nknown_failure = "no_route"\n'
    )
    with pytest.raises(SystemExit, match="known_failure"):
        expected.cases()
