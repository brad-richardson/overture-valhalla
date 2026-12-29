from conftest import deny, road
from test_build import BACKWARD, ENDS, LINE, rule, ways

from overture_valhalla.loader import build
from overture_valhalla.validation import _source_access, metadata


def segment(name, *rules, **kw):
    return road(name, LINE, ENDS, access_restrictions=list(rules), **kw)


def test_reordered_rules_can_leave_routing_unchanged(project, tmp_path):
    truck = rule("allowed", mode=["hgv"], using=["at_destination"])
    cfg, before = project(mine=[segment("one-way", BACKWARD, truck)])
    build(cfg, before)
    cfg, _ = project(mine=[segment("one-way", truck, BACKWARD)])
    after = tmp_path / "after"
    build(cfg, after)
    assert ways(before) == ways(after)
    old, new = metadata(before), metadata(after)
    row = "| 1 · mine | directional_before_allowance |"
    assert row + " 1 | 0 |" in _source_access((old, new))
    del old["sources"][0]["access"]
    assert row + " — | 0 |" in _source_access((old, new))
    assert _source_access((old, old)) == []


def test_counts_precede_replacements_overlays_and_conversion(project):
    private = rule("allowed", recognized=["as_private"])
    destination = rule("allowed", using=["at_destination"])
    cfg, out = project(
        base=[
            segment("z", private, rule("allowed", [0, 1], recognized=["as_private"])),
            segment("d", private),
            segment("c", private, deny()),
            segment("b", private, destination),
            segment("a", deny(), private, destination),
            segment("scoped", deny(mode=["car"]), destination),
            segment("truck", rule("allowed", mode=["hgv"], using=["at_destination"])),
            segment("boat", private, subtype="water", cls=None),
            segment("rail", private, subtype="rail", cls="subway"),
        ],
        patch=[road("b", LINE, ENDS)],
        edits=[{"id": "c", "access_restrictions": []}],
    )
    build(cfg, out, export_map=False)
    base, patch, edits = metadata(out)["sources"]
    counts, examples = base["access"]["counts"], base["access"]["examples"]
    assert counts["roads"] == counts["roads_with_rules"] == 7
    assert counts["water_segments"] == counts["water_segments_with_rules"] == 1
    assert counts["private_allowance"] == 5
    assert counts["private_without_prior_denial"] == 4
    assert examples["private_without_prior_denial"] == ["b", "c", "d"]
    assert counts["destination_allowance"] == 3
    assert examples["destination_without_prior_denial"] == ["b", "scoped"]
    assert patch["access"]["counts"]["roads"] == 1
    assert patch["access"]["counts"]["roads_with_rules"] == 0
    assert patch["access"]["examples"] == {}
    assert "access" not in edits


def test_order_checks_limit_scope_and_keep_explicit_exceptions_separate(project):
    bike = rule("designated", mode=["bicycle"])
    limit = deny(
        vehicle=[{"dimension": "height", "comparison": "greater_than", "value": 12, "unit": "ft"}]
    )
    cfg, out = project(
        roads=[
            segment("explicit", BACKWARD, rule("allowed", heading="backward", mode=["bus"])),
            segment("walking", BACKWARD, rule("allowed", mode=["foot"])),
            segment("timed", BACKWARD, rule("allowed", during="07:00-09:00")),
            segment("partial", deny([0, 0.5], heading="forward"), bike),
            segment("full", deny([0, 1], heading="forward"), bike),
            segment("scoped", deny(heading="backward", mode=["motor_vehicle"]), bike),
            segment("height", limit, rule("allowed", mode=["hgv"])),
            segment("ordered", rule("allowed", mode=["hgv"]), limit),
        ]
    )
    build(cfg, out)
    access = metadata(out)["sources"][0]["access"]
    assert access["counts"]["directional_no_mode"] == 4
    assert access["examples"]["directional_with_mode"] == ["scoped"]
    assert access["examples"]["directional_motor_vehicle_only"] == ["scoped"]
    assert access["examples"]["directional_before_allowance"] == ["full"]
    assert access["examples"]["limit_before_allowance"] == ["height"]
